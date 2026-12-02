# PatchLedger: Budget-Aware Runtime for Automated Code Repair

PatchLedger 研究代码修复 Agent 如何在有限的模型调用、上下文与运行时间内，可靠地交付已经完成的工作。它为 mini-SWE-agent 增加结构化工具反馈，记录动作是否完成，并在预算终止时复核 Git 工作区。利用已结算请求校准下一轮预算，使 100 次历史请求的输入 Token 估算平均绝对误差下降 **87.0%**。在 SWE-bench Lite 预注册的 60 题子集上，终态交付让 Reliable Runtime **多解决 2 题，额外模型调用为 0**。完整系统与原始基线均确认解决 **30/60**。同一交付规则也为原始基线挽回了相同两题。[正式结果](docs/benchmark-results.md) · [逐题记录](docs/benchmark-cases.md) · [技术文档](docs/README.md)

## Research Background

代码修复 Agent 循环读取代码、编辑文件、运行测试，最后主动提交补丁。每轮模型请求都会重新发送历史消息。随着代码和测试输出积累，单纯按请求字节数预估 Token 可能提前耗尽本地上下文预算。另一种常见做法是屏蔽旧观测以缩短输入，但改写已经发送的历史也会破坏服务端缓存。预测下一轮能否安全执行，需要同时考虑上下文、实际用量与计费方式。

结束一次推理和交付一个补丁是两个独立事件。开发实验中，10 份异常结束时留在工作区的非空补丁有 4 份后来通过官方验收，涉及两个不同任务。但超时工具可能仍在写文件，最近的检查点也可能已经过时。PatchLedger 据此研究两个可以分别检验的问题。历史请求的真实用量能否减少预算误判？仅凭推理侧的完整性证据，能否交付原本遗漏的修复？[开发轨迹与候选验收](docs/decision-results.md)

## Methodology

### Usage-Calibrated Budget Management

首轮请求以完整 UTF-8 请求的字节数为输入估算，加 2,048 个 Token 的封装余量和每条消息 64 个 Token。后续请求只有在模型、工具定义及其余参数均相同，且上轮已结算的消息前缀逐字节一致、增量恰好对应新消息时，才能复用上轮服务端返回的输入 Token 数。控制器在该实测值上加新增消息的字节数和相应余量，与完整请求估算取较小值，再预留本轮最大输出。首轮、历史改写或校准估算曾被真实用量突破时，恢复完整字节估算。

校准值用于单轮上下文检查。累计 Token 仍按已结算用量加本轮完整字节估算和输出预留检查。费用按输入全部未命中缓存、最高时段费率及最大输出预留，收到响应后按实际输入、输出、缓存命中和未命中量结算，另记时段费用。遇到扣费结果未知的请求，保留预留并停止后续付费调用。[预算实现](harness/budget.py) · [传输与结算](scripts/deepseek_model.py)

### Structured Execution & Feedback

模型的 Bash 动作只在隔离的 Docker 工作区执行。控制器在派发前登记工具调用与批内序号，完成后分别记录标准输出、标准错误、耗时、退出码和超时状态。对于能够明确解析的末尾管道，还会采集各阶段退出码。例如测试输出经 `tail` 截取时，末段成功也能留下前段测试失败的证据。正式 Reliable Runtime 将可归因的执行状态随工具结果呈现给模型，后台保留完整回执。遇到工具超时则记录未确认状态并终止推理。曾经验证的跨容器执行恢复是独立的开发实验。[工具执行](harness/execution.py) · [故障注入与恢复实测](docs/decision-results.md)

### Context Management

控制器保留完整消息历史，由 `RequestView` 产生本轮发送给模型的视图。默认 **Full Context** 直接保留历史。实验策略 **Observation Masking** 屏蔽较早的工具观测，**Verified Evidence** 则在新观测进入历史前，依据文件版本、工具执行状态及验证范围组织证据，尽量维持已发送前缀。三者可在相同轨迹上回放，真实解决率与缓存计费另用独立任务比较。正式评测固定使用 Full Context。[上下文策略](docs/context-policies.md) · [独立开发验证](docs/adaptive-results.md)

### Workspace Checkpointing

