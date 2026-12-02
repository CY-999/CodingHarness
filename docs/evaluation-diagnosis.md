# Scoring Environment Diagnostics

## Regrading Identical Predictions

正式评测为两道题登记了对称复核。每次复核都使用已经归档的原预测，核对 SHA-256 后交给官方评分器。每个原判、环境探针及复验的逐题计数可在正式报告中交叉核对。[复验注册](../experiments/benchmark-rescores.json) · [正式报告的环境复验](benchmark-results.md)

- **Requests 2317。** 初评的隔离服务只监听 HTTP，官方测试还使用 HTTPS、跨主机重定向与 TCP 超时。第一次复验补齐了这些依赖。两臂的 8 项目标测试全部通过，但直接发送预构造请求的旧客户端没有采用环境变量中的 CA，仍有一项注册回归失败。第二次复验在一次性评分容器中保留原证书束并加入本次夹具的根证书。冻结的公开客户端通过普通请求、预构造请求及错误 CA、主机名的反向校验。两臂均通过 8/8 项目标和 133/133 项回归，官方均为 resolved；外层 pytest 仍有一项未纳入官方集合的历史兼容性失败。[隔离评分服务](../scripts/score_requests_environment.py) · [客户端信任校验](../scripts/requests_session_ca.py)
- **Astropy 14182。** 初评执行了目标测试，但离线可编辑安装缺少固定版本的 setuptools。补齐构建依赖后，两份原预测均成功安装，目标仍为 0/1、回归仍为 9/9，官方均为 unresolved。[构建依赖](../requirements/astropy-rescore.txt)

## Development Set Diagnostics

### Ambiguous Pytest Failure Labels

