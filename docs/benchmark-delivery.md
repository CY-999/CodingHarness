# Budget-Aware Patch Delivery

正式比较用两次独立推理产生四个评分口径。A 使用冻结的上游循环，B 使用 Reliable Runtime 与 Full Context。C 与 B 共用一条轨迹和原始账本，A+ 对 A 采用同样的终态门槛。新增预测单独运行官方测试，每条轨迹最多新增一份预测。策略决定时只能看到推理侧的证据。[正式实验协议](../experiments/benchmark-protocol.md)

![终态候选的交付与官方验收](../figures/terminal-delivery.svg)

58 对已运行实例中，B 组新增送评 10 份终态候选，确认解决数由 28 增至 30；A 组采用相同规则新增送评 7 份，确认解决数由 30 增至 32。每组的两种交付口径使用同一条推理轨迹。[逐题交付记录](benchmark-cases.md)

## Delivery Rules

两臂沿用固定非思考模型配置，每题最多 50 次模型调用，单次最多输出 2,048 Token，上下文上限 131,072 Token，单条命令时限 45 秒、Agent 墙钟时限 480 秒。两臂按同一 ¥0.99 单题上限预留峰价费用，并预留至多 2,000,000 个累计 Token。这个累计上限是正式比较对 A 增加的公平性约束。A 按完整请求字节估算，B 可对已经结算且保持一致的请求前缀使用实测 Token。累计 Token 检查对两臂都采用已结算用量加下一次完整字节上界及输出预留。[预算估算](../harness/budget.py) · [传输与结算](../scripts/deepseek_model.py)

1. 收到 `Submitted` 时采用主动预测，空提交也记录其主动来源。适用兜底的退出状态固定为 `CallLimit`、`ContextLimit`、`TokenLimit`、`BudgetLimit`、`LimitsExceeded`、`TimeExceeded`。
2. 仅在缺少主动提交且实际请求均已结算时继续检查。逐项对照模型给出的动作序列、实际工具回执、执行次数和退出码。中断、输运异常及含义不确定的 124/137 均导致拒绝；B 还须具有已确认的 Docker 完成帧。
3. A 在循环结束后首次捕获终态；B 检查控制器封存的终态检查点，包括 run、实例、基线提交、容器 ID、工作树摘要和每个动作的完成记录。未完成动作和过时捕获均导致拒绝。
4. 控制器核实活容器只剩初始进程，使用可信 Git 采集器复读工作树，并再次核对进程状态。采集器在容器中以临时索引和冻结提交计算完整 diff。HEAD、索引摘要、补丁字节和 SHA-256 一致，非空且无模型凭证时才生成新增预测。采集和复核发生在模型循环结束后，耗时单列。

判定结果保存在 `inference-evidence/delivery.json`，含 `source`、终止与选择原因、主动与实际交付补丁的长度和摘要，以及适用的预算和工作树证据。`active`、`fallback`、`none` 分别表示主动提交、系统代交和无可用提交。加密预测归档中的 `prediction.jsonl` 始终保留主动口径；`fallback/prediction.jsonl` 仅存放实际新增的预测。交接方核对收据和字节，评分器在独立环境中读取对应文件。[实现](../harness/delivery.py) · [正式工作流](../.github/workflows/benchmark.yml)

## Validation and Reproduction

从仓库根目录运行 `python -m scripts.test`。交付测试使用临时 Git 仓库实际捕获修改，覆盖主动空补丁、陈旧检查点、未完成动作、预算未结算和后台进程等边界。另一项本地集成测试运行冻结的 `DefaultAgent` 与 `RuntimeAgent`：每臂经过一次固定模拟模型响应和两次模拟工具动作，在真实调用次数守卫处终止，经交付器导出相同候选。在冻结提交 `6401f94` 的 Windows 记录中，8 项交付测试有 7 项通过，Linux Docker 集成测试按条件跳过。[回归测试](../tests/test_delivery.py)

Linux 专属容器夹具从预拉取的正式镜像启动无网容器，在临时文件系统中建立独立的合成仓库，分别经过原始 Docker 执行和结构化 Docker 执行后核对交付字节与容器清理。入口为 `FORMAL_FIXTURE_IMAGE=<固定镜像及摘要> PYTHONPATH=tests python -m unittest -v test_delivery.TerminalDelivery.test_offline_docker_terminal_capture`。该测试只在 Linux 且已设置 `FORMAL_FIXTURE_IMAGE` 时运行，Windows 自动跳过。首对正式作业在 Ubuntu 上用冻结镜像执行了该测试。

持有原始开发归档时，运行 `python -m scripts.replay_delivery` 重读历史推理证据和主动预测，核验归档 SHA-256。30 份历史轨迹中，15 份主动交付非空、5 份退出状态不符合规则、2 份终态为空；其余 8 份的动作、终态字节及预算记录可以核对。旧容器已销毁，无法补做空闲进程和第二次活工作树验证，回放报告为“终态字节已核验，活工作树状态未知”。这些计数只反映规则覆盖范围。已有 10 份异常候选的官方补充评分见开发实验记录。[回放入口](../scripts/replay_delivery.py) · [历史候选评分](decision-results.md)

托管 Ubuntu 作业在已注册实例、时间和预算检查通过后，以 `python scripts/infer.py <实例 ID> --formal-arm A --budget 0.99` 或 `--formal-arm B` 启动推理。两臂复用同一镜像摘要、模型和指标口径。逐题分数和未判记录见[正式结果](benchmark-cases.md)。
