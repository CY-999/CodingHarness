"""Run the local runtime suite with a disposable upstream configuration."""

import os
from pathlib import Path
import tempfile
import unittest


def main():
    root = Path(__file__).resolve().parents[1]
    with tempfile.TemporaryDirectory(prefix="codingharness-tests-") as work:
        os.environ.update(MSWEA_GLOBAL_CONFIG_DIR=work, MSWEA_SILENT_STARTUP="1",
                          LITELLM_LOCAL_MODEL_COST_MAP="True")
        suite = unittest.defaultTestLoader.discover(str(root / "tests"))
        return not unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful()


if __name__ == "__main__":
    raise SystemExit(main())
