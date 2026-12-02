# PatchLedger documentation

PatchLedger pairs a budget-aware agent runtime with an independent SWE-bench evaluator. The [architecture](architecture.md) traces a request from the mini-SWE-agent loop through the Docker workspace to patch delivery. The [formal report](benchmark-results.md) compares that system with the frozen upstream baseline.

## Formal evaluation

The preregistered cohort contains 60 SWE-bench Lite instances. The two agents ran independently on 58 of them. Both unrun instances remain in the denominator. To measure the effect of delivery alone, compare each agent’s submitted patches with its own terminal candidates from the same trajectories.

| Question | Evidence |
| --- | --- |
| Which tasks, images and decision rules were frozen? | [Evaluation protocol](../experiments/benchmark-protocol.md) · [60-instance manifest](../experiments/formal-tasks.json) |
| When can the runtime deliver a terminal candidate? | [Delivery rules and integrity checks](benchmark-delivery.md) |
| Which tasks changed outcome, and at what cost? | [Paired analysis](benchmark-results.md) · [Per-instance scores and run links](benchmark-cases.md) · [Machine-readable results](../experiments/benchmark-results.json) |
| How were test environment failures handled? | [Scoring diagnostics](evaluation-diagnosis.md) · [Registered regrades](../experiments/benchmark-rescores.json) |

## Runtime and research evidence

The development studies below used separate samples. Their reports distinguish observations from hypotheses and retain unsuccessful policies.

| Topic | Design | Measurements |
| --- | --- | --- |
| Upstream baseline | [Agent loop and execution boundary](architecture.md) · [Five-instance protocol](../experiments/protocol.md) | [Baseline trajectories and failure analysis](baseline-results.md) |
| Budget and reliability | [Runtime and checkpoints](runtime.md) | [Usage calibration](budget-calibration.md) · [Docker fault injection](runtime-validation.md) |
| Full history, observation masking and summaries | [Context policies](context-policies.md) · [Comparison protocol](../experiments/context-protocol.md) | [Paired study](context-results.md) · [Per-run metrics](context-tables.md) |
| Prefix stability and verification evidence | [Adaptive observation selection](adaptive-context.md) · [Selection protocol](../experiments/adaptive-protocol.md) | [Independent validation](adaptive-results.md) · [Per-run metrics](adaptive-metrics.md) |
| Recovery after tool timeouts | [Recovery mechanism](decision-runtime.md) · [Recovery protocol](../experiments/decision-protocol.md) | [Candidates and independent comparisons](decision-results.md) · [Per-run metrics](decision-metrics.md) |

## Reproduction

The public result files contain task IDs, scores, usage and provenance. Replaying individual requests and rebuilding every aggregate from source receipts requires the operator’s local archives. The two research entry points replay recorded decisions without invoking a model. [Project setup and commands](../README.md) · [Context replay](../research/context_replay.py) · [Recovery replay](../research/recovery_replay.py)
