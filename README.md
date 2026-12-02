# CodingHarness

CodingHarness 是面向长程软件修复任务的 Agent Harness。它在 mini-SWE-agent 2.4.6 的决策循环外组织模型预算、Docker 工具反馈、工作树检查点和补丁交付，并使用 SWE-bench 5.0.2 独立验收。Windows 负责开发和离线复核，公开 GitHub Actions 的标准 Ubuntu x64 Runner 执行推理、容器测试与评分。[上游版本与许可证](upstream/SOURCE.md) · [架构与实现边界](docs/architecture.md)

## 正式评测

评测使用 SWE-bench Lite 中预先封存的 60 个实例。A 为原始循环，B 为 Reliable Runtime + Full Context，两臂分别独立推理。C 从 B 的同一条轨迹交付主动补丁或可信终态候选；A+ 为原始循环提供同类交付对照。所有主动成绩均单独保留。[预注册协议](experiments/benchmark-protocol.md) · [题单与镜像摘要](experiments/formal-tasks.json) · [研究报告](docs/benchmark-results.md) · [逐题结果](docs/benchmark-cases.md) · [机读数据](experiments/benchmark-results.json)

| 官方口径 | 封存 60 题中已确认解决 | 可判 58 题解决率 | 空补丁 |
| --- | ---: | ---: | ---: |
| A 原始基线 | 30/60 | 51.72% | 13/58 |
| B Reliable Runtime | 28/60 | 48.28% | 21/58 |
| C Reliable Runtime 加终态兜底 | 30/60 | 51.72% | 11/58 |
| A+ 原始基线加同类兜底 | 32/60 | 55.17% | 6/58 |

两题因涉及漏洞复现未启动，保留在原分母。C 和 A 各有 4 题由对方未解转为已解，净差为零。正式子集支持终态交付的增量作用，对完整系统超越原始基线尚无证据。

共完成 58 对独立推理。A 调用模型 1,396 次、执行工具 1,564 次，B 分别为 1,335 次和 1,482 次。按逐请求用量与实际时段费率，A、B 分别花费 ¥3.6078 和 ¥3.7197。C 在 10 份可信终态候选中新增解决 2 题，额外模型调用为零；对 A 使用相同交付规则，也从 7 份候选中恢复了相同的 2 题。

## 系统如何运行

1. DeepSeek 控制进程为每次请求预留调用、Token 和人民币额度。历史请求的实际 usage 校准下一轮未变前缀的长度估计。服务端返回后按缓存命中、未命中、输出分别结算。原始基线保留完整字节估算。[预算实现及校准误差](docs/budget-calibration.md)
2. Agent 的命令进入固定镜像、断网、无宿主目录和凭证的 Docker 工作区。Reliable Runtime 记录命令、输出、退出状态和在途动作，在完整动作边界记录 Git 状态与差异摘要。[Runtime](docs/runtime.md) · [故障注入](docs/runtime-validation.md)
3. 有主动提交回执时保留原始输出。特定预算或时间终止后，只有动作已完成、模型账本可核对、容器空闲、工作树复核通过且候选非空时才生成额外预测。交付发生在模型循环退出后。[终态交付规则及验证](docs/benchmark-delivery.md)
4. 关闭推理容器后，在干净的评分环境中交接已经校验的预测。官方 Harness 使用冻结的测试、快照和镜像，逐题保留报告及实际应用的补丁。轨迹、用量和日志加密归档，本地汇总按运行 ID 与 SHA-256 追溯。[评测诊断](docs/evaluation-diagnosis.md)

## 早期研究证据

| 机制 | 开发集发现 |
| --- | --- |
| 用量驱动的预算校准 | 在 5 题的 100 个已发送请求上，平均绝对输入估算误差从 33,737 降至 4,398 Token。[校准实验](docs/budget-calibration.md) |
| 上下文屏蔽与缓存 | 十题中，Observation Masking 减少 28.7% 输入 Token，缓存命中率从 96.05% 降至 56.17%，费用升至 Full 的 2.97 倍。[逐题研究](docs/context-results.md) |
| 基于证据的上下文管理 | 六个独立开发实例上，Full 解决 4/6，Mask 与 Verified Evidence 各解决 2/6。完整历史被保留为正式默认策略。[算法与负面结果](docs/adaptive-results.md) |
| 超时恢复和异常交付 | 恢复能在新的隔离容器里重建已封存工作树。六个开发实例的费用差由未触发恢复的一题主导。另有 10 份历史非空异常候选单独验收，4 份通过，覆盖 2 题。[开发实验](docs/decision-results.md) |

## 复现与证据

公开的 `experiments/benchmark-results.json` 包含全部实例、评分状态、用量、运行 ID、加密归档摘要和配对统计。以下代码可用 Python 3.11 重算各口径的逐题计数。

```python
import json
from collections import Counter
from pathlib import Path

cases = json.loads(Path("experiments/benchmark-results.json").read_bytes())["cases"]
for arm in ("A", "B", "C", "A+"):
    print(arm, Counter(case["outcomes"][arm] for case in cases))
```

源码开发和本地测试使用 Python 3.11。Linux 推理及评分依赖分别记录在 `requirements/inference.txt` 和 `requirements/evaluation.txt`。本项目已配置的研发虚拟环境可运行 `python -m scripts.test`。持有研究归档的操作者可通过 `python -m scripts.replay_delivery` 回放开发期终态，再依次运行以下命令，按正式实验中的真实收据校验请求、交付、官方评分和费用。

```shell
python -m scripts.benchmark_audit
python -m scripts.benchmark_report --publish
python -m scripts.benchmark_findings
```

真实派发入口绑定本仓库的数值 ID、所有者、手动触发的 main 提交及阶段账本。操作者在 GitHub Repository Secrets 中设置 `DEEPSEEK_API_KEY`，使用 `benchmark-credit.yml` 查询可用余额，再用 `python -m scripts.benchmark_credit <run-id>` 验证加密回执。原注册首对入口为 `python -m scripts.benchmark_study drive --pairs 1 --parallel 2`，后续为 `python -m scripts.benchmark_study drive --pairs 60 --parallel 4`。调度器持久化票据，按可用预算启动完整配对。公开证书仅用于加密，原始证据复核需要操作者本地保存的解密私钥及 `artifacts/benchmark-study/`。已有账本按原票据续跑，不重复推理。

评分环境需要复验时，以原预测 JSONL 与补丁的 SHA-256 登记来源。评分 Runner 生成一次性接收公钥，操作者在本地加密原预测，第二个短作业只中转密文。评分作业验证原字节并加密归档验收证据。同题的两臂共用环境修复，历次官方报告和分钟均单独核销。已登记实例的入口为 `python -m scripts.benchmark_rescore drive <实例 ID>`。针对 Requests 历史客户端默认信任库的复验另加 `--environment requests-session-ca`，须先验证上一轮环境故障和两份原预测的来源。[复验登记](experiments/benchmark-rescores.json) · [评分工作流](.github/workflows/benchmark-rescore.yml)

此前的[原始基线](docs/baseline-results.md)、[上下文政策](docs/context-policies.md)、[前缀与验证证据](docs/adaptive-context.md)、[执行恢复](docs/decision-runtime.md)及各自协议保留在仓库中。
