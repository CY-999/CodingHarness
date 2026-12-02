# Context Policy Results

主指标是固定开发实例上模型主动提交补丁的官方解决率。输入长度、Token、缓存和价格用于解释结果。每个条件每题运行一次。[逐题评分与资源统计](context-tables.md) · [预注册任务及统计口径](../experiments/context-protocol.md) · [策略实现与文献](context-policies.md)

## Runtime on Four Baseline Tasks

| 实例 | 原始基线 → Reliable Full | 新运行模型请求数 / 峰值输入 Token | 工程证据 |
|---|---|---:|---|
| Pytest 5103 | 空提交 → 空提交 | 50 / 34,998 | 旧保护在第 32 次请求前中止。新运行走满 50 次，6 个外层退出 0 的命令留下局部测试失败证据。终态保全 6,145 字节候选。 |
| Sphinx 7686 | 未解决 → 空提交 | 50 / 32,211 | 后段多次比较文本、行内容和替换结果，已观察到「替换后相同」，仍未完成提交。保全候选 812 字节。 |
| Django 10914 | 解决 → 解决 | 19 / 13,217 | 主动提交，官方验收通过。工具调用中出现中间阶段失败但外层成功的情况。仅凭单次成功无法确认结构化反馈决定了提交时机。 |
| SymPy 11400 | 未解决 → 解决 | 31 / 16,712 | 此次有针对代码生成模块的补丁和主动提交，官方验收通过。在跨时间的两条轨迹之间无法单独识别预算校准、反馈或模型采样的贡献。 |