核查对象为确定性夹具的同补丁复验 `46620752457`。SWE-bench 5.0.2 的 `harness/reporting.py:89–109` 先读取逐题报告的 resolved 与 unresolved，再对 unresolved 和 error 个例串接测试输出及实例日志，追加分类。发行版 `harness/infra_failure.py:59–86` 顺序查找首个匹配签名。日志任意位置出现 `no tests ran` 或 `collected 0 items` 就会命中 `no_tests_collected`，归入 ambiguous。分类器没有区分外层测试会话和测试启动的内层 pytest。读取的是 PyPI wheel，已核验 SHA-256 为 `b7f0416a1e686eca22c2f749b5f816685a202835032f6683080e2b53545bbb62`。[官方发行包](https://pypi.org/project/swebench/5.0.2/)

此案完整测试输出出现 5 处上述匹配，外层确实收集 72 项，最终为 3 failed、64 passed、5 skipped。目标测试 0/1，回归测试 64/64，官方逐题结果 unresolved。样本继续保留在解决率分母中。首次运行使用相同 284 字节补丁，PEP 517 构建依赖无法联网，触发优先级更高的 network_unreachable。复验日志确认使用离线 wheel 后安装成功。两次评测证据及原有分类均已保留。[首次运行](https://github.com/CY-999/PatchLedger/actions/runs/46618808588) · [独立复验](https://github.com/CY-999/PatchLedger/actions/runs/46620752457)

### Build Dependencies

在观察新增题结果前，检查了十个冻结公开基线提交根目录的 `pyproject.toml`。三个实例声明 PEP 517 构建依赖。为两种策略准备相同、无公网出口的评分容器，原有官方安装与评分命令均保留。控制端只下载锁定的纯 Python wheel，校验哈希后复制进对应的评分容器。pip 从容器内文件选择实际需要的依赖。

| 实例 | 上游构建约束 | 本地 wheel 准备 |
|---|---|---|
| `pytest-dev__pytest-8906` | setuptools≥42、setuptools-scm[toml]≥3.4、wheel | 沿用已有五个固定 wheel，含 setuptools-scm 的 packaging、tomli 依赖。[公开构建清单](https://github.com/pytest-dev/pytest/blob/69356d20cfee9a81972dcbf93d8caf9eabe113e8/pyproject.toml) |
| `pallets__flask-5063` | setuptools，setuptools.build_meta | 复用上述文件源。后端依据该任务自行选择。[公开构建清单](https://github.com/pallets/flask/blob/182ce3dd15dfa3537391c3efaf9c3ff407d134d4/pyproject.toml) |
| `pylint-dev__pylint-7993` | setuptools~=62.6、wheel~=0.37.1 | 单独锁定 setuptools 62.6.0、wheel 0.37.1。原五个 wheel 中这两项版本超出声明范围。[公开构建清单](https://github.com/pylint-dev/pylint/blob/e90702074e68e20dc8e5df5013ee3ecf22139c3e/pyproject.toml) |

其余七个公开基线根目录没有该构建文件，未据此推断其全部运行依赖已满足。Requests 新实例的公开 conftest 直接从 pytest-httpbin fixture 获取服务 URL，公开 requirements 锁定 pytest-httpbin 0.2.0、httpbin 0.4.1，保留断网容器。旧 Requests Smoke 的内部 DNS 服务继续只用于原实例。镜像元数据确认了平台与压缩体积，完整评分能力由各臂的实际安装日志、补丁应用、官方报告及外层测试输出验证。[公开 conftest](https://github.com/psf/requests/blob/36453b95b13079296776d11b09cab2567ea3e703/tests/conftest.py) · [公开依赖](https://github.com/psf/requests/blob/36453b95b13079296776d11b09cab2567ea3e703/requirements.txt)

### Requests Network Fixtures

新题初评的两臂均为 unresolved，目标 1/1、回归 73/75。两个官方回归失败均涉及连接 10.255.255.1:80 时内核立即返回网络不可达。冻结 Requests 测试期望的是 100 毫秒连接超时。外层日志还各有 108 个 pytest 设置错误，其中 105 次缺 httpbin provider、2 次缺 httpbin_secure、1 次缺 mocker。官方评分子集与整份日志的用例范围不同。[Full 初评](https://github.com/CY-999/PatchLedger/actions/runs/46632719838) · [Mask 初评](https://github.com/CY-999/PatchLedger/actions/runs/46633571208)

两个原预测的独立复验和本题 Summary 的评分使用相同的内部 Docker bridge 环境。它没有宿主端口，固定同网段未分配地址 10.255.255.1。探针用真实 TCP 套接字验证该地址连接超时、容器没有默认路由、访问网段外文档地址立即返回 ENETUNREACH。Docker 的显式 DNS 上游仅为容器回环地址，启动时复查 HostConfig 与容器内解析器。诊断程序继承官方评分用户，记录实际 UID 和 Python 版本。其余题及推理容器继续采用原配置。

真实 httpbin 0.4.1、pytest-mock 0.11.0 及该基线声明的应用依赖在隔离容器内离线准备。控制端核验十个发布包的 SHA-256。七个 wheel 由 pip 安装，另三个历史源码包直接加载发行包中的 Python 库和随包数据。这样可使用 MarkupSafe 已发布的纯 Python 实现，无需为旧 C 扩展配置编译器或构建工具。pytest-httpbin 原版本 0.2.0 的测试服务器证书已于 2025-06-23 到期，复验选择同 fixture 接口的 1.0.2，其公开证书有效至 2039-02-06。1.0.x 增加 IP SAN，可能影响专门验证旧版证书警告的用例，因此单列环境敏感性。[插件版本记录](https://github.com/kevin1024/pytest-httpbin) · [Requests 对证书变化的记录](https://github.com/psf/requests/issues/5530)

探针须通过真实 HTTP、开启证书验证的 HTTPS，以及冻结公开源码内两个超时用例、一个 mocker 用例和一个经由 pytest-httpbin fixture 的 HTTP 用例。四个节点均可在首次外层日志中核对。只有两个原预测摘要相符、同一版本下的两次验收完成且无残余已知环境错误时，才展示修正该实例后的配对解决率。原始结果始终保留。

两次原补丁复验均在提交 `6ad7aaeac0` 上完成。逐臂对比归档的 `patch.diff`，复验与各自初评的 SHA-256 相同。两个容器均以 Python 3.9.20 通过完整环境探针，官方目标测试均为 1/1、回归均为 75/75，评分均为 resolved。两次初评各有 108 个 fixture 初始化错误，合计 216 次。按每臂 185 个外层节点对齐，原有 108 个初始化错误在两次复验中各转为 105 个通过、2 个失败、1 个预期失败。另有两个原先失败的超时回归转为通过。两臂的外层最终均为 181 passed、2 failed、1 xfailed、1 xpassed。[Full 原补丁复验](https://github.com/CY-999/PatchLedger/actions/runs/46651545755) · [Mask 原补丁复验](https://github.com/CY-999/PatchLedger/actions/runs/46652174548)

两个剩余失败均在官方目标与回归清单之外。`test_conflicting_post_params` 将表达式字符串传给 `pytest.raises`，pytest 7.4.4 在调用 Requests 前即报 TypeError。`test_https_warnings` 期望 `SubjectAltNameWarning`，两份日志记录的实际警告元组均为空，与更新后的测试证书包含 SAN 一致。保留这两次补充官方评分，同时按冻结条件保留初评作为主表数据，环境修正配对解决率不予采用。
