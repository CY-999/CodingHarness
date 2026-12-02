"""Run the stock Requests 2317 evaluator with isolated HTTP, HTTPS and TCP fixtures."""
from contextlib import ExitStack
import io
import os
from pathlib import Path
import re
import subprocess
import tarfile
import tempfile
from unittest.mock import patch

if __package__:
    from . import official_evaluation, requests_session_ca
    from .requests_session_ca import SESSION_CA_OK
    from .study_archive import openssl
else:
    import official_evaluation, requests_session_ca
    from requests_session_ca import SESSION_CA_OK
    from study_archive import openssl


HTTPBIN = "kennethreitz/httpbin@sha256:599fe5e5073102dbb0ee3dbb65f049dab44fa9fc251f6835c9990f8fb196a72b"
PYTHON = "/opt/miniconda3/envs/testbed/bin/python"
CA_NAME = "benchmark-http-ca.pem"
CA = "/tmp/" + CA_NAME
ISOLATION = {"com.docker.network.bridge.gateway_mode_ipv4": "isolated"}


def certificates(directory):
    root = directory / "ca.key"
    authority = directory / CA_NAME
    key = directory / "server.key"
    request = directory / "server.csr"
    cert = directory / "server.crt"
    ext = directory / "leaf.ext"
    openssl("req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1", "-sha256",
            "-subj", "/CN=CodingHarness offline fixture", "-addext", "basicConstraints=critical,CA:TRUE",
            "-addext", "keyUsage=critical,keyCertSign,cRLSign", "-keyout", root, "-out", authority)
    openssl("req", "-new", "-newkey", "rsa:2048", "-nodes", "-subj", "/CN=httpbin.org",
            "-keyout", key, "-out", request)
    ext.write_text("subjectAltName=DNS:httpbin.org\nextendedKeyUsage=serverAuth\n"
                   "basicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature,keyEncipherment\n",
                   encoding="ascii")
    openssl("x509", "-req", "-in", request, "-CA", authority, "-CAkey", root, "-CAcreateserial",
            "-days", "1", "-sha256", "-extfile", ext, "-out", cert)
    # The signing key stays on the disposable runner. Only the leaf listener receives its private key.
    return {CA_NAME: authority.read_bytes()}, {f.name: f.read_bytes() for f in (cert, key)}


def supply(container, files):
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode="w") as archive:
        for name, content in files.items():
            if name not in {CA_NAME, "server.key", "server.crt"}:
                raise ValueError("Unexpected TLS fixture material")
            entry = tarfile.TarInfo(name)
            entry.mode = 0o400 if name.endswith(".key") else 0o444
            entry.size = len(content)
            archive.addfile(entry, io.BytesIO(content))
    # docker cp cannot write through a read-only root on all daemon versions. The
    # running service extracts its own archive inside its existing writable /tmp.
    subprocess.run(["docker", "exec", "-i", container.id, "tar", "-x", "-C", "/tmp", "-f", "-"],
                   input=data.getvalue(), check=True, capture_output=True, timeout=15)


PROBE_OK = 'Verified no default route, cross-host redirect, trusted HTTPS, CA/hostname rejection and TCP timeout'
PROBE = """
import json, socket, ssl, time, urllib.request
from urllib.parse import urlencode
from pathlib import Path
assert not any(line.split()[1]=='00000000' for line in Path('/proc/net/route').read_text().splitlines()[1:])
ctx=ssl.create_default_context(cafile='/tmp/benchmark-http-ca.pem')
for attempt in range(30):
    try:
        with urllib.request.urlopen('https://httpbin.org/get',timeout=2,context=ctx) as reply:
            assert reply.status==200 and json.load(reply)['url']=='https://httpbin.org/get'
        break
    except OSError:
        if attempt==29: raise
        time.sleep(.25)
with urllib.request.urlopen('http://httpbin.org/redirect-to?'+urlencode({'url':'http://www.google.co.uk/'}),timeout=3) as reply:
    assert reply.geturl()=='http://www.google.co.uk/' and reply.status==200
for context,hostname in ((ssl.create_default_context(),'httpbin.org'),(ctx,'wrong.invalid')):
    try:
        with socket.create_connection(('httpbin.org',443),timeout=3) as sock:
            context.wrap_socket(sock,server_hostname=hostname).close()
    except ssl.SSLCertVerificationError: pass
    else: raise ValueError('Invalid certificate or host was accepted')
try: socket.create_connection(('10.255.255.1',80),timeout=.35).close()
except socket.timeout: pass
else: raise ValueError('Deadline fixture did not time out')
""" + f"print({PROBE_OK!r})\n"


