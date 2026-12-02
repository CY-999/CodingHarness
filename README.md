# CodingHarness

默认使用 Reliable Runtime + Full Context。六个新实例的配对验证中，单独恢复的累计模型费用降低 29.4%，节省集中在未触发恢复的 Pylint 实例。完整配对的官方解决数持平。[独立验证及默认策略依据](docs/decision-results.md) · [逐题指标](docs/decision-metrics.md)

执行与决策实验以 Full Context 为对照，比较工具超时后恢复工作树，以及在测试受阻、进展停滞和临近交付时提示 Agent。`python -m scripts.decision_replay` 重放已归档轨迹，`python -m scripts.decision_study status` 查看本阶段账本，`python -m scripts.decision_results` 从本地证据复算逐题结果。公开仓库的手动作业只上传加密的实验产物，解密材料由实验操作者本地保存。[运行机制](docs/decision-runtime.md) · [实验协议](experiments/decision-protocol.md)

自适应上下文研究在工具反馈首次进入请求时选择证据，并按代码差异与本地测试范围跟踪验证状态。固定样本、模型参数和仓库镜像后，在独立 Runner 上分别推理和评分。可在仓库根目录执行 `python -m scripts.adaptive_study status` 查看阶段账本，执行 `python -m scripts.adaptive_report` 用已归档的请求和评分复算结果。[方法](docs/adaptive-context.md) · [真实结果](docs/adaptive-results.md) · [实验协议](experiments/adaptive-protocol.md)

上下文实验使用同一 Reliable Runtime 比较完整历史、早期工具观测屏蔽及递归摘要。[研究与选窗](docs/context-policies.md) · [开发集及实验协议](experiments/context-protocol.md) · [实证结果](docs/context-results.md) · [逐题指标](docs/context-tables.md)

复算时在仓库根目录执行 `python -m scripts.test`。已下载的私有运行可用 `python -m scripts.context_study report` 汇总账本，`python -m scripts.study_traces` 核对请求与轨迹，`python -m scripts.study_report --out <新的 Markdown 路径>` 生成逐题表。真实运行入口为 `python -m scripts.context_study drive <wave>`，按阶段账本单并发派发。`runtime`、`paired`、`summary` 分别对应旧任务、配对开发集及预先指定的摘要臂。同题事后诊断使用 `summary-length`，只提高辅助摘要的输出上限。独立补充评分使用 `requests-regrade` 与 `candidate`，单独记录原补丁及终态候选的评分。上下文实验的云端产物保留 3 天，本地原始证据及校验和按运行 ID 保存在 `artifacts/context-study/`。

可选的可靠性 Runtime 共用冻结基线的循环和任务环境，提供预算校准、状态恢复、候选补丁保全及离线回放。[Runtime 与运行入口](docs/runtime.md) · [预算与误差实测](docs/budget-calibration.md) · [故障注入与官方验收](docs/runtime-validation.md)

Windows 负责研发与离线分析。GitHub Actions 使用两个一次性 Ubuntu Runner，分别运行原始 mini-SWE-agent 控制循环与官方 SWE-bench 补丁验收。[实测结果与轨迹诊断](docs/baseline-results.md) · [架构与扩展点](docs/architecture.md) · [实验约定](experiments/protocol.md) · [上游来源](upstream/SOURCE.md)

## 运行单题

私库需要名为 `DEEPSEEK_API_KEY` 的 Repository Secret。只有推理作业的模型探针和 Agent 控制步骤引用此密钥。实验操作者先核对已消费额度与历史运行，确认题目尚未派发，再在 Actions → Single-instance baseline → Run workflow 选择预注册实例。命令行等价入口为 `gh workflow run baseline.yml -R CY-999/CodingHarness -f instance=<预注册的实例 ID>`。推理派发会产生真实 API 费用；重新派发会开启新的单题账本。阶段总预算按所有派发的账本和 Runner 时间合计。

如已取得单题复评授权，在同一入口填写既有 prediction_run，仅下载指定私库运行的预测并执行独立评分；推理作业跳过。Requests Smoke 评分需要同一隔离网内的 httpbin 服务，其余任务两端容器均断网。

归档按运行 ID 分目录保存。推理证据、仅含三个字段的预测 JSONL、官方评分分别使用独立的 artifact；在线保留 1 天，本地使用 `gh run download <run-id> -R CY-999/CodingHarness -D artifacts/<run-id>` 留存。另存 GitHub 作业起止信息为 github-run.json。原始轨迹和验收日志仅作私有证据，不提交 Git，评测数据不得作为后续任务的输入。

## 离线诊断

使用包含 requirements/inference.in 所列版本的 Python 环境执行 `python scripts/analyze_runs.py artifacts/<运行ID> ... --out artifacts/baseline-analysis.json`。统计脚本从本地读取推理账本、结构化轨迹、采样和评分摘要，不调用模型。精确输入与输出 Token 取自服务端 usage，各类消息的占比仅由本地代理分词器估算。
