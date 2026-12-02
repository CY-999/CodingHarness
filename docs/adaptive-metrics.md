# Adaptive Context Policies by Instance

开发集的 Full 与 Mask 对照来自已冻结的轨迹，独立验证集的三种策略分别推理。下表另列消融、就绪提示及复验结果。费用按缓存命中输入、未命中输入和输出的实际用量及请求时段核算。时间单位为秒。低收益操作的代理指标统计命令和可见反馈均相同、期间未识别出写入的重复动作。改变命令、读取范围或输出时间戳都会影响计数，原样重测也可能提供有效的验证证据。

## Development Cohort

| 实例 | 策略 | 官方结果 | 终止 | 请求 | 工具 | 低收益代理 | 输入 / 输出 | 未命中输入 | 峰值输入 | 时段费用 ¥ | 统一低峰 ¥ | 端到端秒 | 相对规范视图首次改变工具观测的请求 | 空提交保全字节 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| django__django-11283 | full | [unresolved](https://github.com/CY-999/PatchLedger/actions/runs/46646918371) | Submitted | 16 | 20 | 0 | 117827 / 4942 | 6851 | 11969 | 0.02884 | 0.02884 | 271 | — | — |
| django__django-11283 | mask | [unresolved](https://github.com/CY-999/PatchLedger/actions/runs/46646043715) | Submitted | 15 | 17 | 1 | 92284 / 4244 | 28924 | 8759 | 0.04717 | 0.04717 | 277 | 12 | — |
| django__django-11283 | verified-evidence | [unresolved](https://github.com/CY-999/PatchLedger/actions/runs/46673805309) | Submitted | 20 | 21 | 1 | 166903 / 4515 | 8439 | 13625 | 0.02967 | 0.02967 | 266 | 3 | — |
| mwaskom__seaborn-2848 | full | [resolved](https://github.com/CY-999/PatchLedger/actions/runs/46643860706) | Submitted | 30 | 30 | 0 | 308850 / 5350 | 14066 | 16921 | 0.04136 | 0.04136 | 403 | — | — |
| mwaskom__seaborn-2848 | mask | [resolved](https://github.com/CY-999/PatchLedger/actions/runs/46645086416) | Submitted | 27 | 33 | 0 | 255439 / 4564 | 145999 | 14450 | 0.16644 | 0.16644 | 307 | 12 | — |
| mwaskom__seaborn-2848 | verified-evidence | [empty_patch](https://github.com/CY-999/PatchLedger/actions/runs/46672588787) | ToolTimeout | 27 | 27 | 0 | 242862 / 4779 | 11822 | 16095 | 0.03556 | 0.03556 | 311 | 4 | 2150 |
| pallets__flask-5063 | full | [unresolved](https://github.com/CY-999/PatchLedger/actions/runs/46639829766) | Submitted | 48 | 54 | 0 | 776600 / 12274 | 19864 | 27300 | 0.08409 | 0.08409 | 372 | — | — |
| pallets__flask-5063 | mask | [unresolved](https://github.com/CY-999/PatchLedger/actions/runs/46640887398) | Submitted | 13 | 17 | 0 | 73254 / 2037 | 16550 | 7574 | 0.02583 | 0.02583 | 280 | 12 | — |
| pallets__flask-5063 | verified-evidence | [empty_patch](https://github.com/CY-999/PatchLedger/actions/runs/46672608188) | LimitsExceeded | 50 | 54 | 0 | 796073 / 16651 | 16681 | 30178 | 0.09887 | 0.09887 | 396 | 38 | 2163 |
| pytest-dev__pytest-8906 | full | [unresolved](https://github.com/CY-999/PatchLedger/actions/runs/46650522289) | Submitted | 18 | 22 | 0 | 159787 / 2942 | 10027 | 13492 | 0.02479 | 0.02479 | 285 | — | — |
| pytest-dev__pytest-8906 | mask | [resolved](https://github.com/CY-999/PatchLedger/actions/runs/46649690704) | Submitted | 19 | 23 | 0 | 121555 / 2614 | 40147 | 8844 | 0.05223 | 0.05223 | 263 | 12 | — |
| pytest-dev__pytest-8906 | verified-evidence | [unresolved](https://github.com/CY-999/PatchLedger/actions/runs/46674041511) | Submitted | 17 | 22 | 0 | 115854 / 2791 | 7054 | 10726 | 0.02039 | 0.02039 | 300 | 3 | — |
| sphinx-doc__sphinx-8273 | full | [unresolved](https://github.com/CY-999/PatchLedger/actions/runs/46638919961) | Submitted | 15 | 15 | 0 | 83447 / 2253 | 5751 | 8949 | 0.01632 | 0.01632 | 298 | — | — |
| sphinx-doc__sphinx-8273 | mask | [unresolved](https://github.com/CY-999/PatchLedger/actions/runs/46638148735) | Submitted | 18 | 18 | 0 | 94609 / 2322 | 34065 | 7028 | 0.04456 | 0.04456 | 260 | 12 | — |
| sphinx-doc__sphinx-8273 | verified-evidence | [unresolved](https://github.com/CY-999/PatchLedger/actions/runs/46672574064) | Submitted | 10 | 10 | 0 | 39340 / 1188 | 3884 | 5723 | 0.00935 | 0.00935 | 282 | 2 | — |
| sympy__sympy-13146 | full | [empty_patch](https://github.com/CY-999/PatchLedger/actions/runs/46642799862) | LimitsExceeded | 50 | 50 | 0 | 628250 / 8755 | 16027 | 22369 | 0.06329 | 0.06329 | 369 | — | 619 |
| sympy__sympy-13146 | mask | [empty_patch](https://github.com/CY-999/PatchLedger/actions/runs/46641712786) | LimitsExceeded | 50 | 50 | 0 | 495177 / 13815 | 242761 | 17455 | 0.30307 | 0.30307 | 370 | 12 | 537 |
| sympy__sympy-13146 | verified-evidence | [empty_patch](https://github.com/CY-999/PatchLedger/actions/runs/46673601905) | LimitsExceeded | 50 | 49 | 0 | 656697 / 12623 | 19514 | 26797 | 0.08275 | 0.08275 | 352 | 6 | 836 |

## Mechanism Ablation

| 实例 | 策略 | 官方结果 | 终止 | 请求 | 工具 | 低收益代理 | 输入 / 输出 | 未命中输入 | 峰值输入 | 时段费用 ¥ | 统一低峰 ¥ | 端到端秒 | 相对规范视图首次改变工具观测的请求 | 空提交保全字节 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| sphinx-doc__sphinx-8273 | stable-evidence | [unresolved](https://github.com/CY-999/PatchLedger/actions/runs/46675333148) | Submitted | 13 | 13 | 0 | 57266 / 1647 | 4402 | 6801 | 0.01205 | 0.01205 | 248 | 2 | — |
| sympy__sympy-13146 | stable-evidence | [empty_patch](https://github.com/CY-999/PatchLedger/actions/runs/46675354476) | LimitsExceeded | 50 | 50 | 0 | 750140 / 14829 | 16317 | 27560 | 0.09031 | 0.09031 | 352 | 6 | 675 |

## Readiness Signals

| 实例 | 策略 | 官方结果 | 终止 | 请求 | 工具 | 低收益代理 | 输入 / 输出 | 未命中输入 | 峰值输入 | 时段费用 ¥ | 统一低峰 ¥ | 端到端秒 | 相对规范视图首次改变工具观测的请求 | 空提交保全字节 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| sphinx-doc__sphinx-8273 | readiness-evidence | [unresolved](https://github.com/CY-999/PatchLedger/actions/runs/46678199756) | Submitted | 18 | 18 | 0 | 108431 / 2660 | 6799 | 10391 | 0.01947 | 0.01947 | 241 | 2 | — |
| sympy__sympy-13146 | readiness-evidence | [empty_patch](https://github.com/CY-999/PatchLedger/actions/runs/46678215585) | LimitsExceeded | 50 | 50 | 0 | 539756 / 9254 | 14701 | 20585 | 0.06222 | 0.06222 | 344 | 10 | 467 |

## Replication

| 实例 | 策略 | 官方结果 | 终止 | 请求 | 工具 | 低收益代理 | 输入 / 输出 | 未命中输入 | 峰值输入 | 时段费用 ¥ | 统一低峰 ¥ | 端到端秒 | 相对规范视图首次改变工具观测的请求 | 空提交保全字节 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| mwaskom__seaborn-2848 | full | [resolved](https://github.com/CY-999/PatchLedger/actions/runs/46676717299) | Submitted | 30 | 30 | 0 | 306366 / 5527 | 11966 | 16863 | 0.03996 | 0.03996 | 367 | — | — |
| mwaskom__seaborn-2848 | verified-evidence | [empty_patch](https://github.com/CY-999/PatchLedger/actions/runs/46676733582) | ToolTimeout | 25 | 25 | 0 | 217723 / 3684 | 10747 | 15405 | 0.02962 | 0.02962 | 362 | 4 | 867 |

## Independent Validation

| 实例 | 策略 | 官方结果 | 终止 | 请求 | 工具 | 低收益代理 | 输入 / 输出 | 未命中输入 | 峰值输入 | 时段费用 ¥ | 统一低峰 ¥ | 端到端秒 | 相对规范视图首次改变工具观测的请求 | 空提交保全字节 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| astropy__astropy-6938 | full | [resolved](https://github.com/CY-999/PatchLedger/actions/runs/46679820724) | Submitted | 17 | 19 | 0 | 86172 / 2122 | 6940 | 7824 | 0.01701 | 0.01701 | 288 | — | — |
| astropy__astropy-6938 | mask | [resolved](https://github.com/CY-999/PatchLedger/actions/runs/46679838842) | Submitted | 13 | 16 | 0 | 58096 / 1696 | 12016 | 6421 | 0.01972 | 0.01972 | 296 | 12 | — |
| astropy__astropy-6938 | verified-evidence | [resolved](https://github.com/CY-999/PatchLedger/actions/runs/46679858191) | Submitted | 18 | 21 | 0 | 109841 / 2132 | 6929 | 9334 | 0.01752 | 0.01752 | 290 | 3 | — |
| django__django-16379 | full | [resolved](https://github.com/CY-999/PatchLedger/actions/runs/46683589856) | Submitted | 6 | 7 | 0 | 20073 / 687 | 3945 | 4195 | 0.00702 | 0.00702 | 514 | — | — |
| django__django-16379 | mask | [resolved](https://github.com/CY-999/PatchLedger/actions/runs/46683829175) | Submitted | 7 | 8 | 0 | 24468 / 902 | 1428 | 4457 | 0.0055 | 0.0055 | 348 | — | — |
| django__django-16379 | verified-evidence | [resolved](https://github.com/CY-999/PatchLedger/actions/runs/46684092795) | Submitted | 10 | 12 | 0 | 41269 / 1187 | 4149 | 5779 | 0.00964 | 0.00964 | 368 | 2 | — |
| pylint-dev__pylint-7080 | full | [resolved](https://github.com/CY-999/PatchLedger/actions/runs/46682463389) | Submitted | 36 | 49 | 0 | 721987 / 6974 | 15811 | 28205 | 0.05783 | 0.05783 | 363 | — | — |
| pylint-dev__pylint-7080 | mask | [empty_patch](https://github.com/CY-999/PatchLedger/actions/runs/46682476519) | LimitsExceeded | 50 | 57 | 0 | 835069 / 9533 | 205821 | 20655 | 0.25654 | 0.25654 | 340 | 12 | 0 |
| pylint-dev__pylint-7080 | verified-evidence | [empty_patch](https://github.com/CY-999/PatchLedger/actions/runs/46682252069) | LimitsExceeded | 50 | 56 | 0 | 1052792 / 10881 | 26232 | 32607 | 0.09029 | 0.09029 | 341 | 3 | 0 |
| scikit-learn__scikit-learn-14087 | full | [empty_patch](https://github.com/CY-999/PatchLedger/actions/runs/46681090561) | ToolTimeout | 3 | 5 | 0 | 11786 / 453 | 3466 | 5693 | 0.00544 | 0.00544 | 338 | — | 0 |
| scikit-learn__scikit-learn-14087 | mask | [empty_patch](https://github.com/CY-999/PatchLedger/actions/runs/46681053070) | ToolTimeout | 4 | 4 | 0 | 12670 / 415 | 3966 | 4387 | 0.0058 | 0.0058 | 311 | — | 0 |
| scikit-learn__scikit-learn-14087 | verified-evidence | [empty_patch](https://github.com/CY-999/PatchLedger/actions/runs/46681074375) | ToolTimeout | 6 | 7 | 0 | 25439 / 815 | 3679 | 6126 | 0.00737 | 0.00737 | 357 | 2 | 0 |
| sphinx-doc__sphinx-10325 | full | [resolved](https://github.com/CY-999/PatchLedger/actions/runs/46686801194) | Submitted | 31 | 34 | 0 | 339049 / 4820 | 13673 | 17622 | 0.03946 | 0.03946 | 332 | — | — |
| sphinx-doc__sphinx-10325 | mask | [empty_patch](https://github.com/CY-999/PatchLedger/actions/runs/46687309773) | LimitsExceeded | 50 | 54 | 0 | 510457 / 14745 | 210425 | 18053 | 0.27541 | 0.27541 | 352 | 12 | 3247 |
| sphinx-doc__sphinx-10325 | verified-evidence | [empty_patch](https://github.com/CY-999/PatchLedger/actions/runs/46686376255) | LimitsExceeded | 50 | 55 | 0 | 940947 / 19075 | 18835 | 33258 | 0.11358 | 0.11358 | 383 | 3 | 2945 |
| sympy__sympy-19254 | full | [unresolved](https://github.com/CY-999/PatchLedger/actions/runs/46685585874) | Submitted | 20 | 24 | 0 | 162399 / 3289 | 9951 | 12639 | 0.02616 | 0.02616 | 307 | — | — |
| sympy__sympy-19254 | mask | [empty_patch](https://github.com/CY-999/PatchLedger/actions/runs/46685095743) | LimitsExceeded | 50 | 53 | 1 | 630498 / 17923 | 206306 | 19126 | 0.28648 | 0.28648 | 338 | 13 | 676 |
| sympy__sympy-19254 | verified-evidence | [empty_patch](https://github.com/CY-999/PatchLedger/actions/runs/46685568498) | LimitsExceeded | 50 | 54 | 0 | 1016958 / 30997 | 16766 | 40896 | 0.16076 | 0.16076 | 462 | 3 | 4676 |

## Usage and Outcomes by Cohort

| 批次 | 策略 | 完成 | 解决 | 可判 | 空提交 | 请求 | 工具 | 低收益代理 | 输入 | 输出 | 未命中 | 命中率 | 时段费用 ¥ | 统一低峰 ¥ | Runner 进位分 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| ablation | stable-evidence | 2 | 0 | 2 | 1 | 63 | 63 | 0 | 807406 | 16476 | 20719 | 97.4% | 0.10236 | 0.10236 | 11 |
| confirm | full | 1 | 1 | 1 | 0 | 30 | 30 | 0 | 306366 | 5527 | 11966 | 96.1% | 0.03996 | 0.03996 | 7 |
| confirm | verified-evidence | 1 | 0 | 1 | 1 | 25 | 25 | 0 | 217723 | 3684 | 10747 | 95.1% | 0.02962 | 0.02962 | 7 |
| iteration | readiness-evidence | 2 | 0 | 2 | 1 | 68 | 68 | 0 | 648187 | 11914 | 21500 | 96.7% | 0.08169 | 0.08169 | 10 |
| train | full | 6 | 1 | 6 | 1 | 177 | 191 | 0 | 2074761 | 36516 | 72586 | 96.5% | 0.25869 | 0.25869 | 39 |
| train | mask | 6 | 2 | 6 | 1 | 142 | 158 | 1 | 1132318 | 29596 | 508446 | 55.1% | 0.63931 | 0.63931 | 36 |
| train | verified-evidence | 6 | 0 | 6 | 3 | 174 | 183 | 1 | 2017729 | 42547 | 67394 | 96.7% | 0.27659 | 0.27659 | 38 |
| validation | full | 6 | 4 | 6 | 1 | 113 | 138 | 0 | 1341466 | 18345 | 53786 | 96.0% | 0.15292 | 0.15292 | 42 |
| validation | mask | 6 | 2 | 6 | 4 | 174 | 192 | 1 | 2071258 | 45214 | 639962 | 69.1% | 0.84944 | 0.84944 | 37 |
| validation | verified-evidence | 6 | 2 | 6 | 4 | 184 | 205 | 0 | 3187246 | 65087 | 76590 | 97.6% | 0.39915 | 0.39915 | 42 |

统一低峰按每百万缓存命中输入 ¥0.02、未命中输入 ¥1、输出 ¥4 重算。共 42/42 次运行同时具备完整用量与已核定费率，其中 0 次的时段费用与统一低峰结果不同。配对表分别列出 cny 与 fixed_offpeak_cny。按同一价格重算仍保留各次运行实测的缓存命中差异。

## Request Prefixes and Subsequent Test Evidence

| 批次 | 实例 | 策略 | 改写请求/全部 | 规范前缀保持/相邻 | 选后前缀保持/相邻 | 受影响前缀保持/受影响相邻 | 校验提示/可见工具反馈 | 后续有测试/提示 | 同范围后续测试/范围已知提示 | 正文曾变/可见失败反馈 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| train | sphinx-doc__sphinx-8273 | mask | 7/18 | 17/17 | 10/17 | 0/7 | 0/17 | — | — | 0/1 |
| train | sphinx-doc__sphinx-8273 | full | 0/15 | 14/14 | 14/14 | — | 0/14 | — | — | 0/1 |
| train | pallets__flask-5063 | full | 0/48 | 47/47 | 47/47 | — | 0/53 | — | — | 0/2 |
| train | pallets__flask-5063 | mask | 2/13 | 12/12 | 10/12 | 0/2 | 0/16 | — | — | — |
| train | sympy__sympy-13146 | mask | 39/50 | 49/49 | 10/49 | 0/39 | 0/49 | — | — | 0/2 |
| train | sympy__sympy-13146 | full | 0/50 | 49/49 | 49/49 | — | 0/49 | — | — | 0/2 |
| train | mwaskom__seaborn-2848 | full | 0/30 | 29/29 | 29/29 | — | 0/29 | — | — | — |
| train | mwaskom__seaborn-2848 | mask | 16/27 | 26/26 | 10/26 | 0/16 | 0/32 | — | — | 1/1 |
| train | django__django-11283 | mask | 4/15 | 14/14 | 10/14 | 0/4 | 0/16 | — | — | 0/1 |
| train | django__django-11283 | full | 0/16 | 15/15 | 15/15 | — | 0/19 | — | — | 0/1 |
| train | pytest-dev__pytest-8906 | mask | 8/19 | 18/18 | 10/18 | 0/8 | 0/22 | — | — | 2/3 |
| train | pytest-dev__pytest-8906 | full | 0/18 | 17/17 | 17/17 | — | 0/21 | — | — | 0/1 |
| train | sphinx-doc__sphinx-8273 | verified-evidence | 9/10 | 9/9 | 9/9 | 9/9 | 0/9 | — | — | — |
| train | mwaskom__seaborn-2848 | verified-evidence | 24/27 | 26/26 | 26/26 | 24/24 | 0/26 | — | — | — |
| train | pallets__flask-5063 | verified-evidence | 13/50 | 49/49 | 49/49 | 13/13 | 8/53 | 5/8 | 0/1 | 0/1 |
| train | sympy__sympy-13146 | verified-evidence | 45/50 | 49/49 | 49/49 | 45/45 | 2/48 | 0/2 | 0/1 | 0/2 |
| train | django__django-11283 | verified-evidence | 18/20 | 19/19 | 19/19 | 18/18 | 8/20 | 0/8 | — | 0/2 |
| train | pytest-dev__pytest-8906 | verified-evidence | 15/17 | 16/16 | 16/16 | 15/15 | 12/21 | 4/12 | 0/1 | 0/1 |
| ablation | sphinx-doc__sphinx-8273 | stable-evidence | 12/13 | 12/12 | 12/12 | 12/12 | 0/12 | — | — | — |
| ablation | sympy__sympy-13146 | stable-evidence | 45/50 | 49/49 | 49/49 | 45/45 | 0/49 | — | — | 0/4 |
| confirm | mwaskom__seaborn-2848 | full | 0/30 | 29/29 | 29/29 | — | 0/29 | — | — | 0/1 |
| confirm | mwaskom__seaborn-2848 | verified-evidence | 22/25 | 24/24 | 24/24 | 22/22 | 5/24 | 3/5 | 0/1 | 0/3 |
| iteration | sphinx-doc__sphinx-8273 | readiness-evidence | 17/18 | 17/17 | 17/17 | 17/17 | 3/17 | 0/3 | 0/1 | 0/1 |
| iteration | sympy__sympy-13146 | readiness-evidence | 41/50 | 49/49 | 49/49 | 41/41 | 1/49 | 0/1 | 0/1 | 0/4 |
| validation | astropy__astropy-6938 | full | 0/17 | 16/16 | 16/16 | — | 0/18 | — | — | 0/3 |
| validation | astropy__astropy-6938 | mask | 2/13 | 12/12 | 10/12 | 0/2 | 0/15 | — | — | 0/2 |
| validation | astropy__astropy-6938 | verified-evidence | 16/18 | 17/17 | 17/17 | 16/16 | 2/20 | 0/2 | — | 0/1 |
| validation | scikit-learn__scikit-learn-14087 | mask | 0/4 | 3/3 | 3/3 | — | 0/3 | — | — | 0/1 |
| validation | scikit-learn__scikit-learn-14087 | verified-evidence | 5/6 | 5/5 | 5/5 | 5/5 | 1/6 | 0/1 | — | 0/1 |
| validation | scikit-learn__scikit-learn-14087 | full | 0/3 | 2/2 | 2/2 | — | 0/4 | — | — | 0/1 |
| validation | pylint-dev__pylint-7080 | verified-evidence | 48/50 | 49/49 | 49/49 | 48/48 | 0/55 | — | — | — |
| validation | pylint-dev__pylint-7080 | full | 0/36 | 35/35 | 35/35 | — | 0/48 | — | — | 0/1 |
| validation | pylint-dev__pylint-7080 | mask | 39/50 | 49/49 | 10/49 | 0/39 | 0/56 | — | — | 1/3 |
| validation | django__django-16379 | full | 0/6 | 5/5 | 5/5 | — | 0/6 | — | — | — |
| validation | django__django-16379 | mask | 0/7 | 6/6 | 6/6 | — | 0/7 | — | — | — |
| validation | django__django-16379 | verified-evidence | 9/10 | 9/9 | 9/9 | 9/9 | 3/11 | 0/3 | — | — |
| validation | sympy__sympy-19254 | mask | 38/50 | 49/49 | 11/49 | 0/38 | 0/52 | — | — | 4/6 |
| validation | sympy__sympy-19254 | verified-evidence | 48/50 | 49/49 | 49/49 | 48/48 | 3/53 | 0/3 | — | 0/7 |
| validation | sympy__sympy-19254 | full | 0/20 | 19/19 | 19/19 | — | 0/23 | — | — | 0/2 |
| validation | sphinx-doc__sphinx-10325 | verified-evidence | 48/50 | 49/49 | 49/49 | 48/48 | 12/54 | 9/12 | 1/2 | 0/2 |
| validation | sphinx-doc__sphinx-10325 | full | 0/31 | 30/30 | 30/30 | — | 0/33 | — | — | 0/4 |
| validation | sphinx-doc__sphinx-10325 | mask | 39/50 | 49/49 | 10/49 | 0/39 | 0/53 | — | — | — |

前缀逐消息按实际请求序列化字节核验；受影响相邻指前后至少一个请求改写过工具反馈。每条工具反馈首次进入请求时计一次提示。后续测试须有本地 pytest 结果回执，包含模型看到提示后当轮发出的命令；多条提示可能对应同一次后续测试。该指标衡量提示与测试的时间顺序。失败反馈含非零退出、失败测试或管道内失败，单纯追加校验提示仍计原反馈正文完整保留。原始工具流及模型可见正文分别保留于私有运行的 tools.jsonl 和 trajectory.json 中。

## Patch Readiness Signals

| 批次 | 实例 | 已发送提示数 | 首见请求 | 后续 Runtime 回执 | pytest 启动失败轮次 | 有 pytest 用例结果轮次 | 同一补丁的仓库范围测试轮次 | 官方结果 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| iteration | sphinx-doc__sphinx-8273 | 1 | 7 | 13 | — | 13 | — | unresolved |
| iteration | sympy__sympy-13146 | 1 | 18 | 19 | 19 | — | — | empty_patch |

以首次含提示的实际请求为起点。严格计数要求明确仓库相对目标或 /testbed 内的目标、单动作及相邻批末相同的补丁 SHA。用例执行须在工具原始输出中有具体 pytest 节点结果或至少一次执行的会话统计。pytest 首阶段非零且输出仅为模块或命令不存在时单列启动失败。只有退出码或收集信息时执行状态未确认。原 Runtime 回执及其判定状态保留于 results.json。提示后的测试记录用于核对动作时序。

## Unresolved Instances and Abnormal Terminations

| 批次 | 实例 | 运行 | 官方结果 | 轨迹核验 | 私有归档 |
| --- | --- | --- | --- | --- | --- |
| train | sphinx-doc__sphinx-8273 | 46638148735 | unresolved | verified | inference-evidence.zip, evaluation.zip, job-logs.zip |
| train | sphinx-doc__sphinx-8273 | 46638919961 | unresolved | verified | inference-evidence.zip, evaluation.zip, job-logs.zip |
| train | pallets__flask-5063 | 46639829766 | unresolved | verified | inference-evidence.zip, evaluation.zip, job-logs.zip |
| train | pallets__flask-5063 | 46640887398 | unresolved | verified | inference-evidence.zip, evaluation.zip, job-logs.zip |
| train | sympy__sympy-13146 | 46641712786 | empty_patch | verified | inference-evidence.zip, evaluation.zip, job-logs.zip |
| train | sympy__sympy-13146 | 46642799862 | empty_patch | verified | inference-evidence.zip, evaluation.zip, job-logs.zip |
| train | django__django-11283 | 46646043715 | unresolved | verified | inference-evidence.zip, evaluation.zip, job-logs.zip |
| train | django__django-11283 | 46646918371 | unresolved | verified | inference-evidence.zip, evaluation.zip, job-logs.zip |
| train | pytest-dev__pytest-8906 | 46650522289 | unresolved | verified | inference-evidence.zip, evaluation.zip, job-logs.zip |
| train | sphinx-doc__sphinx-8273 | 46672574064 | unresolved | verified | inference-evidence.zip, evaluation.zip, job-logs.zip |
| train | mwaskom__seaborn-2848 | 46672588787 | empty_patch | verified | inference-evidence.zip, evaluation.zip, job-logs.zip |
| train | pallets__flask-5063 | 46672608188 | empty_patch | verified | inference-evidence.zip, evaluation.zip, job-logs.zip |
| train | sympy__sympy-13146 | 46673601905 | empty_patch | verified | inference-evidence.zip, evaluation.zip, job-logs.zip |
| train | django__django-11283 | 46673805309 | unresolved | verified | inference-evidence.zip, evaluation.zip, job-logs.zip |
| train | pytest-dev__pytest-8906 | 46674041511 | unresolved | verified | inference-evidence.zip, evaluation.zip, job-logs.zip |
| ablation | sphinx-doc__sphinx-8273 | 46675333148 | unresolved | verified | inference-evidence.zip, evaluation.zip, job-logs.zip |
| ablation | sympy__sympy-13146 | 46675354476 | empty_patch | verified | inference-evidence.zip, evaluation.zip, job-logs.zip |
| confirm | mwaskom__seaborn-2848 | 46676733582 | empty_patch | verified | inference-evidence.zip, evaluation.zip, job-logs.zip |
| iteration | sphinx-doc__sphinx-8273 | 46678199756 | unresolved | verified | inference-evidence.zip, evaluation.zip, job-logs.zip |
| iteration | sympy__sympy-13146 | 46678215585 | empty_patch | verified | inference-evidence.zip, evaluation.zip, job-logs.zip |
| validation | scikit-learn__scikit-learn-14087 | 46681053070 | empty_patch | verified | inference-evidence.zip, evaluation.zip, job-logs.zip |
| validation | scikit-learn__scikit-learn-14087 | 46681074375 | empty_patch | verified | inference-evidence.zip, evaluation.zip, job-logs.zip |
| validation | scikit-learn__scikit-learn-14087 | 46681090561 | empty_patch | verified | inference-evidence.zip, evaluation.zip, job-logs.zip |
| validation | pylint-dev__pylint-7080 | 46682252069 | empty_patch | verified | inference-evidence.zip, evaluation.zip, job-logs.zip |
| validation | pylint-dev__pylint-7080 | 46682476519 | empty_patch | verified | inference-evidence.zip, evaluation.zip, job-logs.zip |
| validation | sympy__sympy-19254 | 46685095743 | empty_patch | verified | inference-evidence.zip, evaluation.zip, job-logs.zip |
| validation | sympy__sympy-19254 | 46685568498 | empty_patch | verified | inference-evidence.zip, evaluation.zip, job-logs.zip |
| validation | sympy__sympy-19254 | 46685585874 | unresolved | verified | inference-evidence.zip, evaluation.zip, job-logs.zip |
| validation | sphinx-doc__sphinx-10325 | 46686376255 | empty_patch | verified | inference-evidence.zip, evaluation.zip, job-logs.zip |
| validation | sphinx-doc__sphinx-10325 | 46687309773 | empty_patch | verified | inference-evidence.zip, evaluation.zip, job-logs.zip |

逐步失败输出保留在对应运行的原始归档中。用量证据不足显示为 —，已知部分结算量保存在 results.json 的 settled_usage。

## Development Cohort (verified-evidence vs. full)

| 指标 | 完整配对数 | 配对差总和 | 逐题差中位数 | 任意剔除一题后的总差范围 |
| --- | --- | --- | --- | --- |
| solved | 6 | -1 | 0 | -1 至 0 |
| model_calls | 6 | -3 | -0.5 | -7 至 2 |
| tool_calls | 6 | -8 | -0.5 | -9 至 -3 |
| low_yield | 6 | 1 | 0 | 0 至 1 |
| input | 6 | -57032 | -12230 | -106108 至 8956 |
| output | 6 | 6031 | -289 | 1654 至 7096 |
| miss | 6 | -5192 | -2055.5 | -8679 至 -2009 |
| peak_prompt | 6 | 2144 | 415 | -2284 至 5370 |
| cny | 6 | 0.0179 | -0.00178 | -0.00156 至 0.02487 |
| fixed_offpeak_cny | 6 | 0.0179 | -0.00178 | -0.00156 至 0.02487 |
| workflow_seconds | 6 | -91 | -10.5 | -115 至 1 |

## Development Cohort (verified-evidence vs. mask)

| 指标 | 完整配对数 | 配对差总和 | 逐题差中位数 | 任意剔除一题后的总差范围 |
| --- | --- | --- | --- | --- |
| solved | 6 | -2 | 0 | -2 至 -1 |
| model_calls | 6 | 32 | 0 | -5 至 40 |
| tool_calls | 6 | 25 | -1 | -12 至 33 |
| low_yield | 6 | 0 | 0 | 0 至 0 |
| input | 6 | 885411 | 34459 | 162592 至 940680 |
| output | 6 | 12951 | 196 | -1663 至 14143 |
| miss | 6 | -441052 | -31637 | -441183 至 -217805 |
| peak_prompt | 6 | 39034 | 3374 | 16430 至 40339 |
| cny | 6 | -0.36272 | -0.03353 | -0.43576 至 -0.1424 |
| fixed_offpeak_cny | 6 | -0.36272 | -0.03353 | -0.43576 至 -0.1424 |
| workflow_seconds | 6 | 150 | 13 | 34 至 168 |

## Independent Validation (verified-evidence vs. full)

| 指标 | 完整配对数 | 配对差总和 | 逐题差中位数 | 任意剔除一题后的总差范围 |
| --- | --- | --- | --- | --- |
| solved | 6 | -2 | 0 | -2 至 -1 |
| model_calls | 6 | 71 | 9 | 41 至 70 |
| tool_calls | 6 | 67 | 6 | 37 至 65 |
| low_yield | 6 | 0 | 0 | 0 至 0 |
| input | 6 | 1845780 | 177237 | 991221 至 1832127 |
| output | 6 | 46742 | 2203.5 | 19034 至 46732 |
| miss | 6 | 22804 | 2687.5 | 12383 至 22815 |
| peak_prompt | 6 | 51822 | 2993 | 23565 至 51389 |
| cny | 6 | 0.24623 | 0.01754 | 0.11163 至 0.24573 |
| fixed_offpeak_cny | 6 | 0.24623 | 0.01754 | 0.11163 至 0.24573 |
| workflow_seconds | 6 | 59 | 10.5 | -96 至 205 |

## Independent Validation (verified-evidence vs. mask)

| 指标 | 完整配对数 | 配对差总和 | 逐题差中位数 | 任意剔除一题后的总差范围 |
| --- | --- | --- | --- | --- |
| solved | 6 | 0 | 0 | 0 至 0 |
| model_calls | 6 | 10 | 1 | 5 至 10 |
| tool_calls | 6 | 13 | 2 | 8 至 14 |
| low_yield | 6 | -1 | 0 | -1 至 0 |
| input | 6 | 1115988 | 134734 | 685498 至 1103219 |
| output | 6 | 19873 | 892 | 6799 至 19588 |
| miss | 6 | -563372 | -92338 | -566093 至 -371782 |
| peak_prompt | 6 | 54901 | 7432.5 | 33131 至 53579 |
| cny | 6 | -0.45029 | -0.06397 | -0.45444 至 -0.28404 |
| fixed_offpeak_cny | 6 | -0.45029 | -0.06397 | -0.45444 至 -0.28404 |
| workflow_seconds | 6 | 216 | 25.5 | 92 至 222 |

## Readiness Signals (readiness-evidence vs. verified-evidence)

| 指标 | 完整配对数 | 配对差总和 | 逐题差中位数 | 任意剔除一题后的总差范围 |
| --- | --- | --- | --- | --- |
| solved | 2 | 0 | 0 | 0 至 0 |
| model_calls | 2 | 8 | 4 | 0 至 8 |
| tool_calls | 2 | 9 | 4.5 | 1 至 8 |
| low_yield | 2 | 0 | 0 | 0 至 0 |
| input | 2 | -47850 | -23925 | -116941 至 69091 |
| output | 2 | -1897 | -948.5 | -3369 至 1472 |
| miss | 2 | -1898 | -949 | -4813 至 2915 |
| peak_prompt | 2 | -1544 | -772 | -6212 至 4668 |
| cny | 2 | -0.01041 | -0.0052 | -0.02053 至 0.01013 |
| fixed_offpeak_cny | 2 | -0.01041 | -0.0052 | -0.02053 至 0.01013 |
| workflow_seconds | 2 | -49 | -24.5 | -41 至 -8 |

每个配对在 results.json 中保存基线提交、镜像、Runtime 选项、模型及任务限制的差异，首请求一致性、模型版本与服务端指纹一致性，以及首次不同的命令批和首次改变规范工具观测的请求。前缀保持另按相邻请求核对。历史对照来自不同时间的独立采样，完全相同的初始请求仍可能得到不同决策。
