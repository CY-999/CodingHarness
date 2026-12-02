# Documentation

PatchLedger 在 mini-SWE-agent 的执行循环中加入请求预算、动作回执、工作树检查点及终态补丁交付。架构文档介绍一次模型请求如何转化为容器内的工具动作，正式报告给出各系统的逐题得分、成本和配对比较。[系统架构](architecture.md) · [正式评测报告](benchmark-results.md)

## Formal Evaluation

正式评测从 SWE-bench Lite 预注册了 60 题，两组 Agent 在其中 58 题各自推理，另外 2 题保留在分母中。评估交付机制时，分别比较每组在同一轨迹上的主动提交与终态候选。

| 阅读主题 | 文档与数据 |
| --- | --- |
| 实例、镜像及实验条件 | [评测协议](../experiments/benchmark-protocol.md) · [60 题清单](../experiments/formal-tasks.json) |
| 主动提交与终态交付 | [交付规则及完整性检查](benchmark-delivery.md) |
| 解题、成本与逐题转换 | [配对分析](benchmark-results.md) · [逐题得分与作业链接](benchmark-cases.md) · [机读结果](../experiments/benchmark-results.json) |
| 评分环境和同补丁复评 | [环境诊断](evaluation-diagnosis.md) · [复评登记](../experiments/benchmark-rescores.json) |

## Development Studies

以下研究使用开发样本。策略选择、逐题测量与独立验证分别列出，便于追溯完整历史上下文和终态交付被选入正式系统的依据。

| 研究主题 | 实现与实验条件 | 结果 |
| --- | --- | --- |
| 上游基线 | [循环与工具接口](architecture.md) · [五题协议](../experiments/protocol.md) | [基线轨迹和失败分析](baseline-results.md) |
| 预算与执行可靠性 | [Runtime 与检查点](runtime.md) | [预算估算误差](budget-calibration.md) · [真实容器故障注入](runtime-validation.md) |
| 完整历史、观测屏蔽与摘要 | [上下文策略](context-policies.md) · [实验协议](../experiments/context-protocol.md) | [配对实验](context-results.md) · [逐题计量](context-tables.md) |
| 前缀稳定与验证证据 | [自适应观测选择](adaptive-context.md) · [候选选择协议](../experiments/adaptive-protocol.md) | [独立验证](adaptive-results.md) · [逐题计量](adaptive-metrics.md) |
| 工具超时后的恢复 | [恢复机制](decision-runtime.md) · [实验协议](../experiments/decision-protocol.md) | [终态候选与独立验证](decision-results.md) · [逐题计量](decision-metrics.md) |

## Reproduction

公开结果包含任务 ID、评分、用量和对应运行。重放单次请求以及从原始回执重建汇总需要本地实验归档。上下文与恢复回放均沿用已记录的模型决策，无需调用模型。[安装和运行入口](../README.md) · [上下文回放](../research/context_replay.py) · [恢复回放](../research/recovery_replay.py)
