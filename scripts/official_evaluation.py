"""Run the stock SWE-bench CLI without external container network access."""

import io
import os
from pathlib import Path
import runpy
import tarfile
from unittest.mock import patch

if __package__:
    from .study_tasks import lookup
else:
    from study_tasks import lookup


def main():
    from docker.models.containers import Container, ContainerCollection
    # 5.0.2 requests SYS_ADMIN for browser benchmarks. The pinned Python Lite
    # tasks do not need it. Leave test scripts, patch handling and grading alone.
    create_container = ContainerCollection.create
    start_container = Container.start
    diagnostic = os.environ.get("EVAL_REQUESTS_SENSITIVITY") == "true"
    formal = os.environ.get("FORMAL_EVALUATION") == "true"
    waiting = set()

    def start_with_fixture(container, *args, **kwargs):
        result = start_container(container, *args, **kwargs)
        if container.id in waiting:
            waiting.remove(container.id)
            # Leave fixture setup under the user selected by SWE-bench for this image.
            # An empty Config.User has Docker's image-default semantics.
            container.reload()
            if container.attrs["HostConfig"].get("Dns") != ["127.0.0.1"]:
                raise RuntimeError("Unexpected DNS upstream in Requests evaluation")
            eval_user = container.attrs["Config"].get("User") or ""
            rc, output = container.exec_run(["/usr/bin/timeout","-k","3s","150s",
                "/opt/miniconda3/envs/testbed/bin/python","/tmp/requests-fixture-probe.py","install"],
                workdir="/tmp", user=eval_user)
            Path("evidence/requests-environment.log").write_bytes(output)
            if rc:
                raise RuntimeError("Offline Requests test environment probe failed")
        return result

    def create_offline(collection, image, **options):
        permitted = {"name", "user", "detach", "command", "cap_add"}
        if set(options) - permitted or image != os.environ["IMAGE"] + ":latest":
            raise ValueError("Unexpected evaluation container configuration")
        options.pop("cap_add", None)
        network = os.environ.get("EVAL_HTTP_NETWORK") or "none"
        if diagnostic and (os.environ["INSTANCE"] != "psf__requests-3362" or network=="none"):
            raise ValueError("Requests sensitivity needs an isolated evaluation network")
        if network != "none":
            prefix = "requests-fixture" if diagnostic else "http-test"
            expected = "{}-prediction-{}-{}".format(prefix,os.environ["GITHUB_RUN_ID"],os.environ["GITHUB_RUN_ATTEMPT"])
            httpbin_cases = {"psf__requests-2317"} if formal else {"psf__requests-863"}
            if network != expected or (not diagnostic and os.environ["INSTANCE"] not in httpbin_cases):
                raise ValueError("Unexpected evaluation service network")
            config = collection.client.networks.get(network).attrs
            if not config["Internal"] or config["Options"].get("com.docker.network.bridge.gateway_mode_ipv4") != "isolated":
                raise ValueError("Evaluation service bridge must be isolated")
            if diagnostic:
                cfg, = config["IPAM"]["Config"]
                if (cfg["Subnet"]!="10.255.254.0/23" or cfg["IPRange"]!="10.255.254.128/28"
                        or cfg.get("AuxiliaryAddresses",{}).get("deadline-target")!="10.255.255.1"
                        or config["Driver"]!="bridge" or config.get("EnableIPv6") or config.get("Containers")):
                    raise ValueError("Unexpected timeout probe network")
                options["environment"] = {"PYTHONPATH":"/tmp/requests-fixtures"}
                # Docker's embedded resolver on a user-defined bridge may appear as
                # 127.0.0.11; restrict every configured DNS upstream to the container.
                options["dns"] = ["127.0.0.1"]
                options["dns_opt"] = ["timeout:1", "attempts:1"]
        wheelhouse = os.environ.get("EVAL_WHEELHOUSE")
        if wheelhouse:
            registration = {"formal": True} if formal else {"study": os.environ.get("CONTEXT_STUDY") == "true"}
            task = lookup(os.environ["INSTANCE"], evaluation_metadata=True, **registration)
            if not task["wheel_lock"] or network != "none":
                raise ValueError("Unexpected offline wheelhouse configuration")
            options["environment"] = {"PIP_NO_INDEX": "1", "PIP_FIND_LINKS": "/tmp/codingharness-wheels"}
        container = create_container(collection, image, **options, network_mode=network,
                                     privileged=False, security_opt=["no-new-privileges"])
        if diagnostic:
            from requests_fixture import supply
            try:
                supply(container)
                waiting.add(container.id)
            except Exception:
                container.remove(force=True)
                raise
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

    with patch.object(ContainerCollection, "create", create_offline), patch.object(Container, "start", start_with_fixture):
        runpy.run_module("swebench.harness.run_evaluation", run_name="__main__")


if __name__ == "__main__":
    main()
