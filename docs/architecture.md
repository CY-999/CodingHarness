# CodingHarness 架构与上游基线

正式系统以 mini-SWE-agent 2.4.6 执行循环为基础。Windows 控制器登记任务、预留总预算、调度 GitHub Actions 并回收加密证据。Ubuntu Runner 上的推理控制进程持有模型密钥；模型请求的命令在只包含公开基线提交的独立 Docker 容器内执行。Agent 退出后，交付器优先使用主动提交，也可以从可信终态选出补丁。随后关闭推理容器，在同一 Runner 的独立检出目录、进程环境和新容器中进行官方评分。[正式协议](../experiments/benchmark-protocol.md) · [预算与兜底交付](benchmark-delivery.md)

| 控制环节 | 实现与数据边界 |
| --- | --- |
| 任务与预算 | `study_tasks.lookup` 限定快照与镜像摘要。DeepSeek 适配器在每个 POST 前预留费用，按服务端 usage 结算。Reliable Runtime 仅在历史输入前缀一致时用最近一次实测 Token 数校准上下文估算。[模型适配器](../scripts/deepseek_model.py) · [预算管理器](../harness/budget.py) |
| 循环与工具 | 原始臂沿用 `DefaultAgent` 和上游 Docker 执行，Reliable 臂通过 `RuntimeAgent` 记录动作边界与终止状态，`StructuredDockerEnvironment` 记录退出码、管道阶段和超时。正式两臂均使用完整历史。[推理入口](../scripts/infer.py) · [Runtime](../harness/runtime.py) · [工具实现](../harness/execution.py) |
| 工作树与交付 | 控制器在容器内通过独立临时 Git 索引捕获改动，检查点记录工作树摘要和未完成动作。终态交付器读取推理证据并校验活工作树，将新增预测单独交接。[工作树采集](../harness/git_capture.py) · [检查点](../harness/checkpoint.py) · [交付器](../harness/delivery.py) |
| 验收与研究资产 | 评分端独立读取评测数据并运行 SWE-bench 5.0.2。Full Context 是正式配置，观测屏蔽、证据选择、选择性干预与容器恢复保留为单独的可复现对照。[评分入口](../scripts/benchmark_score.sh) · [上下文结果](adaptive-results.md) · [执行恢复结果](decision-results.md) |

## 原始基线实验

基线采用 mini-SWE-agent 2.4.6 的 `DefaultAgent`、Bash 工具协议和 SWE-bench 提示模板。Windows 保存源码和实验记录，两个独立的 Ubuntu 作业分别负责推理和验收。任务选择在查看任何预测前固定。[上游源码](../upstream/mini-swe-agent/) · [任务清单](../experiments/tasks.json)

```mermaid
flowchart LR
  subgraph I[推理作业]
    T[公开 Issue 与基线提交] --> A[DefaultAgent]
    A --> M[模型适配器和预算账本]
    M -->|消息与工具定义| D[DeepSeek API]
    D -->|响应及用量| M
    M -->|Bash 动作| A
    A --> E[DockerEnvironment]
    E -->|docker exec| C[隔离的任务容器]
    C -->|输出与退出码| A
    A --> H[结构化轨迹]
    A --> P[预测 JSONL]
  end
  subgraph V[独立验收作业]
    P --> R[SWE-bench 5.0.2]
    S[固定快照的评测字段] --> R
    R --> F[全新实例容器]
    F --> R
    R --> O[官方报告和测试日志]
  end
```

## 一次决策如何完成

| 环节 | 发行版调用关系及影响 |
|---|---|
| 初始化 | `run/benchmarks/swebench.py::process_instance` 读取 `problem_statement`，选择镜像和环境，开始 `agent.run(task)`。本实验由控制器传入固定任务的白名单字段，在云端分别启动推理和评分。 |
| 消息状态 | `DefaultAgent.run` 用 Jinja 模板创建 system 和 user 消息。之后每一步都执行 `step → query → execute_actions`，按出现顺序把助手回复和各动作结果追加到 `messages`。当前任务的持久文件由容器保存，各次命令有各自的 shell。 |
| 模型接口 | 上游 `LitellmModel._prepare_messages_for_api` 移除消息的内部 `extra`；`_query` 将历史与 Bash 工具定义一起提交。响应包含调用参数、结束原因以及提供方返回的用量。上游的 `step_limit` 统计逻辑查询次数，模型适配器内部重试可能对应多次真实请求；`cost_limit` 在下一步开始时检查已累计费用。严格预算需要在 HTTP 边界预留本次费用并限制重试。 |
| 工具与观测 | `parse_toolcall_actions` 检查工具名和 JSON 参数并产生 `command` 与 `tool_call_id`。一次回复可包含多个动作，`execute_actions` 顺序调用 `env.execute`。Docker 环境将命令作为参数交给容器内解释器，收集合并的 stdout/stderr、退出码或异常。观测模板把结果和工具调用关联；输出达到 10,000 字符时呈现首尾各 5,000 字符。完整输出仍可能留在轨迹的 `extra.raw_output` 中。 |
| 结束与补丁 | 上游 SWE-bench 模板要求模型生成和检查 `patch.txt`。命令成功且输出首行为 `COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT` 时，Docker 环境引发 `Submitted`，剩余输出成为提交内容。格式错误会生成纠错消息；超预算、超时、重复格式错误和未捕获异常有各自的退出路径。提交事件只能表明模型交付了内容，正确性由验收作业判断。 |
| 保存 | `DefaultAgent.run` 在每轮的 `finally` 中序列化记录，`output_path` 有值时写文件；包含消息、响应元数据、累计调用数和费用、配置、退出状态及提交内容。上游批处理最终调用 `agent.save` 并更新 `preds.json`。这些快照支持事后复盘；上游未实现从轨迹重建活动容器及文件状态的完整恢复流程。 |

