# Runtime 结构与恢复边界

冻结基线仍可从 `c379e35` 单独复现。手动工作流的默认 profile 为 `baseline`；选择 `reliable` 后启用下列扩展。两者使用同一上游 `DefaultAgent.run → step → query → execute_actions`、提示模板、工具格式、数据快照和任务镜像。控制进程负责策略、预算和持久化，模型动作只进入断网的任务容器。独立评分作业只下载操作者选定的预测。

| 边界 | 实现与可观测行为 |
|---|---|
| 模型与上下文 | `RequestView` 将完整规范历史交给 `ContextPolicy.select` 生成本次模型视图。默认 `FullHistory`。DeepSeek 传输层记录请求摘要、用量及先预留后结算的账本。 |
| 预算 | `BudgetManager` 对已核验且未改变的历史前缀使用最近实际用量，按新增消息字节与封装余量预留。费用、调用次数、输出和累计 Token 各自检查。定价和精度见[逐轮校准报告](budget-calibration.md)。 |
| 动作与证据 | `ActionJournal` 在命令发出前持久登记逻辑动作，完成后记录回执。`StructuredDockerEnvironment` 采集 stdout、stderr、命令与传输状态、耗时和可归因的 Bash 管道阶段码。每个批次内可按回执定位已经完成或状态未知的动作。 |
| 状态与归档 | `RuntimeAgent` 保留上游消息历史，输出 trajectory、事件及归一化终止原因。上下文、费用、调用次数和累计 Token 上限、模型错误、工具超时、环境故障、主动提交和控制器中断可分别追踪。 |
| 检查点 | `CheckpointManager` 将消息、预算、计数器、动作回执和候选 diff 一同原子替换，包含版本、修订号、任务与容器身份、SHA-256。工作区采集使用临时 Git 索引及对象库，涵盖暂存、未暂存、删除及普通未跟踪文件。 |
| 离线回放 | `harness.replay.replay` 按序回调消息、请求检查、模型回复、动作、原始执行记录、模型可见反馈与终止事件。已改变的请求没有对应的服务端 usage；提供方与合成响应分别标记。 |

### 执行与消融

从仓库根目录运行 `python -m scripts.test`。历史单实例实验使用 **Single-instance baseline** 的 `reliable` profile。该工作流保留原有私有仓库门禁；当前公开项目的正式配对实验另用冻结的手动工作流。[单实例工作流](../.github/workflows/baseline.yml) · [正式工作流](../.github/workflows/benchmark.yml)控制器另支持 `--runtime --uncalibrated`、`--no-checkpoints`、`--plain-tools` 与 `--visible-feedback`，分别控制预算校准、状态持久化、结构化采集与模型可见提示。默认只向私有证据流写结构化字段。全量历史策略、工具调用格式和阈值保持固定，便于单变量比较。

结构化采集只在能识别的字面 Bash 末尾管道读取 `PIPESTATUS`，保留外层返回码和条件短路。复杂嵌套、模糊重定向或没有可靠归因的测试输出记为 unknown。单独保留各通道文本，交错写入时合并观测遵循 Docker 客户端收到数据的次序。Windows 上不执行轨迹中的命令。

### 恢复与候选验收

同一任务完整一轮结束后封存消息、账本和工作区指纹。重新接入仍存活的容器时，先用 `CheckpointManager.restore` 验证身份、HEAD、索引与候选哈希；从归档恢复 `BudgetManager`，以同一付费账本初始化传输层，再调用 `RuntimeAgent.run_from_checkpoint`。恢复核对已结算用量与金额，保留已用时间和动作编号。部分工具批次、未决请求、损坏或身份不匹配均拒绝续跑。普通 Actions 作业结束后清理容器，跨作业保留的是证据与补丁；没有容器镜像快照恢复功能。

模型主动提交写入 `prediction`。受控停止时提取的完整工作区差异可能包含调试文件，只作为 `runtime-candidate` 另存，可独立审查。已完整封存的归档可使用以下命令生成官方输入。目标文件必须为新文件。

```text
python -m harness.checkpoint inference-evidence/checkpoint.json candidate-prediction/prediction.jsonl
```

需要评分时，在 **Single-instance baseline** 选择相同实例，填入既有 `prediction_run` 并选 `grading_input=candidate-prediction`。该组合跳过推理。默认验收模型主动提交；两个来源各有独立名称、哈希及结果。控制器被强杀时只能取得已落盘状态，容器丢失后保留上次成功捕获的候选及时间。进行中的容器命令可能继续至独立超时，因此禁止导出有待确认动作的终态候选。Git 忽略文件、后台进程与外部服务均不在工作区指纹内。

### 集成验证与复算

固定开发实例为 `pytest-dev__pytest-5103`。无凭证的 **Runtime fault injection** 使用合成响应在官方镜像内写入一个无关的夹具文件，执行两阶段管道，并在下一次模型请求前触发调用上限。这检验工作区变化和补丁流转；原始测评结果不参与控制器决策。手动工作流管理命令为 `python scripts/runtime_check.py dispatch`、`watch <run-id>` 和 `collect <run-id>`。后两者只跟踪或归档既有运行。

完整的离线回放入口、事件说明和样本误差见[预算校准与回放](budget-calibration.md)。实测结论与证据索引见[可靠性实测](runtime-validation.md)。
