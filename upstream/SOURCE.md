# Upstream Source and Licensing

本目录保存 mini-SWE-agent v2.4.6 的 `src/`、`pyproject.toml`、README 和 MIT 许可证。上游提交为 `a83fcae82d2a08f0ee0c688f9d137b3566c097f8`，用于提取快照的源代码归档 SHA-256 为 `f6c724076f94a9c9a246d6375502386428d2e2ab8d85efdc78f578ecc6f973ad`。[上游提交](https://github.com/SWE-agent/mini-swe-agent/tree/a83fcae82d2a08f0ee0c688f9d137b3566c097f8) · [原始许可证](mini-swe-agent/LICENSE.md)

Linux 推理环境使用对应版本的 PyPI 发布包。推理锁文件记录 CPython 3.11.9 的依赖版本及 wheel 哈希，独立评分环境使用 SWE-bench 5.0.2。[推理依赖](../requirements/inference.txt) · [评分依赖](../requirements/evaluation.txt)

PatchLedger 自有运行时、模型适配器、研究工具和文档采用 MIT 许可证。第三方软件、数据集与上游 Issue 文本适用各自的许可条款。[PatchLedger 许可证](../LICENSE)