每个检查点绑定运行、任务、基线提交与容器身份，同步保存完整消息、预算账本、动作回执和工作区差异。采集器在临时 Git 索引和对象库内相对冻结提交计算 diff，覆盖暂存、未暂存、删除及普通未跟踪文件，保留原工作区索引。控制器为序列化状态计算 SHA-256，将临时文件刷盘后原子替换检查点。恢复时核对身份、HEAD、索引与补丁摘要，账本未结清或批内动作未完成时拒绝续跑。[检查点](harness/checkpoint.py) · [Git 工作区采集](harness/git_capture.py) · [状态恢复边界](docs/runtime.md)

### Verified Terminal Patch Delivery

主动提交始终按模型原样交付，显式提交的空补丁也保留。缺少主动提交且因预注册的调用、上下文、费用、累计 Token 或时间限制结束时，控制器才检查终态候选。每次请求都须结算，每个工具动作都须有完成回执。存在未确认的超时或遗留进程就停止交付。控制器核验任务来源，在两次容器空闲检查之间复读工作区，并比对 HEAD、索引摘要、补丁长度与 SHA-256。只有内容一致、非空且通过敏感信息检查的候选才能交付。

Reliable Runtime 的复读以终态检查点为参照；原始基线的对照实验在其推理循环结束后独立采集并复核同一工作区。交付收据用 `active`、`fallback`、`none` 区分主动提交、系统兜底和无可交付结果，同时记录触发原因。决定仅依赖当时的推理证据，每条轨迹至多补交一份预测，随后接受独立官方评分。[终态规则与集成验证](docs/benchmark-delivery.md) · [交付实现](harness/delivery.py)

### System Implementation

![PatchLedger 从问题输入、模型请求、Docker 工具执行与工作区检查点到独立官方评分的调用关系](figures/architecture.svg)

上游 `DefaultAgent.run → step → query → execute_actions` 提供推理循环、提示模板与工具调用格式。PatchLedger 实现预算校准、请求视图、结构化执行、状态持久化与补丁交付。Windows 本地用于开发、回放和调度，GitHub Actions 的 Ubuntu x64 Runner 执行推理与验收。调度器在启动同题 A/B 配对前预留两臂费用和运行分钟，以唯一运行票据防止重复推理。两臂使用按摘要固定的 Linux 实例镜像与同一 Git 基线提交 SHA。模型凭证保留在控制进程，任务容器断网，不挂载宿主目录或 Docker Socket。推理侧只取得公开题面和基线工作区。独立评分进程在新容器中对交接的补丁运行官方测试，隐藏测试、参考补丁与评分日志只在验收侧使用。[源码调用链](docs/architecture.md) · [正式工作流](.github/workflows/benchmark.yml)

## Experimental Results

### Experimental Setup

预注册清单固定了 SWE-bench Lite 测试快照 `b0dde1093fe417d83b7184254edf8199c1f0dff5` 的 60 题。冻结版本为 mini-SWE-agent 2.4.6 和 SWE-bench 5.0.2。A、B 各自对相同任务独立推理，使用同一实例镜像及 `deepseek-flash`，关闭 thinking，`temperature=0`、`top_p=1`。单题最多 50 次调用、480 秒、¥0.99 和累计 2,000,000 Token。单请求上下文上限 131,072 Token，输出上限 2,048，单工具动作时限 45 秒。

58 题取得双臂记录及独立官方评分，共 116 条轨迹。另 2 题在推理前标为不可运行，保留在登记分母。2,731 份 API 回执的模型字段均为 `deepseek-flash`，服务端未披露更细的部署版本。A+ 与 C 各自复用 A 与 B 的轨迹，分离交付规则与模型采样的影响。58 对首请求完全相同，其中 31 对首个模型动作已有差异。该子集涵盖 12 个仓库，Django 与 SymPy 共占 42/60，每臂每题只采样一次。[冻结协议](experiments/benchmark-protocol.md) · [实例清单](experiments/formal-tasks.json)

### Budget Calibration

按时间顺序回放 5 条开发轨迹的 100 次实际请求，每次先作估算，再读取该轮服务端用量。输入长度的平均绝对误差从 **33,736.97 降至 4,397.76 Token，下降 87.0%**，两种估算在该样本上均未低估。对 Pytest 一次因保护机制未发送的请求，包含输出预留的估算由 133,842 降为 39,651，落入 131,072 的实验上限。该轮没有服务端用量和后续评分，因而只用于解释停止条件。正式 58 对任务中，本地上下文保护触发次数为 **A 7 次、B 0 次**。[校准回放与误差分布](docs/budget-calibration.md)

