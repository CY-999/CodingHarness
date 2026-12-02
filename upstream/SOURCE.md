# Upstream source and licensing

The `mini-swe-agent/` snapshot contains the upstream `src/` tree, `pyproject.toml`,
README and license from mini-SWE-agent v2.4.6, commit
`a83fcae82d2a08f0ee0c688f9d137b3566c097f8`. The SHA-256 of the source archive
used to obtain this snapshot is `f6c724076f94a9c9a246d6375502386428d2e2ab8d85efdc78f578ecc6f973ad`.
The snapshot retains the original authors' MIT notice. [Upstream commit](https://github.com/SWE-agent/mini-swe-agent/tree/a83fcae82d2a08f0ee0c688f9d137b3566c097f8) · [Original license](mini-swe-agent/LICENSE.md)

The inference environment installs the matching PyPI release. The Linux lock
records the CPython 3.11.9 dependency versions and wheel hashes. The separate
evaluation requirements pin SWE-bench 5.0.2 and its grading environment.
[Inference lock](../requirements/inference.txt) · [Evaluation dependencies](../requirements/evaluation.txt)

PatchLedger's own runtime, model adapter, research tooling and documentation
are distributed under the project MIT license. Third-party software, datasets
and upstream issue text retain their respective terms. [PatchLedger license](../LICENSE)
