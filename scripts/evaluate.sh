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
  timeout=900
else
  [[ $# == 2 && -f $2 && $2 == *.jsonl ]]
  mode=prediction
  export INSTANCE="$1"
  prediction="$2"
  [[ "$INSTANCE" != sympy__sympy-20590 ]]
  task=$(jq -ce --arg id "$INSTANCE" '.tasks | map(select(.instance_id == $id)) | select(length == 1) | first' experiments/tasks.json)
  DATA_REV=$(jq -er '.revision' experiments/tasks.json)
  IMAGE=$(jq -er '.image' <<< "$task")
  digest=$(jq -er '.image_digest' <<< "$task")
  export DATA_REV IMAGE
  timeout=240
fi
[[ "$DATA_REV" =~ ^[0-9a-f]{40}$ && "$digest" =~ ^sha256:[0-9a-f]{64}$ ]]
[[ "$IMAGE" =~ ^swebench/sweb\.eval\.x86_64\.[a-z0-9_.-]+$ ]]
run_id="$mode-${GITHUB_RUN_ID}-${GITHUB_RUN_ATTEMPT}"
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
with HfFileSystem(token=False).open(path, "rb") as source:
    rows = pq.read_table(source, columns=columns, filters=[("instance_id", "=", os.environ["INSTANCE"])]).to_pylist()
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
phase evaluation
/usr/bin/time -v python scripts/official_evaluation.py \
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