![五条开发轨迹、100 次实际请求的输入 Token 预算校准误差](figures/budget-calibration.svg)

### Main Results

| 口径 | 推理与交付 | 确认解决 / 60 登记题 | 解决 / 58 可判题 | 空预测 / 58 |
| --- | --- | ---: | ---: | ---: |
| A | 原始 mini-SWE-agent，主动提交 | 30/60（50.00%） | 30/58（51.72%） | 13 |
| B | Reliable Runtime + Full Context，主动提交 | 28/60（46.67%） | 28/58（48.28%） | 21 |
| C | B 的同一轨迹，加终态交付 | 30/60（50.00%） | 30/58（51.72%） | 11 |
| A+ | A 的同一轨迹，加同类终态交付 | 32/60（53.33%） | 32/58（55.17%） | 6 |

![四种评分口径的确认解决数、登记分母和可判样本](figures/benchmark-results.svg)

在 58 个可判配对上，B 相对 A 新增解决 2 题、回退 4 题，解决率差为 −3.45 个百分点（配对 bootstrap 95% 区间 −12.07 至 +5.17）。C 相对 B 新增 2 题、零回退，差为 +3.45 个百分点（0 至 +8.62，双侧精确 McNemar *p*=0.50）。C 和 A 各自解决了对方未解的 4 题，差为 0（−10.34 至 +8.62）。两臂均启用兜底后，C 相对 A+ 的差仍为 −3.45 个百分点（−12.07 至 +5.17）。A+ 相对 A 的同轨迹增益也是 +3.45 个百分点（0 至 +8.62）。[配对统计](docs/benchmark-results.md) · [60 题逐题对照](docs/benchmark-cases.md)

### Terminal Delivery Effectiveness

C 从 B 的异常终态中取得 **10** 份满足完整性条件的额外预测，官方验收 2 份解决、8 份未解。A+ 从 A 的终态中取得 **7** 份，2 份解决、5 份未解。两种交付方式新增解决的都是 `django__django-11910` 与 `django__django-16910`，额外模型调用均为 **0**。工作区复核能确认补丁来自哪次运行、是否完整。补丁能否修复目标行为，由官方测试给出结论。[逐题终态及交付原因](docs/benchmark-results.md) · [交付规则](docs/benchmark-delivery.md)

### Context–Cache–Cost Trade-off

在另一组 10 道开发题上，Observation Masking 将累计输入从 2,768,660 降至 1,974,188 Token（−28.7%），但历史前缀被改写后，缓存命中率从 96.05% 降至 56.17%，未命中输入从 109,333 增至 865,324 Token，实际费用增至 Full Context 的 **2.97 倍**。在另外 6 道独立开发题上，Full、Masking、Verified Evidence 分别主动解决 4、2、2 题。Verified Evidence 的缓存命中率达到 97.60%，却比 Full 多用 71 次模型调用。这是正式系统保留 Full Context 的实证依据。[十题缓存及费用对照](docs/context-results.md) · [六题独立验证](docs/adaptive-results.md)

### Runtime Reliability & Resource Analysis

| 正式推理指标（58 对） | A | B |
| --- | ---: | ---: |
| 模型调用 / 工具执行 | 1,396 / 1,564 | 1,335 / 1,482 |
| 累计输入 / 输出 Token | 15,651,244 / 287,196 | 17,505,979 / 299,895 |
| 输入缓存命中率 | 96.12% | 96.55% |
| 按实际时段计价 / 统一峰价（人民币） | ¥3.60778 / ¥4.11389 | ¥3.71968 / ¥4.28267 |
| 单题端到端时长中位数 | 253.5 秒 | 252.5 秒 |

B 的模型调用合计少 61 次。在 B 因工具超时终止的 8 题中，A、B 分别调用 221、82 次并解决 3、0 题。在其余 50 题，B 反而多调用 78 次。总调用下降主要来自提前停止。按实际时段计算，B 合计多花 ¥0.11190，逐题费用差中位数为 −¥0.00164，移除单个实例可能改变总差方向。统一峰价下 B 多花 ¥0.16878。整个正式实验使用 **¥7.32747、586 个标准 Runner 分钟**。相对预注册上限，剩余 ¥7.67253 和 214 分钟。[终止分层、费用敏感性与复验](docs/benchmark-results.md) · [公开计量记录](experiments/benchmark-results.json)

## Repository Structure