旧四题解决数从 1 增至 2，主动空提交从 1 增至 2。Pytest 超过了旧运行的停止位置，但仍耗尽允许的步骤。检查点确实保留了两个空提交任务的工作区差异。能够保全代码、模型愿意提交、补丁经官方测试通过是三个分别度量的结果。[Pytest](https://github.com/CY-999/PatchLedger/actions/runs/46628660457) · [Sphinx](https://github.com/CY-999/PatchLedger/actions/runs/46629658130) · [Django](https://github.com/CY-999/PatchLedger/actions/runs/46630777347) · [SymPy](https://github.com/CY-999/PatchLedger/actions/runs/46631647599)

Pytest 的 6,145 字节候选随后在独立作业中按原 SHA-256 导出并应用，官方目标 0/1、回归 64/64，结果为未解决。该次不调用模型。候选保全让未提交的工作得到了真实验收，但在此例中没有挽回解题。[候选验收](https://github.com/CY-999/PatchLedger/actions/runs/46654749487)

## Paired Outcomes on Ten Additional Tasks

十个新题的首次官方评分为 Full 2/10、Mask 3/10。两臂均解决 seaborn 和 Pylint，只有 Mask 解决 Pytest 8906，其余七题均未解决。没有出现 Full 解决而 Mask 失败的转换。每臂的两个空提交各包括一次工具超时和一次步数耗尽。

**唯一的解题转换发生在 Pytest 8906**。两臂的本地测试均通过 86 项，独立回归也均为 84/84。Full 在原提示后扩写说明并增加公共 API，官方目标 0/1。Mask 直接改写提示，目标 1/1。两臂在第 3 轮已生成不同命令，Mask 第 12 轮才真正屏蔽历史。10 对任务首个请求体均字节相同。9 对实际触发过屏蔽，且 9 对均在屏蔽发生前出现命令文本差异。第 10 对在触发前已终止。每臂一次采样，可以报告这次转换，无法据此识别屏蔽的因果贡献。[Full](https://github.com/CY-999/PatchLedger/actions/runs/46650522289) · [Mask](https://github.com/CY-999/PatchLedger/actions/runs/46649690704)

- **Sphinx 8273**。Full 的第 11 次、Mask 的第 14 次工具反馈都记录本地测试 3 失败、1 通过。两者在自建示例看到预期的目录结构，随后都将失败解释为旧布局所致并提交。独立验收均为目标 0/1、回归 1/3。原始反馈足以发现两种验证互相冲突。能否通过要求模型解释冲突来改善提交决策，值得单独检验。[Full](https://github.com/CY-999/PatchLedger/actions/runs/46638919961) · [Mask](https://github.com/CY-999/PatchLedger/actions/runs/46638148735)
- **Astropy 7746**。推理容器在导入完整 WCS 包时失败。Full 的第 4 次、Mask 的第 5 次工具调用尝试构建，外层退出码为 0，但首个管道阶段退出 1，缺少构建辅助依赖。模型随后用提取的函数和替身测试数组形状。官方在独立环境运行，两臂均为目标 0/1、回归 56/56。局部替身的覆盖范围和真实集成入口存在落差。[Full](https://github.com/CY-999/PatchLedger/actions/runs/46635374592) · [Mask](https://github.com/CY-999/PatchLedger/actions/runs/46634513845)
- **scikit-learn 10297**。两臂在第 6 条工具动作编译扩展，分别于 45.055 秒和 45.047 秒超时。此时尚未触发 Mask。两份主动提交均为空，官方跳过测试。两个检查点保全的候选均为 1,613 字节，SHA-256 相同。候选正确性尚无独立评分。[Full](https://github.com/CY-999/PatchLedger/actions/runs/46636222977) · [Mask](https://github.com/CY-999/PatchLedger/actions/runs/46637215295)

检查重复操作时应同时看期间修改和返回内容。旧 Pytest 的新 Full 轨迹中有 4 次原样重复命令，每次中间都有可能的写入，且返回内容均发生变化。这些步骤可能用于验证修改。Sphinx 7686 多次观察到替换前后相同后继续比较，更适合作为停滞诊断样本。

**Flask 5063** 的两臂都通过了 55 个本地 CLI 用例，但官方目标均为 0/2，回归均为 54/54。Full 将显示行为置于新增选项之后，Mask 提供单一列。两者都没有实现题目要求的默认行为。Full 使用 48 次请求，Mask 使用 13 次，提示相同官方结果可以来自不同探索路径。[Full](https://github.com/CY-999/PatchLedger/actions/runs/46639829766) · [Mask](https://github.com/CY-999/PatchLedger/actions/runs/46640887398)

**SymPy 13146** 的两臂都走满 50 次请求并提交空补丁，保全候选分别为 619 和 537 字节。Full 第 29–31 条、Mask 第 47–49 条动作提供了同一种比较。小范围检查有 81 项通过、1 项预期失败。大范围检查有 209 项通过、2 项失败、4 项异常。临时撤销修改后为 211 项通过、0 项失败、4 项异常。两项回归与修改有关，另四项异常在原始代码也出现。Mask 使用 495,177 输入 Token，少于 Full 的 628,250，但命中率从 97.45% 降至 50.97%，费用从 ¥0.06329 升至 ¥0.30307。[Full](https://github.com/CY-999/PatchLedger/actions/runs/46642799862) · [Mask](https://github.com/CY-999/PatchLedger/actions/runs/46641712786)

**seaborn 2848** 的两份正式提交均解决任务，目标测试 1/1、回归 50/50。Full 第 24、27 条和 Mask 第 30 条动作分别用还原工作区的对照测试定位原有失败。Mask 使用 27 次模型请求、33 次工具动作，Full 为 30 次、30 次。Mask 的输入由 308,850 降到 255,439，但费用由 ¥0.04136 升到 ¥0.16644，缓存命中率由 95.45% 降至 42.84%。这题同时给出保留基线验证证据和计量缓存未命中费用的理由。[Full](https://github.com/CY-999/PatchLedger/actions/runs/46643860706) · [Mask](https://github.com/CY-999/PatchLedger/actions/runs/46645086416)

**Django 11283 与 Pylint 7993** 提供了适合比较的验证轨迹。Django 两臂都避免了权限冲突，却未按任务要求报告迁移行为。Full 的 497 项既有测试通过，独立目标仍为 0/1，两臂回归均为 8/8。Pylint 两臂均为目标 1/1、回归 10/10。Mask 的第 17 次工具调用没有触发 lint 消息，第 18 次换成能触发警告的输入才实际观察到目标输出。需要根据测试是否经过相关代码路径来解释“通过”。[Django Full](https://github.com/CY-999/PatchLedger/actions/runs/46646918371) · [Django Mask](https://github.com/CY-999/PatchLedger/actions/runs/46646043715) · [Pylint Full](https://github.com/CY-999/PatchLedger/actions/runs/46647787130) · [Pylint Mask](https://github.com/CY-999/PatchLedger/actions/runs/46648666119)

**Requests 3362 的独立环境复验**。两份原补丁的初评均为目标 1/1、回归 73/75。补齐隔离的真实 HTTP/HTTPS 服务与连接超时条件后，同一字节的两份原补丁均被官方判为解决，均为 1/1 和 75/75。每臂完整外层的 108 个夹具初始化错误消失，但所用证书与历史证书行为不同，另有旧 pytest 调用方式不兼容。两项剩余失败均在官方评分清单之外。按事先写下的环境采用条件，核心结果维持初评，补充评分单列。[Full 复验](https://github.com/CY-999/PatchLedger/actions/runs/46651545755) · [Mask 复验](https://github.com/CY-999/PatchLedger/actions/runs/46652174548) · [测试环境核验](evaluation-diagnosis.md)

## Token Usage and Cache Hits

新题 Full 与 Mask 分别发送 2,768,660 和 1,974,188 个输入 Token，减少 28.7%。两组输出分别为 51,676 和 52,641。按同一低峰时段服务端用量核算，费用却由 ¥0.36922 变为 ¥1.09807，是原来的 2.97 倍。缓存未命中输入由 109,333 增到 865,324，命中率由 96.05% 降到 56.17%。两组各有 8 次主动提交。没有 Full 因单轮上下文阈值终止，未触发预注册的宽窗口控制条件。

![完整历史与观测屏蔽的输入用量、缓存命中及费用](../figures/context-cache-tradeoff.svg)

按每题取主模型首轮、末轮输入中位数，Full 从 1,655 增至 12,730，Mask 从 1,655 增至 8,424。固定 Mask 的实际动作序列并还原当时完整消息后，发出视图仅含完整历史 74.2% 的代理 Token。发送消息中工具反馈占比从 Full 的 54.7% 降至 Mask 的 40.7%。同一题两臂之间，动作、调用次数和输出已随独立采样改变，因此同轨迹模拟与实际组间差值含义不同。[逐题计量与角色占比](context-tables.md)

Full 记录 61 次文件路径再访，其中 16 次之间有可能的写入。Mask 为 74 次和 13 次。完全相同的命令分别重复 6 次和 1 次，其中反馈也完全相同的分别为 2 次和 1 次。路径、命令文本和反馈三个统计不能互换，是否重读过时证据还应结合代码版本、测试范围和下一动作判断。

Mask 的 4,395 次历史工具消息呈现机会中，2,199 次保留原文。把当轮下一条实际命令的标识符与先前工具输出匹配，488 条字面关联只有 1 条在所发视图中完全找不到，出现在 Requests 的第 40 次请求。唯一解决状态转换的 Pytest 两臂均未出现这种字面缺失。屏蔽大量正文不等于丢失模型随后引用的标识符。这一计数也无法识别没有复述的约束、隐含依赖或证据解释错误。

## Summary Delivery and Evidence Loss

预注册的 Requests 与 Astropy 均在第 16 次请求发起首次递归摘要，均到达 768 Token 输出上限。两次按实结算，耗时分别为 4.406 和 4.270 秒，共 ¥0.017899。运行时拒绝截断文本，均以空提交终止。两题全部主辅调用合计 ¥0.050125，完整摘要进入主调用的次数为零。[Requests](https://github.com/CY-999/PatchLedger/actions/runs/46652880726) · [Astropy](https://github.com/CY-999/PatchLedger/actions/runs/46653714397)

随后只把辅助输出上限改为 2,048，在同两题各做一次探索性诊断。Requests 两次辅助响应分别为 247、1,298 Token，Astropy 一次为 952 Token，三份文本均逐字进入下一次主请求。两题辅助调用合计 14,354 输入、2,497 输出 Token、13.923 秒和 ¥0.020328，主辅总计 ¥0.081946。Requests 在补充夹具下被官方判为解决，Astropy 未解决，均主动提交。与原摘要臂相比，两题首次命令文本分歧分别在第 2 和第 1 个动作批次，早于摘要。这个补充实验验证了真实交接及其成本，无法估计单独提高上限带来的解决率增益。[Requests](https://github.com/CY-999/PatchLedger/actions/runs/46655977050) · [Astropy](https://github.com/CY-999/PatchLedger/actions/runs/46656912797)

复核交接内容时，Requests 摘要保留了两种调用路径的返回类型差异，下一份摘要却遗失了原复现是如何构造响应的。Astropy 摘要正确保留缺少构建依赖的事实，却将一次隐藏错误输出且未返回匹配的搜索概括为“任何位置都没有该文件”。即使收到完整文本和正确引用，仍应给模型提供回查原始观测及其适用范围的途径。

## Hypotheses from the Trajectories

1. **按任务状态保留验证证据，允许回取原始观测**。一条实证线索来自 Requests 的递归交接。第二份摘要仍记得两种路径的返回类型不同，却无法确定复现是否进行了真实 HTTP 请求。原始工具命令完整保留了本地构造响应的做法。将任务要求、受影响路径、已验证行为、失败和基线对照一起保留，并记录对应代码版本。较长日志按原始工具调用 ID 回取。Sphinx 的冲突证据可见但被误读，Flask 和 Django 的既有测试没有覆盖目标，seaborn 的基线对照却有明确价值。可在相同决策前缀处分支，检查能否增加目标行为验证、减少误判，并提高主动提交的官方解决率。风险是错误的状态摘要会固化误判，额外回取还会占用有限动作。
2. **保留可缓存前缀的分批压缩**。比较固定屏蔽窗口与较少改写早期消息的分批更新，使用相同模型、动作预算及证据可见性约束。首要检验解决率，其次检验相同成功数下的未命中 Token、含辅助调用的费用和延迟。当前十对实验支持测量这个问题，但前缀重写、轨迹长度及服务端共享缓存的效应尚未独立识别。过迟压缩也可能延长冗余上下文。

SymPy 和旧 Pytest 的终止发生在步数上限，scikit-learn 的终止发生在工具时间上限。这些轨迹没有测量扩大窗口或调用上限的效果。

## Measurement and Reproduction

上下文对照共完成 31 次工作流，其中 28 次真实推理、3 次仅评分。729 个服务端请求（包含 5 个辅助摘要）和 797 次工具动作合计 7,621,885 输入及 155,965 输出 Token。模型请求与返回别名均为 `deepseek-flash`，归档返回相同的服务端指纹 `bc19ba97cbe016479903222bb1578db6`。这些调用均在同一低峰计价时段。按服务端用量和对应时段费率估算，模型费用为 ¥1.85959558。

Runner 作业合计 8,615 秒，逐作业向上取整为 177 分钟。两次 Requests 复核和候选验收的模型费用均为零。

固定任务提交 `0ddadf2`，核心配对提交 `bfbf928`，隔离评分与预注册摘要提交 `6ad7aae`，摘要上限诊断提交 `955e24a`。本地 `artifacts/context-study/<运行ID>/` 下的 ZIP 和 `collection.json` 保存原始轨迹、逐次发送视图、预测、独立验收与校验和。`results.json` 汇总用量和官方分，`trace-diagnosis.json` 记录请求级证据，`archive-audit.json` 记录复算核对结果。全部 212 个归档文件通过 SHA-256 核验。两套本地入口逐次复算了 28 份推理轨迹，729 次用量均对齐。本地测试 49 项，48 项通过、1 项需要本地 Linux Docker 而跳过。开发集的十个实例每臂各运行一次。封存的 60 个正式实例未用于这组实验的推理、选窗或评分。[运行入口](../README.md) · [计价口径与冻结任务](../experiments/context-protocol.md)
