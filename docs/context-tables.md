# Context Policies by Instance

表内记录冻结的探索性开发样本。运行链接对应原始 GitHub Actions 作业。原始基线取自历史运行，同一新增题的 Full 与 Mask 使用相同的 Runtime 和验收环境。

## Runtime Comparison on Baseline Tasks

| 实例 | 冻结基线 | 终止 | Reliable Full | 终止 | 调用 旧 / 新 | 峰值输入 旧 / 新 | 费用 ¥ 旧 / 新 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| pytest-dev__pytest-5103 | [empty_patch](https://github.com/CY-999/PatchLedger/actions/runs/46605564773) | ContextLimit | [empty_patch](https://github.com/CY-999/PatchLedger/actions/runs/46628660457) | LimitsExceeded | 31 / 50 | 29516 / 34998 | 0.15841 / 0.09238 |
| sphinx-doc__sphinx-7686 | [unresolved](https://github.com/CY-999/PatchLedger/actions/runs/46606638306) | Submitted | [empty_patch](https://github.com/CY-999/PatchLedger/actions/runs/46629658130) | LimitsExceeded | 15 / 50 | 9515 / 32211 | 0.03869 / 0.10463 |
| django__django-10914 | [resolved](https://github.com/CY-999/PatchLedger/actions/runs/46607472674) | Submitted | [resolved](https://github.com/CY-999/PatchLedger/actions/runs/46630777347) | Submitted | 16 / 19 | 11487 / 13217 | 0.04862 / 0.02596 |
| sympy__sympy-11400 | [unresolved](https://github.com/CY-999/PatchLedger/actions/runs/46608332221) | Submitted | [resolved](https://github.com/CY-999/PatchLedger/actions/runs/46631647599) | Submitted | 26 / 31 | 15627 / 16712 | 0.06954 / 0.03726 |

## Paired Development Instances

| 实例 | Full | Observation Masking | LLM Summarization | 探索性 Summary 2048 | Mask − Full 输入 Token | Mask − Full ¥ |
| --- | --- | --- | --- | --- | --- | --- |
| psf__requests-3362 | [unresolved](https://github.com/CY-999/PatchLedger/actions/runs/46632719838) | [unresolved](https://github.com/CY-999/PatchLedger/actions/runs/46633571208) | [empty_patch](https://github.com/CY-999/PatchLedger/actions/runs/46652880726) | [resolved](https://github.com/CY-999/PatchLedger/actions/runs/46655977050) | 297362 | 0.22331 |
| astropy__astropy-7746 | [unresolved](https://github.com/CY-999/PatchLedger/actions/runs/46635374592) | [unresolved](https://github.com/CY-999/PatchLedger/actions/runs/46634513845) | [empty_patch](https://github.com/CY-999/PatchLedger/actions/runs/46653714397) | [unresolved](https://github.com/CY-999/PatchLedger/actions/runs/46656912797) | -220500 | 0.05713 |
| scikit-learn__scikit-learn-10297 | [empty_patch](https://github.com/CY-999/PatchLedger/actions/runs/46636222977) | [empty_patch](https://github.com/CY-999/PatchLedger/actions/runs/46637215295) | 未列入补充批次 | — | -4723 | -0.00229 |
| sphinx-doc__sphinx-8273 | [unresolved](https://github.com/CY-999/PatchLedger/actions/runs/46638919961) | [unresolved](https://github.com/CY-999/PatchLedger/actions/runs/46638148735) | 未列入补充批次 | — | 11162 | 0.02825 |
| pallets__flask-5063 | [unresolved](https://github.com/CY-999/PatchLedger/actions/runs/46639829766) | [unresolved](https://github.com/CY-999/PatchLedger/actions/runs/46640887398) | 未列入补充批次 | — | -703346 | -0.05826 |
| sympy__sympy-13146 | [empty_patch](https://github.com/CY-999/PatchLedger/actions/runs/46642799862) | [empty_patch](https://github.com/CY-999/PatchLedger/actions/runs/46641712786) | 未列入补充批次 | — | -133073 | 0.23978 |
| mwaskom__seaborn-2848 | [resolved](https://github.com/CY-999/PatchLedger/actions/runs/46643860706) | [resolved](https://github.com/CY-999/PatchLedger/actions/runs/46645086416) | 未列入补充批次 | — | -53411 | 0.12508 |
| django__django-11283 | [unresolved](https://github.com/CY-999/PatchLedger/actions/runs/46646918371) | [unresolved](https://github.com/CY-999/PatchLedger/actions/runs/46646043715) | 未列入补充批次 | — | -25543 | 0.01833 |
| pylint-dev__pylint-7993 | [resolved](https://github.com/CY-999/PatchLedger/actions/runs/46647787130) | [resolved](https://github.com/CY-999/PatchLedger/actions/runs/46648666119) | 未列入补充批次 | — | 75832 | 0.07008 |
| pytest-dev__pytest-8906 | [unresolved](https://github.com/CY-999/PatchLedger/actions/runs/46650522289) | [resolved](https://github.com/CY-999/PatchLedger/actions/runs/46649690704) | 未列入补充批次 | — | -38232 | 0.02744 |

## Paired Outcome Transitions

| 对照 | 未解决→解决 | 解决→未解决 | 均解决 | 均未解决 | 无完整可判配对 |
| --- | --- | --- | --- | --- | --- |
| 历史基线 → Reliable Full | 1 | 0 | 1 | 2 | 0 |
| Full → Mask | 1 | 0 | 2 | 7 | 0 |
| 同评分环境 Full → Summary | 0 | 0 | 0 | 1 | 1 |

empty_patch 计为可判定的未解决，官方跳过其测试。基础设施失败、缺失评分及未派发的臂列入不可判配对。

Requests 摘要行使用补充夹具。只在其评分环境和原 Full 补丁的复验均通过环境核验时，才将两者计入 Full → Summary 转换。

## Outcome Denominators

| 组别 | 预定 | 派发记录 | 已结束 | 可判 | 确认解决/预定 | 解决/派发 | 解决/可判 | 空补丁 | 基础设施失败 | 已结束但不可判 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 旧题 Full | 4 | 4 | 4 | 4 | 2/4 (50.0%) | 2/4 (50.0%) | 2/4 (50.0%) | 2 | 0 | 0 |
| 新题 Full | 10 | 10 | 10 | 10 | 2/10 (20.0%) | 2/10 (20.0%) | 2/10 (20.0%) | 2 | 0 | 0 |
| 新题 Mask | 10 | 10 | 10 | 10 | 3/10 (30.0%) | 3/10 (30.0%) | 3/10 (30.0%) | 2 | 0 | 0 |
| 新题 Summary | 2 | 2 | 2 | 2 | 0/2 (0.0%) | 0/2 (0.0%) | 0/2 (0.0%) | 2 | 0 | 0 |
| 探索性 Summary 2048 | 2 | 2 | 2 | 2 | 1/2 (50.0%) | 1/2 (50.0%) | 1/2 (50.0%) | 0 | 0 | 0 |

派发记录包括尚待对账的意图。基础设施失败包含在最后一列。任一工作流的 success 仅表示作业成功结束。

## Measured Token and Resource Usage

| 组别 | 总输入 / 输出 Token | 含摘要输入 / 输出 | 缓存命中 | 总费用 ¥ | 统一峰价等值 ¥ | 主模型 ¥ | 摘要 ¥ | 摘要延迟秒 | Runner 秒 | 逐作业进位分 | 预算占用分 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 旧题 Full | 2,426,484 / 36,246 | 0 / 0 | 2358400/2426484 (97.2%) | 0.26024 | 0.52047 | 0.26024 | 0.00000 | 0 | 1176 | 23 | 31 |
| 新题 Full | 2,768,660 / 51,676 | 0 / 0 | 2659327/2768660 (96.1%) | 0.36922 | 0.73845 | 0.36922 | 0.00000 | 0 | 3063 | 62 | 82 |
| 新题 Mask | 1,974,188 / 52,641 | 0 / 0 | 1108864/1974188 (56.2%) | 1.09807 | 2.19613 | 1.09807 | 0.00000 | 0 | 2883 | 60 | 80 |
| 新题 Summary | 179,423 / 5,621 | 11,755 / 1,536 | 154880/179423 (86.3%) | 0.05012 | 0.10025 | 0.03223 | 0.01790 | 8.68 | 464 | 10 | 14 |
| 探索性 Summary 2048 | 273,130 / 9,781 | 14,354 / 2,497 | 235008/273130 (86.0%) | 0.08195 | 0.16389 | 0.06162 | 0.02033 | 13.92 | 555 | 12 | 16 |

费用按服务端用量和时段计算，完整计价未知记为 —。峰价等值统一按每百万命中、未命中与输出 Token 的 0.04、2、8 元换算，可区分时段折扣和策略开销。摘要占总用量的一部分。Runner 秒取作业起止时长，逐作业进位是账单估计，预算占用另含安全余量及未完成预留。

## Per-Run Measurements

| 实例 | 条件 | 官方结果 | 终止 | 输入 / 输出 | 单轮输入峰值 | 缓存命中 | 请求/含摘要/工具 | 交接使用/截断/未见使用/未核实 | 费用 ¥ | 端到端秒 | Runner 秒 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| pytest-dev__pytest-5103 | 旧题 Full | [empty_patch](https://github.com/CY-999/PatchLedger/actions/runs/46628660457) | LimitsExceeded | 1,014,757 / 11,692 | 34998 | 988928/1014757 (97.5%) | 50 / 0 / 50 | — | 0.09238 | 309 | 299 |
| sphinx-doc__sphinx-7686 | 旧题 Full | [empty_patch](https://github.com/CY-999/PatchLedger/actions/runs/46629658130) | LimitsExceeded | 923,976 / 17,005 | 32211 | 905472/923976 (98.0%) | 50 / 0 / 52 | — | 0.10463 | 353 | 344 |
| django__django-10914 | 旧题 Full | [resolved](https://github.com/CY-999/PatchLedger/actions/runs/46630777347) | Submitted | 164,337 / 3,070 | 13217 | 153728/164337 (93.5%) | 19 / 0 / 23 | — | 0.02596 | 287 | 278 |
| sympy__sympy-11400 | 旧题 Full | [resolved](https://github.com/CY-999/PatchLedger/actions/runs/46631647599) | Submitted | 323,414 / 4,479 | 16712 | 310272/323414 (95.9%) | 31 / 0 / 38 | — | 0.03726 | 264 | 255 |
| psf__requests-3362 | 新题 Full | [unresolved](https://github.com/CY-999/PatchLedger/actions/runs/46632719838) | Submitted | 159,933 / 4,016 | 11275 | 150912/159933 (94.4%) | 23 / 0 / 28 | — | 0.02810 | 269 | 261 |
| astropy__astropy-7746 | 新题 Full | [unresolved](https://github.com/CY-999/PatchLedger/actions/runs/46635374592) | Submitted | 389,319 / 6,928 | 18658 | 376064/389319 (96.6%) | 35 / 0 / 35 | — | 0.04849 | 278 | 268 |
| scikit-learn__scikit-learn-10297 | 新题 Full | [empty_patch](https://github.com/CY-999/PatchLedger/actions/runs/46636222977) | ToolTimeout | 26,049 / 1,259 | 6553 | 20480/26049 (78.6%) | 6 / 0 / 6 | — | 0.01101 | 321 | 313 |
| sphinx-doc__sphinx-8273 | 新题 Full | [unresolved](https://github.com/CY-999/PatchLedger/actions/runs/46638919961) | Submitted | 83,447 / 2,253 | 8949 | 77696/83447 (93.1%) | 15 / 0 / 15 | — | 0.01632 | 298 | 290 |
| pallets__flask-5063 | 新题 Full | [unresolved](https://github.com/CY-999/PatchLedger/actions/runs/46639829766) | Submitted | 776,600 / 12,274 | 27300 | 756736/776600 (97.4%) | 48 / 0 / 54 | — | 0.08409 | 372 | 363 |
| sympy__sympy-13146 | 新题 Full | [empty_patch](https://github.com/CY-999/PatchLedger/actions/runs/46642799862) | LimitsExceeded | 628,250 / 8,755 | 22369 | 612223/628250 (97.4%) | 50 / 0 / 50 | — | 0.06329 | 369 | 361 |
| mwaskom__seaborn-2848 | 新题 Full | [resolved](https://github.com/CY-999/PatchLedger/actions/runs/46643860706) | Submitted | 308,850 / 5,350 | 16921 | 294784/308850 (95.4%) | 30 / 0 / 30 | — | 0.04136 | 403 | 395 |
| django__django-11283 | 新题 Full | [unresolved](https://github.com/CY-999/PatchLedger/actions/runs/46646918371) | Submitted | 117,827 / 4,942 | 11969 | 110976/117827 (94.2%) | 16 / 0 / 20 | — | 0.02884 | 271 | 260 |
| pylint-dev__pylint-7993 | 新题 Full | [resolved](https://github.com/CY-999/PatchLedger/actions/runs/46647787130) | Submitted | 118,598 / 2,957 | 10603 | 109696/118598 (92.5%) | 16 / 0 / 20 | — | 0.02292 | 284 | 275 |
| pytest-dev__pytest-8906 | 新题 Full | [unresolved](https://github.com/CY-999/PatchLedger/actions/runs/46650522289) | Submitted | 159,787 / 2,942 | 13492 | 149760/159787 (93.7%) | 18 / 0 / 22 | — | 0.02479 | 285 | 277 |
| psf__requests-3362 | 新题 Mask | [unresolved](https://github.com/CY-999/PatchLedger/actions/runs/46633571208) | Submitted | 457,295 / 13,006 | 17610 | 263168/457295 (57.5%) | 46 / 0 / 55 | — | 0.25141 | 301 | 291 |
| astropy__astropy-7746 | 新题 Mask | [unresolved](https://github.com/CY-999/PatchLedger/actions/runs/46634513845) | Submitted | 168,819 / 3,925 | 9807 | 80512/168819 (47.7%) | 25 / 0 / 25 | — | 0.10562 | 284 | 275 |
| scikit-learn__scikit-learn-10297 | 新题 Mask | [empty_patch](https://github.com/CY-999/PatchLedger/actions/runs/46637215295) | ToolTimeout | 21,326 / 1,020 | 6348 | 17024/21326 (79.8%) | 5 / 0 / 6 | — | 0.00872 | 308 | 299 |
| sphinx-doc__sphinx-8273 | 新题 Mask | [unresolved](https://github.com/CY-999/PatchLedger/actions/runs/46638148735) | Submitted | 94,609 / 2,322 | 7028 | 60544/94609 (64.0%) | 18 / 0 / 18 | — | 0.04456 | 260 | 251 |
| pallets__flask-5063 | 新题 Mask | [unresolved](https://github.com/CY-999/PatchLedger/actions/runs/46640887398) | Submitted | 73,254 / 2,037 | 7574 | 56704/73254 (77.4%) | 13 / 0 / 17 | — | 0.02583 | 280 | 272 |
| sympy__sympy-13146 | 新题 Mask | [empty_patch](https://github.com/CY-999/PatchLedger/actions/runs/46641712786) | LimitsExceeded | 495,177 / 13,815 | 17455 | 252416/495177 (51.0%) | 50 / 0 / 50 | — | 0.30307 | 370 | 359 |
| mwaskom__seaborn-2848 | 新题 Mask | [resolved](https://github.com/CY-999/PatchLedger/actions/runs/46645086416) | Submitted | 255,439 / 4,564 | 14450 | 109440/255439 (42.8%) | 27 / 0 / 33 | — | 0.16644 | 307 | 298 |
| django__django-11283 | 新题 Mask | [unresolved](https://github.com/CY-999/PatchLedger/actions/runs/46646043715) | Submitted | 92,284 / 4,244 | 8759 | 63360/92284 (68.7%) | 15 / 0 / 17 | — | 0.04717 | 277 | 269 |
| pylint-dev__pylint-7993 | 新题 Mask | [resolved](https://github.com/CY-999/PatchLedger/actions/runs/46648666119) | Submitted | 194,430 / 5,094 | 9830 | 124288/194430 (63.9%) | 26 / 0 / 31 | — | 0.09300 | 324 | 316 |
| pytest-dev__pytest-8906 | 新题 Mask | [resolved](https://github.com/CY-999/PatchLedger/actions/runs/46649690704) | Submitted | 121,555 / 2,614 | 8844 | 81408/121555 (67.0%) | 19 / 0 / 23 | — | 0.05223 | 263 | 253 |
| psf__requests-3362 | 新题 Summary | [empty_patch](https://github.com/CY-999/PatchLedger/actions/runs/46652880726) | ValueError | 95,284 / 3,225 | 8746 | 82176/95284 (86.2%) | 16 / 1 / 19 | 0 / 1 / 0 / 0 | 0.02765 | 270 | 261 |
| astropy__astropy-7746 | 新题 Summary | [empty_patch](https://github.com/CY-999/PatchLedger/actions/runs/46653714397) | ValueError | 84,139 / 2,396 | 8540 | 72704/84139 (86.4%) | 16 / 1 / 15 | 0 / 1 / 0 / 0 | 0.02247 | 212 | 203 |
| psf__requests-3362 | 探索性 Summary 2048 | [resolved](https://github.com/CY-999/PatchLedger/actions/runs/46655977050) | Submitted | 135,441 / 4,846 | 7173 | 114304/135441 (84.4%) | 26 / 2 / 26 | 2 / 0 / 0 / 0 | 0.04281 | 278 | 268 |
| astropy__astropy-7746 | 探索性 Summary 2048 | [unresolved](https://github.com/CY-999/PatchLedger/actions/runs/46656912797) | Submitted | 137,689 / 4,935 | 10146 | 120704/137689 (87.7%) | 20 / 1 / 19 | 1 / 0 / 0 / 0 | 0.03914 | 296 | 287 |

摘要交接按辅助请求计数。交接使用要求在后续主请求中找到相同摘要，截断要求响应长度、输出上限与退出证据相符。已接受但未见后续使用、证据不足的请求各自单列。

## Trajectory Diagnostics

| 组别 | 终止状态 | 轨迹核验 | 实际改变发送历史的运行 | 后续动作引用在视图缺失/已关联 | 外层成功但管道阶段失败 | 交接使用/截断/未见使用/未核实 |
| --- | --- | --- | --- | --- | --- | --- |
| 旧题 Full | LimitsExceeded=2, Submitted=2 | verified=4 | 0 | 0/404 | 10 | — |
| 新题 Full | LimitsExceeded=1, Submitted=8, ToolTimeout=1 | verified=10 | 0 | 0/517 | 5 | — |
| 新题 Mask | LimitsExceeded=1, Submitted=8, ToolTimeout=1 | verified=10 | 9 | 1/488 | 8 | — |
| 新题 Summary | ValueError=2 | verified=2 | 0 | 0/39 | 1 | 0 / 2 / 0 / 0 |
| 探索性 Summary 2048 | Submitted=2 | verified=2 | 2 | 0/54 | 1 | 3 / 0 / 0 / 0 |

引用依据路径、符号等字面关联。轨迹计数限于通过核验的请求视图。字面匹配用于定位候选证据，其对后续决策的影响需要干预实验测量。

## Independent Candidate Grading

| 实例 | 原始主动提交 | 候选评分 | 字节与源一致 | Runner 秒 | 逐作业进位分 | 预算占用分 |
| --- | --- | --- | --- | --- | --- | --- |
| pytest-dev__pytest-5103 | [empty_patch](https://github.com/CY-999/PatchLedger/actions/runs/46628660457) | [unresolved](https://github.com/CY-999/PatchLedger/actions/runs/46654749487) | True | 150 | 4 | 6 |

候选评分使用原始运行的终态工作区。原模型主动提交的评分保持在原组。候选单列，不进入解决率分母或模型用量组。

## Context Growth and Repeated Observations

| 组别 | 核验轨迹 | 每题首轮 / 末轮 / 峰值输入中位数 | system / user / assistant / tool 占比 | 主调用选择后 / 同轨迹完整历史 | 相邻请求完整共同前缀占比 | 命令原样重复 | 其中反馈原样重复 | 文件路径再访 | 其中间隔可能写入 | 至少 2 KiB 的测试反馈 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 旧题 Full | 4 | 1,642 / 24,462 / 24,462 | 0.1% / 8.6% / 31.6% / 59.7% | 100.0% | 96.0% | 5 | 1 | 44 | 8 | 0 |
| 新题 Full | 10 | 1,655 / 12,730 / 12,730 | 0.2% / 12.2% / 32.9% / 54.7% | 100.0% | 94.6% | 6 | 2 | 61 | 16 | 3 |
| 新题 Mask | 10 | 1,655 / 8,424 / 9,326 | 0.3% / 15.8% / 43.2% / 40.7% | 74.2% | 55.7% | 1 | 1 | 74 | 13 | 0 |
| 新题 Summary | 2 | 1,694 / 8,643 / 8,643 | 0.4% / 29.5% / 16.6% / 53.5% | 100.0% | 83.9% | 0 | 0 | 6 | 1 | 0 |
| 探索性 Summary 2048 | 2 | 1,694 / 8,488 / 8,660 | 0.4% / 26.4% / 27.8% / 45.4% | 86.1% | 80.2% | 0 | 0 | 10 | 2 | 0 |

首末轮与峰值采用服务端报告的主模型输入 Token。角色占比按各次实际请求的消息累加，用固定代理分词器估计，包含摘要请求，不计工具 schema。同轨迹比例固定实际动作序列，按主调用消息的代理 Token 加权。完整前缀比包括辅助调用，工具定义改变时计零。服务端的真实命中见用量表。文件路径再访可包含不同范围的读取。期间的写入依据命令文本识别。重新验证修改与读取新行都有可能产生重复计数。

## First Divergence Between Paired Runs

| 实例 | 首请求字节相同 | 首次命令批文本不同的轮次 | 首次真正屏蔽旧观测的请求 |
| --- | --- | --- | --- |
| psf__requests-3362 | True | 1 | 12 |
| astropy__astropy-7746 | True | 1 | 12 |
| scikit-learn__scikit-learn-10297 | True | 1 | — |
| sphinx-doc__sphinx-8273 | True | 3 | 12 |
| pallets__flask-5063 | True | 2 | 12 |
| sympy__sympy-13146 | True | 1 | 12 |
| mwaskom__seaborn-2848 | True | 1 | 12 |
| django__django-11283 | True | 1 | 12 |
| pylint-dev__pylint-7993 | True | 2 | 12 |
| pytest-dev__pytest-8906 | True | 3 | 12 |

比较同一实例的完整 HTTP 请求体哈希与按顺序拼成的工具命令批哈希。首批不同可以只是命令写法不同。若早于屏蔽触发，之后的解题和费用差异同时包含两条独立采样路径的影响。

## Grading Environment Sensitivity on Requests

| 条件 | 初评 | 复评 | 补丁字节核验 | 满足全部环境采用条件 | Runner 秒 | 逐作业进位分 | 预算占用分 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| full | [unresolved](https://github.com/CY-999/PatchLedger/actions/runs/46632719838) | [resolved](https://github.com/CY-999/PatchLedger/actions/runs/46651545755) | True | False | 146 | 3 | 4 |
| mask | [unresolved](https://github.com/CY-999/PatchLedger/actions/runs/46633571208) | [resolved](https://github.com/CY-999/PatchLedger/actions/runs/46652174548) | True | False | 178 | 3 | 4 |

两臂尚未同时满足同一评分版本、同补丁、真实夹具探针成功及无残余已知环境错误条件，未计算替换后的组解决率。

## Aggregate Resource Usage

| 已结束作业组 | 已结算费用 ¥ | Runner 秒 | 逐作业进位分 | 预算占用分（含待对账） |
| --- | --- | --- | --- | --- |
| 31 | 1.85960 | 8615 | 177 | 237 |