| 位置 | 内容 |
| --- | --- |
| [harness/](harness/) | 预算管理、消息视图、结构化工具执行、检查点与终态交付 |
| [research/](research/) | 上下文策略与执行恢复的历史轨迹回放 |
| [scripts/](scripts/) · [.github/workflows/](.github/workflows/) | 推理适配、配对调度、独立评分、证据归档与结果核验 |
| [experiments/](experiments/) · [figures/](figures/) | 冻结协议、任务清单、逐题公开数据与可复算图表 |
| [tests/](tests/) · [requirements/](requirements/) | 回归测试、隔离夹具及推理与评分依赖锁 |
| [upstream/](upstream/) · [docs/](docs/README.md) | 固定上游源码和许可证，以及方法、实验与逐题分析 |

## Installation & Usage

**公开数据核验。** 准备 Python 3.11 与 Git，克隆仓库后在根目录执行下列三个 Python 命令，分别从公开逐题数据复算四种口径、配对差异与资源消耗，在临时 Git 仓库验证检查点，以及从公开数据重绘研究图表。三者均无需模型凭证或研究归档。

```shell
git clone https://github.com/CY-999/PatchLedger.git
cd PatchLedger
python -m scripts.verify_results
python -m unittest discover -s tests -p test_checkpoint.py
python -m scripts.plot_results
```

**本地开发与测试。** Windows 使用 Python 3.11 和 Git for Windows（含归档测试所需的 OpenSSL）。Linux 正式推理使用单独的哈希锁，官方评分也有独立依赖。[开发依赖](requirements/development.txt) · [推理锁](requirements/inference.txt) · [评分锁](requirements/evaluation.txt)

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements/development.txt
.\.venv\Scripts\python.exe -m scripts.test
```

**历史轨迹回放。** 持有原始研究归档时，`python -m research.context_replay` 与 `python -m research.recovery_replay` 分别重建上下文视图和执行恢复决策。`python -m scripts.benchmark_audit` 从本地正式归档逐笔核对请求、费用及动作回执。公开仓库保留聚合用量、补丁摘要与官方结果，原始轨迹单独加密保存。[回放工具](research/) · [逐笔核验](scripts/benchmark_audit.py)

**真实推理与官方验收。** 正式工作流仅接受原公开仓库 `CY-999/PatchLedger`（数字 ID `1478942632`）所有者在 `main` 上手动触发的首次运行，并核对预期提交 SHA。维护者需使用已认证的 GitHub CLI、供控制进程读取的 Repository Secret `DEEPSEEK_API_KEY` 和匹配的本地归档私钥。将 `CREDIT_RUN_ID` 设为已完成的额度预检作业编号后，可运行以下命令。调度器按配对预留资源，真实推理消耗 API 额度与 Runner 时间。公开基线复现采用正式工作流 A 臂。历史基线、上下文对照与 Runtime 故障注入工作流保留私有仓库条件。独立执行恢复实验的工作流则要求原公开仓库及登记的运行配置。单实例 Gold 验证同样限原仓库所有者在 `main` 手动触发首次运行，独立执行官方评分并加密归档，无需模型密钥。[额度预检](.github/workflows/benchmark-credit.yml) · [配对调度](scripts/benchmark_study.py) · [Gold 验证](.github/workflows/gold.yml)

```shell
python -m scripts.benchmark_credit "$CREDIT_RUN_ID"
python -m scripts.benchmark_study drive --pairs 1 --parallel 2
```

## Acknowledgements

感谢 mini-SWE-agent 开发者提供原始 Agent 循环、工具协议与 Docker 后端，感谢 SWE-bench 团队提供真实软件任务、实例镜像和独立官方验收工具。PatchLedger 在这些工作之上实现预算校准、结构化执行反馈、可验证终态交付与配对评测。PatchLedger 自有代码、mini-SWE-agent 和 SWE-bench 评分工具分别采用 MIT 许可证，第三方源码保留各自的版权和许可声明。[mini-SWE-agent](https://github.com/SWE-agent/mini-swe-agent) · [SWE-bench](https://github.com/SWE-bench/SWE-bench) · [项目许可证](LICENSE) · [上游版本与来源](upstream/SOURCE.md) · [mini-SWE-agent 许可证](upstream/mini-swe-agent/LICENSE.md) · [SWE-bench 许可证](https://github.com/SWE-bench/SWE-bench/blob/main/LICENSE)
