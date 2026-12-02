# PatchLedger

**Budget-Aware Runtime for Automated Code Repair**

A coding agent can reach its step limit with a working repair in the container and still submit an empty patch. Built around mini-SWE-agent, PatchLedger tracks model spending, tool completion and workspace state. When a run ends, it can deliver a verified terminal patch for independent SWE-bench scoring.

On a preregistered 60-instance SWE-bench Lite subset, terminal delivery recovered **two additional solutions with zero additional model calls**. The same rule recovered the same two solutions for the upstream baseline. The complete PatchLedger system and the original baseline each solved **30 of the 60 registered instances**. [Formal results](docs/benchmark-results.md) · [Per-instance scores](docs/benchmark-cases.md) · [Documentation](docs/README.md)

## Verify the results locally

From the repository root, run the public result check with Python 3.11. The second command tests the checkpoint implementation in a temporary Git repository. Both run offline using Git and the Python standard library.

```shell
python -m scripts.verify_results
python -m unittest discover -s tests -p test_checkpoint.py
```

The public data includes all 60 instance IDs, delivery sources, patch hashes, official outcomes, model and tool counts, token usage, costs and GitHub Actions run IDs. The verifier works from this aggregate evidence. Replaying individual requests requires the access-controlled research archives. [Machine-readable results](experiments/benchmark-results.json) · [Registered task manifest](experiments/formal-tasks.json)

## How the runtime works

```mermaid
flowchart LR
    Issue["Public issue and base commit"] --> Agent["mini-SWE-agent loop"]
    Agent --> Budget["Request budget and usage ledger"]
    Budget --> API["DeepSeek API"]
    API -->|response and usage| Agent
    Agent -->|Bash action| Sandbox["Offline Docker workspace"]
    Sandbox -->|output and exit status| Agent
    Sandbox --> Checkpoint["Action receipts and workspace checkpoint"]
    Agent -->|termination or submission| Delivery["Terminal delivery"]
    Checkpoint --> Delivery
    Delivery -->|prediction JSONL and digest| Score["SWE-bench in a fresh container"]
    Score --> Report["Official per-instance verdict"]
```

- **Before a model request**, the controller reserves cost and tokens. Reliable Runtime uses the previous request’s measured input length when the new request preserves its prefix. Full Context remains the default. A complete response settles the ledger using the provider’s input, output and cache counters. [Budget implementation](harness/budget.py)
- **During execution**, commands run inside a network-isolated, digest-pinned Linux container. The controller records tool completion, timeouts, pending actions and changes against the task’s base commit. The model credential stays in the inference controller. [Structured tool execution](harness/execution.py) · [Checkpoints](harness/checkpoint.py)
- **At termination**, an explicit submission takes precedence, including an empty one. An eligible budget or time exit can deliver a nonempty candidate once the controller verifies the settled ledger, completed actions, idle container and matching workspace captures. The prediction retains its source and SHA-256. [Delivery implementation](harness/delivery.py) · [Frozen rules](docs/benchmark-delivery.md)
- **For scoring**, the runner closes the inference container and hands the recorded prediction to a separate checkout and process environment. SWE-bench runs the official tests in a fresh container. Scoring data is available only on the evaluation side. [Formal workflow](.github/workflows/benchmark.yml) · [Scoring entry point](scripts/benchmark_score.sh)

## Formal comparison

The experiment froze mini-SWE-agent **2.4.6**, SWE-bench **5.0.2**, the Lite test snapshot and the model settings before running the cohort. A and B performed independent inference with `deepseek-flash` in non-thinking mode. A+ and C reuse A and B respectively. Two tasks involving vulnerability reproduction remained unexecuted and are included in the registered denominator. [Protocol](experiments/benchmark-protocol.md)

| System | Inference and delivery | Confirmed / 60 registered | Resolved / 58 scored | Empty predictions / 58 |
| --- | --- | ---: | ---: | ---: |
| A | Original agent, explicit submission | 30/60 | 30/58 (51.72%) | 13 |
| B | Reliable Runtime + Full Context, explicit submission | 28/60 | 28/58 (48.28%) | 21 |
| C | B with terminal delivery | 30/60 | 30/58 (51.72%) | 11 |
| A+ | A with the same delivery rule | 32/60 | 32/58 (55.17%) | 6 |

C delivered ten additional predictions. Two passed official scoring. A+ delivered seven, with the same two successes, Django 11910 and 16910. C and A each solved four instances the other missed. In the 58 paired runs, the local context guard stopped A seven times and B zero times. [Paired statistics, termination counts and costs](docs/benchmark-results.md)