def main():
    import docker
    from docker.models.containers import Container, ContainerCollection

    rid = os.environ["GITHUB_RUN_ID"]
    if (os.environ.get("INSTANCE") != "psf__requests-2317" or os.environ.get("FORMAL_EVALUATION") != "true"
            or os.environ.get("EVAL_REQUESTS_TLS_REVIEW") != "true" or os.environ.get("GITHUB_ACTIONS") != "true"
            or os.environ.get("RUNNER_OS") != "Linux" or not re.fullmatch(r"[0-9]+", rid)
            or os.environ.get("GITHUB_RUN_ATTEMPT") != "1"):
        raise ValueError("Expected an independent Requests 2317 review")
    primary_name = f"http-test-prediction-{rid}-1"
    if os.environ.get("EVAL_HTTP_NETWORK") != primary_name:
        raise ValueError("Expected isolated HTTP test bridge")
    client = docker.from_env()
    primary = client.networks.get(primary_name)
    httpbin = client.containers.get(f"httpbin-prediction-{rid}-1")
    config = primary.attrs
    if (config["Internal"] is not True or config["Driver"] != "bridge" or config.get("EnableIPv6")
            or not ISOLATION.items() <= config["Options"].items() or set(config["Containers"]) != {httpbin.id}
            or httpbin.image.id != client.images.get(HTTPBIN).id or httpbin.attrs["HostConfig"]["Privileged"]
            or httpbin.attrs["HostConfig"]["PortBindings"]):
        raise ValueError("Unexpected base HTTP fixture")
    image = os.environ["IMAGE"] + ":latest"
    session_review = os.environ.get("EVAL_REQUESTS_SESSION_CA_REVIEW") == "true"
    wheel = requests_session_ca.wheel_bytes() if session_review else None
    with tempfile.TemporaryDirectory() as temp, ExitStack() as cleanup:
        ca, leaf = certificates(Path(temp))
        supply(httpbin, leaf)
        httpbin.exec_run(["gunicorn", "-b", "0.0.0.0:443", "-k", "gevent", "--keyfile", "/tmp/server.key",
                          "--certfile", "/tmp/server.crt", "httpbin:app"], detach=True)
        addresses = docker.types.IPAMPool(subnet="10.255.254.0/23", iprange="10.255.254.128/28",
                                          aux_addresses={"deadline-target": "10.255.255.1"})
        deadline = client.networks.create(f"deadline-{rid}", driver="bridge", internal=True,
                                          options=ISOLATION, ipam=docker.types.IPAMConfig(pool_configs=[addresses]))
        cleanup.callback(deadline.remove)
        opts = dict(network=primary_name, cap_drop=["ALL"], security_opt=["no-new-privileges"], read_only=True,
                    tmpfs={"/tmp": "rw,nosuid,nodev,size=16m"}, mem_limit="128m", pids_limit=32, dns=["127.0.0.1"])
        # A distinct HTTP origin without application-specific responses.
        site = client.containers.create(image, name="www.google.co.uk", entrypoint=PYTHON,
                                        command=["-I", "-m", "http.server", "80"], working_dir="/tmp",
                                        cap_add=["NET_BIND_SERVICE"], **opts)
        cleanup.callback(site.remove, force=True)
        site.start()
        probe = client.containers.create(image, entrypoint=PYTHON, command=["-I", "-c", "import time; time.sleep(90)"],
                                         **opts)
        try:
            probe.start()
            deadline.connect(probe)
            supply(probe, ca)
            rc, output = probe.exec_run([PYTHON, "-I", "-c", PROBE])
            Path("evidence/requests-environment.log").write_bytes(output)
            if rc:
                raise RuntimeError("The independent offline fixture probe failed")
        finally:
            probe.remove(force=True)

        graders = set()
        create = ContainerCollection.create
        start = Container.start

        def create_grader(collection, image_name, **options):
            if image_name != image or options.get("network_mode") != primary_name or options.get("environment"):
                raise ValueError("Unexpected Requests grading environment")
            options.update(environment={"REQUESTS_CA_BUNDLE": CA}, dns=["127.0.0.1"],
                           dns_opt=["timeout:1", "attempts:1"])
            if session_review:
                options["environment"]["PYTHONPATH"] = requests_session_ca.OVERLAY
            container = create(collection, image_name, **options)
            graders.add(container.id)
            return container

        def attach_grader(container, *args, **kwargs):
            result = start(container, *args, **kwargs)
            if container.id in graders:
                deadline.connect(container)
                supply(container, ca)
                if session_review:
                    source = Path(requests_session_ca.__file__).read_text(encoding="utf-8")
                    probe = subprocess.run(["docker", "exec", "-i", "-w", "/tmp", container.id, PYTHON, "-I", "-c", source],
                                           input=wheel, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=70)
                    Path("evidence/requests-session-ca.log").write_bytes(probe.stdout)
                    if probe.returncode or probe.stdout.decode().splitlines()[-1:] != [SESSION_CA_OK]:
                        raise RuntimeError("Frozen client default CA probe failed")
                container.reload()
                if set(container.attrs["NetworkSettings"]["Networks"]) != {primary_name, deadline.name}:
                    raise RuntimeError("Unexpected scorer connections")
            return result

        with patch.object(ContainerCollection, "create", create_grader), patch.object(Container, "start", attach_grader):
            try:
                official_evaluation.main()
            finally:
                deadline.reload()
                for cid in graders.intersection(deadline.attrs["Containers"]):
                    deadline.disconnect(cid, force=True)


if __name__ == "__main__":
    main()
