#!/usr/bin/env bash
set -Eeuo pipefail
[[ "${GITHUB_ACTIONS:-}" == true && "${RUNNER_OS:-}" == Linux && "$(uname -m)" == x86_64 ]]
if [[ $# == 1 && $1 == --gold ]]; then
  mode=gold
  prediction=gold
  export INSTANCE=sympy__sympy-20590
  export DATA_REV=b0dde1093fe417d83b7184254edf8199c1f0dff5
  export IMAGE=swebench/sweb.eval.x86_64.sympy_1776_sympy-20590
  digest=sha256:bcdff110a35d19a6838fde5f678d1b5103610234bd034e5703df46878aad3b63
  build_lock=''
  timeout=900
else
  [[ $# == 2 && -f $2 && $2 == *.jsonl ]]
  mode=prediction
  export INSTANCE="$1"
  prediction="$2"
  [[ "$INSTANCE" != sympy__sympy-20590 ]]
  flags=()
  if [[ "${FORMAL_EVALUATION:-}" == true ]]; then
    flags+=(--formal)
  elif [[ "${CONTEXT_STUDY:-}" == true ]]; then
    flags+=(--study)
  fi
  task=$(python scripts/study_tasks.py "$INSTANCE" "${flags[@]}" --evaluation-metadata)
  DATA_REV=$(jq -er '.revision' experiments/tasks.json)
  IMAGE=$(jq -er '.image' <<< "$task")
  digest=$(jq -er '.image_digest' <<< "$task")
  build_lock=$(jq -r '.wheel_lock // empty' <<< "$task")
  export DATA_REV IMAGE
  timeout=240
fi
[[ "$DATA_REV" =~ ^[0-9a-f]{40}$ && "$digest" =~ ^sha256:[0-9a-f]{64}$ ]]
[[ "$IMAGE" =~ ^swebench/sweb\.eval\.x86_64\.[a-z0-9_.-]+$ ]]
run_id="$mode-${GITHUB_RUN_ID}-${GITHUB_RUN_ATTEMPT}"
export EVAL_HTTP_NETWORK=""
httpbin_image=kennethreitz/httpbin@sha256:599fe5e5073102dbb0ee3dbb65f049dab44fa9fc251f6835c9990f8fb196a72b
httpbin_container="httpbin-$run_id"
export PIP_DISABLE_PIP_VERSION_CHECK=1 HF_HUB_DISABLE_TELEMETRY=1
mkdir -p evidence
exec > >(tee evidence/run.log) 2>&1
instance_file=$(mktemp --suffix=.json "$RUNNER_TEMP/swebench-XXXXXXXX")
docker_root=$(docker info --format '{{.DockerRootDir}}')
printf 'timestamp,phase,docker_fs_free_bytes,host_mem_available_kib\n' > evidence/resources.csv
phase() { printf '%s\n' "$1" > evidence/phase; date -u "+%FT%TZ $1"; }
phase preflight
sample() {
  printf '%s,%s,%s,%s\n' "$(date -u +%FT%TZ)" "$(cat evidence/phase)" \
    "$(df -B1 --output=avail "$docker_root" | tail -1 | tr -d ' ')" \
    "$(awk '/MemAvailable/ {print $2}' /proc/meminfo)" >> evidence/resources.csv
}
sample
(while sleep 2; do sample; done) &
monitor=$!
cleanup() {
  rc=$?
  trap - EXIT INT TERM
  set +e
  phase cleanup
  docker rm -f "sweb.eval.$INSTANCE.$run_id" 2>/dev/null
  if [[ -n "$EVAL_HTTP_NETWORK" ]]; then
    if [[ "$EVAL_HTTP_NETWORK" == http-test-* ]]; then
      docker rm -f "$httpbin_container" 2>/dev/null
      docker image rm "$httpbin_image" 2>/dev/null
    fi
    docker network rm "$EVAL_HTTP_NETWORK"
  fi
  docker image rm "$IMAGE:latest" "$IMAGE@$digest" 2>/dev/null
  rm -f -- "$instance_file"
  kill "$monitor" 2>/dev/null
  wait "$monitor" 2>/dev/null
  sample
  df -h "$docker_root"
  printf 'exit_code=%s\n' "$rc"
  exit "$rc"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
printf 'commit=%s run=%s instance=%s dataset_revision=%s image=%s@%s\n' \
  "$GITHUB_SHA" "$run_id" "$INSTANCE" "$DATA_REV" "$IMAGE" "$digest"
uname -a
nproc
free -h
df -h . "$docker_root"
docker version
docker system df
python --version
phase dependencies
# Full Linux environment from the passing single-instance Gold run.
python -m venv "$RUNNER_TEMP/eval-venv"
source "$RUNNER_TEMP/eval-venv/bin/activate"
python -m pip install --no-cache-dir -r requirements/evaluation.txt
python -m pip check
python -m pip freeze > evidence/packages.txt
phase dataset
python - "$instance_file" "$prediction" <<'PY'
import json, os, re, sys
from pathlib import Path
import pyarrow.parquet as pq
from huggingface_hub import HfFileSystem
from swebench.harness.utils import make_test_spec

revision = os.environ["DATA_REV"]
path = f"datasets/SWE-bench/SWE-bench_Lite@{revision}/data/test-00000-of-00001.parquet"
prediction = sys.argv[2]
columns = ["instance_id", "image", "eval_script", "repo", "version", "FAIL_TO_PASS",
           "PASS_TO_PASS", "log_parser", "eval_type"]
if prediction == "gold":
    columns.append("patch")
else:
    pred, = [json.loads(line) for line in Path(prediction).read_text().splitlines() if line.strip()]
    if set(pred) != {"instance_id", "model_name_or_path", "model_patch"}:
        raise ValueError("Unexpected prediction schema")
    if pred["instance_id"] != os.environ["INSTANCE"] or not isinstance(pred["model_patch"], str):
        raise ValueError("Invalid prediction")
    if not re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9._/-]{0,127}", pred["model_name_or_path"]):
        raise ValueError("Invalid model identifier")
# Avoid a Dataset scanner and its background prefetch at interpreter shutdown.
rows = []
with HfFileSystem(token=False).open(path, "rb") as source, pq.ParquetFile(source, pre_buffer=False) as parquet:
    for group in range(parquet.num_row_groups):
        ids = parquet.read_row_group(group, columns=["instance_id"], use_threads=False).column(0).to_pylist()
        offsets = [i for i,value in enumerate(ids) if value == os.environ["INSTANCE"]]
        if offsets:
            rows.extend(parquet.read_row_group(group, columns=columns, use_threads=False).take(offsets).to_pylist())
assert len(rows) == 1
spec = make_test_spec(rows[0])
assert spec.instance_id == os.environ["INSTANCE"] and spec.image == os.environ["IMAGE"] + ":latest"
if prediction == "gold":
    assert spec.FAIL_TO_PASS and rows[0]["patch"]
Path(sys.argv[1]).write_text(json.dumps(rows, default=str), encoding="utf-8")
PY
phase pull_and_unpack
/usr/bin/time -p docker pull --platform linux/amd64 "$IMAGE@$digest"
docker tag "$IMAGE@$digest" "$IMAGE:latest"
docker image inspect --format 'platform={{.Os}}/{{.Architecture}} size_bytes={{.Size}} id={{.Id}}' "$IMAGE:latest"
sample
if [[ -n "$build_lock" ]]; then
  phase offline_build_dependencies
  EVAL_WHEELHOUSE=$(mktemp -d "$RUNNER_TEMP/sweb-build-wheels-XXXXXXXX")
  export EVAL_WHEELHOUSE
  wheel_target=()
  if [[ "$build_lock" == requirements/scientific-build.txt ]]; then
    # The build-isolated interpreter can differ from the Ubuntu control Python.
    abi=$(docker run --rm --pull=never --network none --read-only --cap-drop ALL \
      --security-opt no-new-privileges --entrypoint /opt/miniconda3/envs/testbed/bin/python \
      "$IMAGE:latest" -I -c 'import sys; print("%d%d" % sys.version_info[:2])')
    numpy_req="$RUNNER_TEMP/sweb-numpy.txt"
    awk -v abi="$abi" '$1==abi {$1=""; print}' requirements/scientific-numpy.lock > "$numpy_req"
    [[ $(wc -l < "$numpy_req") -eq 1 ]]
    python -m pip download --disable-pip-version-check --only-binary=:all: --no-deps --require-hashes \
      --implementation cp --abi "cp$abi" --python-version "$abi" \
      --platform manylinux2014_x86_64 --platform manylinux2010_x86_64 --platform manylinux1_x86_64 \
      --dest "$EVAL_WHEELHOUSE" -r "$numpy_req"
    wheel_target=(--implementation py --abi none --python-version "$abi" --platform any)
  fi
  python -m pip download --disable-pip-version-check --no-deps --only-binary=:all: --require-hashes \
    "${wheel_target[@]}" --dest "$EVAL_WHEELHOUSE" -r "$build_lock"
  if [[ "${EVAL_ASTROPY_BUILD_REVIEW:-}" == true ]]; then
    [[ "${FORMAL_EVALUATION:-}" == true && "$mode" == prediction && "$INSTANCE" == astropy__astropy-14182 ]]
    [[ "$build_lock" == requirements/scientific-build.txt ]]
    python -m pip download --disable-pip-version-check --no-deps --only-binary=:all: --require-hashes \
      "${wheel_target[@]}" --dest "$EVAL_WHEELHOUSE" -r requirements/astropy-rescore.txt
  fi
  (cd "$EVAL_WHEELHOUSE" && sha256sum -- *.whl) > evidence/build-wheel-sha256.txt
fi
if [[ "${EVAL_REQUESTS_SENSITIVITY:-}" == true ]]; then
  [[ "$INSTANCE" == psf__requests-3362 && "$mode" == prediction ]]
  phase isolated_fixture_network
  EVAL_HTTP_NETWORK="requests-fixture-$run_id"
  docker network create --internal --driver bridge --subnet=10.255.254.0/23 \
    --ip-range=10.255.254.128/28 --aux-address=deadline-target=10.255.255.1 \
    --opt com.docker.network.bridge.gateway_mode_ipv4=isolated "$EVAL_HTTP_NETWORK"
elif [[ "$INSTANCE" == psf__requests-863 || ( "${FORMAL_EVALUATION:-}" == true && "$INSTANCE" == psf__requests-2317 ) ]]; then
  phase http_test_service
  EVAL_HTTP_NETWORK="http-test-$run_id"
  echo "httpbin service: $httpbin_image (port 80, internal bridge, no host port)"
  docker pull --platform linux/amd64 "$httpbin_image"
  docker network create --internal --driver bridge \
    --opt com.docker.network.bridge.gateway_mode_ipv4=isolated "$EVAL_HTTP_NETWORK"
  docker run -d --rm --pull=never --name "$httpbin_container" \
    --network "$EVAL_HTTP_NETWORK" --network-alias httpbin.org \
    --cap-drop ALL --cap-add NET_BIND_SERVICE --security-opt no-new-privileges \
    --read-only --tmpfs /tmp:rw,nosuid,nodev,size=32m --pids-limit 64 --memory 256m "$httpbin_image"
  # Verify the actual service from the same isolated network as the tests.
  docker run --rm -i --pull=never --network "$EVAL_HTTP_NETWORK" \
    --cap-drop ALL --security-opt no-new-privileges --entrypoint python "$IMAGE:latest" - <<'PY'
import json, time, urllib.request

for attempt in range(10):
    try:
        with urllib.request.urlopen("http://httpbin.org/get", timeout=2) as response:
            if json.load(response)["url"] != "http://httpbin.org/get":
                raise ValueError("Unexpected httpbin response")
        print("Verified real httpbin service via internal DNS")
        break
    except OSError:
        if attempt == 9:
            raise
        time.sleep(1)
PY
fi
phase evaluation
scorer=scripts/official_evaluation.py
if [[ "${EVAL_REQUESTS_TLS_REVIEW:-}" == true ]]; then
  [[ "${FORMAL_EVALUATION:-}" == true && "$mode" == prediction && "$INSTANCE" == psf__requests-2317 ]]
  scorer=scripts/score_requests_environment.py
fi
/usr/bin/time -v python "$scorer" \
  --dataset_name "$instance_file" --split test --instance_ids "$INSTANCE" \
  --predictions_path "$prediction" --max_workers 1 --timeout "$timeout" --run_id "$run_id" --report_dir evidence
python - "$run_id" "$mode" <<'PY'
import json, os, sys
from pathlib import Path

run_id, mode = sys.argv[1:]
report_file, = Path("evidence").glob(f"*.{run_id}.json")
report = json.loads(report_file.read_text())
target = [os.environ["INSTANCE"]]
if report["total_instances"] != 1 or report["submitted_ids"] != target:
    raise SystemExit("Unexpected official evaluation totals")
instance = target[0]
if instance in report["empty_patch_ids"]:
    status = "empty_patch"
elif instance in report["infra_failure_ids"]:
    status = "infra_failure"
elif instance in report["error_ids"]:
    status = "evaluation_error"
elif instance in report["resolved_ids"]:
    status = "resolved"
elif instance in report["unresolved_ids"]:
    status = "unresolved"
else:
    status = "unclassified"
test_logs = list((Path("logs/run_evaluation") / run_id).glob(f"*/{instance}/test_output.txt"))
has_test_log = len(test_logs) == 1 and test_logs[0].stat().st_size > 0
result = {"instance_id": instance, "official_status": status, "has_test_output": has_test_log,
          "official_report": str(report_file), "failure_reason": report["failure_reasons"].get(instance)}
Path("evidence/outcome.json").write_text(json.dumps(result, indent=2) + "\n")
print(f"Official result: {status}; test output present: {has_test_log}")
if mode == "gold" and (status != "resolved" or not has_test_log):
    raise SystemExit("Gold verification failed")
if status not in {"resolved", "unresolved", "empty_patch"}:
    raise SystemExit("Evaluation failed; see official logs")
if status == "resolved" and not has_test_log:
    raise SystemExit("Resolved report is missing test output")
PY
phase verified
