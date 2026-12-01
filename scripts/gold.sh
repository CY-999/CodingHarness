#!/usr/bin/env bash
set -Eeuo pipefail
[[ "${GITHUB_ACTIONS:-}" == true && "${RUNNER_OS:-}" == Linux && "$(uname -m)" == x86_64 ]]
export INSTANCE=sympy__sympy-20590
export DATA_REV=b0dde1093fe417d83b7184254edf8199c1f0dff5
export IMAGE=swebench/sweb.eval.x86_64.sympy_1776_sympy-20590
digest=sha256:bcdff110a35d19a6838fde5f678d1b5103610234bd034e5703df46878aad3b63
run_id="gold-${GITHUB_RUN_ID}-${GITHUB_RUN_ATTEMPT}"
export PIP_DISABLE_PIP_VERSION_CHECK=1 HF_HUB_DISABLE_TELEMETRY=1
mkdir -p evidence
exec > >(tee evidence/run.log) 2>&1
gold_input=$(mktemp --suffix=.json "$RUNNER_TEMP/gold-XXXXXXXX")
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
  rm -f -- "$gold_input"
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
# Core dependency versions from upstream uv.lock at 02e7a74ffd0b707aab73d203fe87bdc7c76afc8e.
python -m venv "$RUNNER_TEMP/gold-venv"
source "$RUNNER_TEMP/gold-venv/bin/activate"
python -m pip install --no-cache-dir swebench==5.0.2 docker==7.2.0 datasets==5.0.1 \
  huggingface-hub==1.27.0 pyarrow==25.0.1 ghapi==1.1.1 modal==1.5.3
python -m pip check
python -m pip freeze > evidence/packages.txt
phase dataset
python - "$gold_input" <<'PY'
import json, os, sys
from pathlib import Path
import pyarrow.parquet as pq
from huggingface_hub import HfFileSystem
from swebench.harness.utils import make_test_spec

revision = os.environ["DATA_REV"]
path = f"datasets/SWE-bench/SWE-bench_Lite@{revision}/data/test-00000-of-00001.parquet"
with HfFileSystem(token=False).open(path, "rb") as source:
    rows = pq.read_table(source, filters=[("instance_id", "=", os.environ["INSTANCE"])]).to_pylist()
assert len(rows) == 1
spec = make_test_spec(rows[0])
assert spec.image == os.environ["IMAGE"] + ":latest" and spec.FAIL_TO_PASS and rows[0]["patch"]
Path(sys.argv[1]).write_text(json.dumps(rows, default=str), encoding="utf-8")
PY
phase pull_and_unpack
/usr/bin/time -p docker pull --platform linux/amd64 "$IMAGE@$digest"
docker tag "$IMAGE@$digest" "$IMAGE:latest"
docker image inspect --format 'platform={{.Os}}/{{.Architecture}} size_bytes={{.Size}} id={{.Id}}' "$IMAGE:latest"
sample
phase evaluation
/usr/bin/time -v python -m swebench.harness.run_evaluation \
  --dataset_name "$gold_input" --split test --instance_ids "$INSTANCE" \
  --predictions_path gold --max_workers 1 --timeout 900 --run_id "$run_id" --report_dir evidence
test -s "logs/run_evaluation/$run_id/gold/$INSTANCE/test_output.txt"
python - "evidence/gold.$run_id.json" <<'PY'
import json, os, sys
from pathlib import Path

report = json.loads(Path(sys.argv[1]).read_text())
target = [os.environ["INSTANCE"]]
for field in ("submitted_ids", "completed_ids", "resolved_ids"):
    if report[field] != target:
        raise SystemExit(f"Gold verification failed: {field}={report[field]}")
if report["total_instances"] != 1 or report["error_ids"]:
    raise SystemExit("Unexpected official evaluation totals")
print("Official single-instance Gold verification passed")
PY
phase verified