| Inference resource | A | B |
| --- | ---: | ---: |
| Model calls / tool executions | 1,396 / 1,564 | 1,335 / 1,482 |
| Input / output tokens | 15,651,244 / 287,196 | 17,505,979 / 299,895 |
| Usage-priced API cost, CNY | 3.6078 | 3.7197 |

B used 61 fewer model calls overall. On the eight instances where B terminated on a tool timeout, it made 139 fewer calls than A and solved none of those instances. Across the remaining 50, B made 78 more calls. The study used **¥7.3275** at the observed tariffs and **586 standard runner minutes**, including the balance check and three scoring-only reviews. [Run and usage records](experiments/benchmark-results.json)

## Reproduce an experiment

**Windows development.** With Python 3.11 and Git for Windows installed, run the following in PowerShell. Git for Windows supplies OpenSSL for the archive tests. The ordinary suite runs offline after installation.

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements/development.txt
.\.venv\Scripts\python.exe -m scripts.test
```

**Linux runner.** The frozen runner uses Python 3.11.9 on Linux x86-64. Install the hash-locked inference dependencies in a virtual environment. Archive-backed checks and real-container fixtures use their corresponding local inputs.

```shell
python -m venv .venv
. .venv/bin/activate
python -m pip install --only-binary=:all: --require-hashes -r requirements/inference.txt
python -m scripts.test
```

**Rebuild from research archives.** With the original local evidence under `artifacts/benchmark-study/`, the audit checks individual requests, charges, tool receipts and delivery hashes. The report commands reconstruct the official outcomes, including each same-patch regrade. [Audit](scripts/benchmark_audit.py) · [Result aggregation](scripts/benchmark_report.py)

```shell
python -m scripts.benchmark_audit
python -m scripts.benchmark_report --publish
python -m scripts.benchmark_findings
```

**Live inference and official scoring.** The operator workflow is bound to the original repository ID and owner. It requires authenticated GitHub CLI access, the `DEEPSEEK_API_KEY` repository secret and the matching local archive key. On the reviewed `main` revision, set `CREDIT_RUN_ID` to the completed credit-preflight workflow run ID. The scheduler verifies the receipt, reserves complete pairs and reconciles existing tickets. Dispatching new pairs consumes API credit and runner time. [Credit preflight](.github/workflows/benchmark-credit.yml) · [Scheduler](scripts/benchmark_study.py) · [Evaluation dependencies](requirements/evaluation.txt)

```shell
python -m scripts.benchmark_credit "$CREDIT_RUN_ID"
python -m scripts.benchmark_study drive --pairs 1 --parallel 2
python -m scripts.benchmark_study drive --pairs 60 --parallel 4
```

The public formal workflow runs arm A for baseline reproduction. The standalone Gold workflow checks the official evaluator and publishes encrypted evidence. Earlier private-study workflows remain available as historical protocols. [Formal workflow](.github/workflows/benchmark.yml) · [Gold verification](.github/workflows/gold.yml)

## Research and source provenance

On five development trajectories covering 100 requests, usage-based calibration reduced mean absolute input-size estimation error from 33,737 to 4,398 tokens (87.0%). A separate ten-instance comparison informed the choice of Full Context. Observation masking cut input tokens by 28.7%, reduced cache hits from 96.05% to 56.17% and raised the metered cost to 2.97 times the Full Context cost. [Budget calibration](docs/budget-calibration.md) · [Context and cache study](docs/context-results.md) · [Adaptive context experiments](docs/adaptive-results.md)

`harness/` contains the runtime, context policies and delivery mechanism. `scripts/` contains inference, scheduling and scoring entry points. The offline experiments live in `research/`. With the development archives, run `python -m research.context_replay` to compare context policies and `python -m research.recovery_replay` to check recovery and decision signals against historical actions. Frozen protocols and public results live in `experiments/`. [Context replay](research/context_replay.py) · [Recovery replay](research/recovery_replay.py)

mini-SWE-agent supplies the agent loop, message and tool-call protocol, and original Docker backend. PatchLedger implements the budget manager, structured execution, checkpoints, terminal delivery, and experiment orchestration. SWE-bench supplies the official tests and grading logic. PatchLedger’s original code is MIT-licensed. Third-party software retains its own license, including the vendored mini-SWE-agent source. [PatchLedger license](LICENSE) · [Upstream revision and provenance](upstream/SOURCE.md) · [Upstream license](upstream/mini-swe-agent/LICENSE.md) · [Architecture](docs/architecture.md)