[Agent 循环](../upstream/mini-swe-agent/src/minisweagent/agents/default.py) · [模型适配器](../upstream/mini-swe-agent/src/minisweagent/models/litellm_model.py) · [动作与观测](../upstream/mini-swe-agent/src/minisweagent/models/utils/actions_toolcall.py) · [Docker 环境](../upstream/mini-swe-agent/src/minisweagent/environments/docker.py) · [提示及观测模板](../upstream/mini-swe-agent/src/minisweagent/config/benchmarks/swebench.yaml) · [上游批处理](../upstream/mini-swe-agent/src/minisweagent/run/benchmarks/swebench.py)

## 预测和评分的边界

推理控制进程持有模型密钥，工作目录和 Docker Socket 均不挂入任务容器。模型输出只能作为显式 Docker 环境的动作。评分作业仅接收单行预测，其三个字段为 `instance_id`、`model_name_or_path` 和 `model_patch`。独立评分作业按固定快照生成 `TestSpec`，从指定摘要拉取官方镜像，在新容器中应用预测补丁、执行官方脚本，再用官方日志解析器统计目标测试。预测模式仅从 Parquet 投影构建评测所需字段，Gold 模式才额外读取参考补丁。测试日志和评分产物只保存在私有验收侧。

独立启动器移除 SWE-bench 5.0.2 请求的 `SYS_ADMIN` 能力，禁止提权，默认关闭网络。Requests 的 Smoke 验收有一个例外。首次评分的容器使用 `network=none`，测试访问 `httpbin.org:80` 时 DNS 失败。复评使用仅在评分作业内可见的内部 Docker 网络，把同一主机名解析到独立的真实 httpbin 服务。镜像按摘要固定，网络无公网出口或宿主端口映射。推理容器仍保持断网。该复评改变了 HTTP 服务的部署位置；服务器实现版本及响应可能与公网部署不同。

补丁应用、测试脚本、解析器和评分函数均使用发行版代码。评测脚本记录依赖、镜像摘要、用时和每两秒采样的文件系统余量及宿主可用内存；两次采样之间的瞬时峰值无法由该记录确定。[评测入口](../scripts/evaluate.sh) · [容器启动策略](../scripts/official_evaluation.py) · [已通过 Gold 运行的依赖](../requirements/evaluation.txt) · [官方发行版](https://pypi.org/project/swebench/5.0.2/) · [httpbin 镜像](https://hub.docker.com/r/kennethreitz/httpbin)

读取结果时，应同时查看官方汇总、逐题报告及测试输出。`resolved_ids` 标识通过的任务，`unresolved_ids` 可能包含测试失败，`error_ids` 需要结合运行日志定位。空补丁会进入 `empty_patch_ids`；官方跳过该题测试，不能据此宣称完成了补丁验收。评分作业成功退出与任务解决是两个独立指标。

## 可验证的研发切入点

| 模块 | 可插入的位置 | 决定是否投入的证据 |
|---|---|---|
| Context Manager | 在模型请求边界生成本次发送的历史视图，保留完整的原始事件流和 tool-call 配对。 | 把提供方逐轮输入 Token 与渲染后的观测文本对齐，检查哪些旧片段再次被请求、哪些证据在后续修改或测试时被引用。单个回复的 `raw_output` 长度不能直接代表实际输入 Token。 |
| 状态管理 | 将 `add_messages`、动作完成、补丁提交、容器退出作为事件。 | 比较轨迹末次已保存的步骤与容器文件状态，定位超时或中断时哪些输出无法恢复。 |
| 工具系统 | 在 `Environment.execute` 的入口和返回处记录动作、目录、时长、退出码及观测标识。 | 区分同一命令无状态变化地重复执行、修改后必要复测，以及一条回复中多个工具调用带来的统计偏差。 |
| 执行可靠性 | 在容器生命周期、HTTP 请求和实验收尾处设置独立限时、成本及清理边界。 | 上游 Docker `execute` 的超时约束本地 CLI 子进程；`cleanup` 异步启动。需结合实际记录区分模型错误、容器内进程残留、服务端超时以及评分基础设施异常。 |

上表给出观察点和验证方法。是否进行历史压缩、工具重试或增量恢复，应由该基线的真实轨迹与后续受控对照实验决定。
