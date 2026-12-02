#!/usr/bin/env bash
# Invoked in a new checkout with an allowlisted environment and canonical predictions.
set -Eeuo pipefail
handoff=$1
stage=$2

score() {
  local role=$1 target=$2 prefix=$3
  local left attempt rc phase status
  for attempt in 1 2; do
    containers=$(docker ps -aq)
    test -z "$containers"
    left=$((deadline-$(date +%s)))
    if ((left<1)); then return 1; fi
    if ((left>450)); then left=450; fi
    mkdir -p "$prefix"
    # Always verify original bytes again before any scoring attempt.
    (cd "$(dirname "$target")" && sha256sum --check prediction.sha256)
    rc=0
    timeout -k 5 "$left" bash scripts/evaluate.sh "$INSTANCE" "$target" >"$prefix/console.log" 2>&1 || rc=$?
    if [[ -d evidence ]]; then mv evidence "$prefix/evidence"; fi
    if [[ -d logs ]]; then mv logs "$prefix/logs"; fi
    mkdir -p "$prefix/evidence"
    mv "$prefix/console.log" "$prefix/evidence/console.log"
    printf '%d\n' "$rc" >"$prefix/evidence/exit-code"
    if ((rc==0)); then return 0; fi
    status=$(jq -r '.official_status // ""' "$prefix/evidence/outcome.json" 2>/dev/null || true)
    # The original test timeout and official classifications stand. Only failures
    # in preparing the environment or an explicit infra_failure are retried.
    if [[ -f "$prefix/evidence/run.log" ]]; then
      phase=$(awk '$1 ~ /^[0-9-]+T[0-9:]+Z$/ && NF==2 && $2!="cleanup" {phase=$2} END {print phase}' "$prefix/evidence/run.log")
    else
      phase=""
    fi
    if ((attempt==2 || deadline-$(date +%s)<60)); then return 1; fi
    if [[ "$status" != infra_failure ]]; then
      [[ -z "$status" && "$phase" =~ ^(preflight|dependencies|dataset|pull_and_unpack|offline_build_dependencies|isolated_fixture_network|http_test_service)$ ]] || return 1
    fi
    mkdir -p "$stage/attempts/$role/1"
    mv "$prefix/evidence" "$stage/attempts/$role/1/"
    if [[ -d "$prefix/logs" ]]; then mv "$prefix/logs" "$stage/attempts/$role/1/"; fi
  done
}
# Run each score in a new errexit shell. Invoking a function in an '||'
# expression would disable errexit inside its digest and isolation checks.
if [[ $# == 4 ]]; then
  deadline=$3
  if [[ $4 == active ]]; then
    score active "$handoff/active/prediction.jsonl" "$stage"
  else
    [[ $4 == fallback ]]
    score fallback "$handoff/fallback/prediction.jsonl" "$stage/fallback"
  fi
  exit 0
fi
mkdir -m 700 "$stage"
deadline=$(($(date +%s)+780))
rc=0
bash "$0" "$handoff" "$stage" "$deadline" active || rc=1
if [[ -f "$handoff/fallback/prediction.jsonl" ]]; then
  bash "$0" "$handoff" "$stage" "$deadline" fallback || rc=1
fi
exit "$rc"
