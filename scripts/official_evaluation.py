"""Run the stock SWE-bench CLI without external container network access."""

import io
import os
from pathlib import Path
import runpy
import tarfile
from unittest.mock import patch

from docker.models.containers import ContainerCollection


def main():
    # 5.0.2 requests SYS_ADMIN for browser benchmarks. The pinned Python Lite
    # tasks do not need it. Leave test scripts, patch handling and grading alone.
    create_container = ContainerCollection.create

    def create_offline(collection, image, **options):
        permitted = {"name", "user", "detach", "command", "cap_add"}
        if set(options) - permitted or image != os.environ["IMAGE"] + ":latest":
            raise ValueError("Unexpected evaluation container configuration")
        options.pop("cap_add", None)
        network = os.environ.get("EVAL_HTTP_NETWORK") or "none"
        if network != "none":
            expected = "http-test-prediction-{}-{}".format(os.environ["GITHUB_RUN_ID"], os.environ["GITHUB_RUN_ATTEMPT"])
            if os.environ["INSTANCE"] != "psf__requests-863" or network != expected:
                raise ValueError("Unexpected evaluation service network")
            config = collection.client.networks.get(network).attrs
            if not config["Internal"] or config["Options"].get("com.docker.network.bridge.gateway_mode_ipv4") != "isolated":
                raise ValueError("Evaluation service bridge must be isolated")
        wheelhouse = os.environ.get("EVAL_WHEELHOUSE")
        if wheelhouse:
            wheelhouse_tasks = {"pytest-dev__pytest-5103", "pytest-dev__pytest-8906",
                               "pallets__flask-5063", "pylint-dev__pylint-7993"}
            if os.environ["INSTANCE"] not in wheelhouse_tasks or network != "none":
                raise ValueError("Unexpected offline wheelhouse configuration")
            options["environment"] = {"PIP_NO_INDEX": "1", "PIP_FIND_LINKS": "/tmp/codingharness-wheels"}
        container = create_container(collection, image, **options, network_mode=network,
                                     privileged=False, security_opt=["no-new-privileges"])
        if wheelhouse:
            try:
                body = io.BytesIO()
                with tarfile.open(fileobj=body, mode="w") as archive:
                    archive.add(wheelhouse, arcname="codingharness-wheels", recursive=False)
                    for path in sorted(Path(wheelhouse).iterdir()):
                        if path.suffix != ".whl" or path.is_symlink() or not path.is_file():
                            raise ValueError("Expected only pinned wheel files")
                        archive.add(path, arcname="codingharness-wheels/" + path.name)
                if not container.put_archive("/tmp", body.getvalue()):
                    raise RuntimeError("Could not copy the offline build dependencies")
            except Exception:
                container.remove(force=True)
                raise
        return container

    with patch.object(ContainerCollection, "create", create_offline):
        runpy.run_module("swebench.harness.run_evaluation", run_name="__main__")


if __name__ == "__main__":
    main()
