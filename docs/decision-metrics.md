# Execution Recovery and Decision Policies by Instance

模型调用与 Token 取自已结算请求。费用按服务端用量及调用时段记录。所有已完成的配对均核对首请求、任务镜像、模型参数、预算、主动预测与官方评分。

## Model Submissions

| 来源 | 实例 | 策略 | 官方状态 | 终态 | 模型 / 工具 | 输入 / 输出 | 命中 / 未命中 | 峰值输入 | 时段费用 ¥ | 统一低峰 ¥ | 工作流秒 | 恢复 / 超时 | 决策提示 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 历史 Full | pallets__flask-5063 | full | [unresolved](https://github.com/CY-999/PatchLedger/actions/runs/46639829766) | Submitted | 48 / 54 | 776600 / 12274 | 756736 / 19864 | 27300 | 0.08409472 | 0.08409472 | 372 | 0 / 0 | 0 |
| 历史 Full | mwaskom__seaborn-2848 | full | [resolved](https://github.com/CY-999/PatchLedger/actions/runs/46676717299) | Submitted | 30 / 30 | 306366 / 5527 | 294400 / 11966 | 16863 | 0.03996200 | 0.039962 | 367 | 0 / 0 | 0 |
| 历史 Full | scikit-learn__scikit-learn-14087 | full | [empty_patch](https://github.com/CY-999/PatchLedger/actions/runs/46681090561) | ToolTimeout | 3 / 5 | 11786 / 453 | 8320 / 3466 | 5693 | 0.00544440 | 0.0054444 | 338 | 0 / 1 | 0 |
| 历史 Full | django__django-16379 | full | [resolved](https://github.com/CY-999/PatchLedger/actions/runs/46683589856) | Submitted | 6 / 7 | 20073 / 687 | 16128 / 3945 | 4195 | 0.00701556 | 0.00701556 | 514 | 0 / 0 | 0 |
| 历史 Full | sympy__sympy-19254 | full | [unresolved](https://github.com/CY-999/PatchLedger/actions/runs/46685585874) | Submitted | 20 / 24 | 162399 / 3289 | 152448 / 9951 | 12639 | 0.02615596 | 0.02615596 | 307 | 0 / 0 | 0 |
| discovery | scikit-learn__scikit-learn-14087 | execution-recovery | [empty_patch](https://github.com/CY-999/PatchLedger/actions/runs/46818740286) | ToolTimeout | 6 / 8 | 29911 / 693 | 27520 / 2391 | 6189 | 0.00571340 | 0.0057134 | 239 | 1 / 2 | 0 |
| discovery | scikit-learn__scikit-learn-14087 | decision-recovery | [empty_patch](https://github.com/CY-999/PatchLedger/actions/runs/46818748556) | ToolTimeout | 9 / 11 | 56138 / 1240 | 52096 / 4042 | 9151 | 0.01004392 | 0.01004392 | 245 | 1 / 2 | 0 |
| discovery | mwaskom__seaborn-2848 | execution-recovery | [resolved](https://github.com/CY-999/PatchLedger/actions/runs/46818758274) | Submitted | 26 / 26 | 239146 / 3951 | 227200 / 11946 | 15819 | 0.03229400 | 0.032294 | 270 | 0 / 0 | 0 |
| discovery | mwaskom__seaborn-2848 | decision-recovery | [unresolved](https://github.com/CY-999/PatchLedger/actions/runs/46818768878) | Submitted | 24 / 30 | 261633 / 3887 | 249088 / 12545 | 16610 | 0.03307476 | 0.03307476 | 339 | 1 / 1 | 0 |
| discovery | pallets__flask-5063 | decision-recovery | [unresolved](https://github.com/CY-999/PatchLedger/actions/runs/46819447881) | Submitted | 39 / 49 | 582218 / 12472 | 566016 / 16202 | 27042 | 0.07741032 | 0.07741032 | 308 | 0 / 0 | 0 |
| discovery | sympy__sympy-19254 | decision-recovery | [empty_patch](https://github.com/CY-999/PatchLedger/actions/runs/46819457934) | LimitsExceeded | 50 / 54 | 835134 / 22436 | 819840 / 15294 | 30899 | 0.12143480 | 0.1214348 | 283 | 0 / 0 | 1 |
| discovery | django__django-16379 | decision-recovery | [resolved](https://github.com/CY-999/PatchLedger/actions/runs/46819467261) | Submitted | 5 / 7 | 16875 / 785 | 15616 / 1259 | 4376 | 0.00471132 | 0.00471132 | 249 | 0 / 0 | 0 |
| validation | pallets__flask-4045 | full | [unresolved](https://github.com/CY-999/PatchLedger/actions/runs/46821417360) | Submitted | 11 / 17 | 65597 / 1597 | 57472 / 8125 | 9038 | 0.03132488 | 0.01566244 | 171 | 0 / 0 | 0 |
| validation | pallets__flask-4045 | execution-recovery | [unresolved](https://github.com/CY-999/PatchLedger/actions/runs/46821430572) | Submitted | 16 / 19 | 122585 / 2132 | 113280 / 9305 | 11397 | 0.04019720 | 0.0200986 | 182 | 0 / 0 | 0 |
| validation | sympy__sympy-13647 | execution-recovery | [resolved](https://github.com/CY-999/PatchLedger/actions/runs/46821439508) | Submitted | 17 / 21 | 158808 / 2648 | 149504 / 9304 | 12769 | 0.04577216 | 0.02288608 | 265 | 0 / 0 | 0 |
| validation | sympy__sympy-13647 | full | [resolved](https://github.com/CY-999/PatchLedger/actions/runs/46821452355) | Submitted | 17 / 21 | 148025 / 2807 | 137472 / 10553 | 12059 | 0.04906088 | 0.02453044 | 193 | 0 / 0 | 0 |
| validation | pylint-dev__pylint-7228 | full | [unresolved](https://github.com/CY-999/PatchLedger/actions/runs/46821991370) | Submitted | 49 / 63 | 899580 / 9746 | 878717 / 20863 | 29386 | 0.15484268 | 0.07742134 | 307 | 0 / 0 | 0 |
| validation | pylint-dev__pylint-7228 | execution-recovery | [unresolved](https://github.com/CY-999/PatchLedger/actions/runs/46822001226) | Submitted | 18 / 24 | 152133 / 2894 | 141696 / 10437 | 12178 | 0.04969384 | 0.02484692 | 189 | 0 / 0 | 0 |
| validation | scikit-learn__scikit-learn-13142 | execution-recovery | [empty_patch](https://github.com/CY-999/PatchLedger/actions/runs/46822126722) | ToolTimeout | 11 / 13 | 66692 / 1553 | 59520 / 7172 | 7691 | 0.02914880 | 0.0145744 | 240 | 1 / 2 | 0 |
| validation | scikit-learn__scikit-learn-13142 | full | [empty_patch](https://github.com/CY-999/PatchLedger/actions/runs/46822582336) | ToolTimeout | 5 / 6 | 20990 / 914 | 17664 / 3326 | 5986 | 0.01467056 | 0.00733528 | 248 | 0 / 1 | 0 |
| validation | django__django-11001 | full | [resolved](https://github.com/CY-999/PatchLedger/actions/runs/46822920457) | Submitted | 9 / 10 | 31700 / 1132 | 27392 / 4308 | 4762 | 0.01876768 | 0.00938384 | 169 | 0 / 0 | 0 |
| validation | django__django-11001 | execution-recovery | [resolved](https://github.com/CY-999/PatchLedger/actions/runs/46822935571) | Submitted | 8 / 9 | 28281 / 1127 | 25600 / 2681 | 4788 | 0.01540200 | 0.007701 | 231 | 0 / 0 | 0 |
| validation | sphinx-doc__sphinx-8713 | execution-recovery | [unscored](https://github.com/CY-999/PatchLedger/actions/runs/46823398036) | Submitted | 10 / 10 | 41263 / 1147 | 35712 / 5551 | 5832 | 0.02170648 | 0.01085324 | 116 | 0 / 0 | 0 |
| validation | sphinx-doc__sphinx-8713 | full | [resolved](https://github.com/CY-999/PatchLedger/actions/runs/46823527341) | Submitted | 7 / 7 | 29919 / 971 | 25728 / 4191 | 6375 | 0.01717912 | 0.00858956 | 154 | 0 / 0 | 0 |

## Independent Scoring of Terminal Candidates

| 实例 | 原运行 | 候选 SHA-256 | 原主动结果 | 候选评分 | 评分异常 | Runner 分钟 |
| --- | --- | --- | --- | --- | --- | --- |
| mwaskom__seaborn-2848 | 46672588787 | 33cf38cf413f16413c96399b1ee096f19d28dc667535aeac88f12ca32cbd87a6 | empty_patch | [resolved](https://github.com/CY-999/PatchLedger/actions/runs/46817585343) | — | 3 |
| pallets__flask-5063 | 46672608188 | 4a78f120a55d3de0be041f9752d00dd0f7a19822094abe31be850d234593cbf9 | empty_patch | [unresolved](https://github.com/CY-999/PatchLedger/actions/runs/46817594987) | — | 2 |
| sympy__sympy-13146 | 46673601905 | 1cd834293e7d2c506e2a56918f1c7007365dc89ad09edcdc6e67b6fab28bfab0 | empty_patch | [unresolved](https://github.com/CY-999/PatchLedger/actions/runs/46817608095) | — | 2 |
| sympy__sympy-13146 | 46675354476 | cbb6cc3fdbc003bfeb48b61346ef92650eac25e54373f59306b5a1e13ebaf452 | empty_patch | [unscored](https://github.com/CY-999/PatchLedger/actions/runs/46817618388) | tests_timed_out | 7 |
| mwaskom__seaborn-2848 | 46676733582 | b5e2b5f798027b585deb9b46807a854a6eb77cc3cf127b9aa6e624568da13836 | empty_patch | [resolved](https://github.com/CY-999/PatchLedger/actions/runs/46817895752) | — | 2 |
| sympy__sympy-13146 | 46678215585 | e46e90892aed76cc73ee333ceb35b5aa74b2b58e1d82913e68f9683458fb0538 | empty_patch | [unresolved](https://github.com/CY-999/PatchLedger/actions/runs/46817904066) | — | 2 |
| sympy__sympy-19254 | 46685095743 | f4819097cd378481d3b769c436a56311993fd5870ddb827fba6ab9c80411a8aa | empty_patch | [unresolved](https://github.com/CY-999/PatchLedger/actions/runs/46817996236) | — | 2 |
| sympy__sympy-19254 | 46685568498 | 86e41abe8e31aeb68a28d8d659f0a53c02301ff3e022120a68fcbf0bfb1af04e | empty_patch | [unresolved](https://github.com/CY-999/PatchLedger/actions/runs/46818216437) | — | 2 |
| sphinx-doc__sphinx-10325 | 46686376255 | cd732cd78e3272caa5c0a9dd25a145a8b828d3997ad4d520078615f8a009cbce | empty_patch | [resolved](https://github.com/CY-999/PatchLedger/actions/runs/46818228087) | — | 2 |
| sphinx-doc__sphinx-10325 | 46687309773 | 24802d086321f88038207d359a701b678279abd55052f95f8026623ed21d5dbf | empty_patch | [resolved](https://github.com/CY-999/PatchLedger/actions/runs/46818318809) | — | 2 |

已获官方逐题评分的候选补丁 9 份，其中 4 份通过。这批补丁来自 5 个不同实例，至少一份候选通过的实例有 2 个。原主动提交成绩保持单列。

## Paired Policy Comparisons

开发筛选使用预注册门槛。独立配对沿用同一尺度作描述性对照，逐题结果保留于上表。

| 批次 | 配对候选 | 策略 | 已配对 / 预注册 | 解决 | 触发 | 模型 | 工具 | 时段费用 ¥ | 筛选 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| discovery | decision-recovery | Full | 5/5 | 2 | 0 | 107 | 120 | 0.16267264 | lower_resolution |
| discovery | decision-recovery | decision-recovery | 5/5 | 1 | 3 | 127 | 151 | 0.24667512 | lower_resolution |
| discovery | execution-recovery | Full | 2/2 | 1 | 0 | 33 | 35 | 0.04540640 | qualified |
| discovery | execution-recovery | execution-recovery | 2/2 | 1 | 1 | 32 | 34 | 0.03800740 | qualified |
| validation | execution-recovery | Full | 5/6 | 2 | 0 | 91 | 117 | 0.26866668 | incomplete |
| validation | execution-recovery | execution-recovery | 5/6 | 2 | 1 | 70 | 86 | 0.18021400 | incomplete |

开发样本选出了执行恢复策略，独立验证中有实例缺少一臂的官方评分。

已结算 29/29 个已派发运行，已核实用量对应 ¥0.77244880。Runner 合计 106 分钟，按作业向上取整。

## Missing Independent Scores

| 批次 | 实例 | 策略 | 状态 |
| --- | --- | --- | --- |
| validation | sphinx-doc__sphinx-8713 | execution-recovery | dataset_native_abort_exit_134 |

## Comparison Using Identical Grading Inputs

Sphinx 原运行 46823398036 模型步骤 22 秒，提交了预测。首次评分步骤 25 秒，数据准备进程以 134 退出。该运行独立成绩为 unscored。另一臂运行 46823527341 的官方成绩为 resolved。两次原始预测 JSONL 的完整字节、任务、评测修订、镜像和环境参数一致，评分端实际应用补丁 SHA-256 为 1a5c89100b4f7b663190377793aa33afc2d3a4725e5b2aa015335c7008909f2c。下面按相同输入归并评分。效率统计覆盖 12 次独立推理的实际账本。

| 策略 | 配对数 | 解决 | 模型 | 工具 | 费用 ¥ | Runner 分钟 |
| --- | --- | --- | --- | --- | --- | --- |
| full | 6 | 3 | 98 | 124 | 0.28584580 | 23 |
| execution-recovery | 6 | 3 | 80 | 96 | 0.20192048 | 22 |

## Supplementary Grading Records

| 批次 | 实例 | 状态 |
| --- | --- | --- |
| validation-regrade | sphinx-doc__sphinx-8713 | not_dispatched |
