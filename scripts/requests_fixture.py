"""Prepare immutable public fixture distributions and probe the isolated Requests evaluator."""
import errno
import hashlib
import importlib
import io
import json
import os
from pathlib import Path
import re
import socket
import ssl
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
from shutil import copyfileobj

BASE = "36453b95b13079296776d11b09cab2567ea3e703"
PREFIX = Path("/tmp/requests-fixtures")
SUPPLY = Path("/tmp/requests-fixture-supply")
SOURCE_PACKAGES = {"Flask-0.10.1": "flask", "MarkupSafe-0.23": "markupsafe",
                   "itsdangerous-0.24": "itsdangerous.py"}


def supply(container):
    root = Path(__file__).resolve().parents[1]
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode="w") as archive:
        for line in (root / "requirements/requests-fixtures.txt").read_text().splitlines():
            if not line or line.startswith("#"):
                continue
            filename, digest = line.split()
            name, suffix = filename.split("-", 1)
            version = suffix.split("-")[0].removesuffix(".tar.gz")
            with urllib.request.urlopen(f"https://pypi.org/pypi/{name}/{version}/json",timeout=20) as response:
                meta = json.load(response)
            item, = [a for a in meta["urls"] if a["filename"] == filename]
            if item["digests"]["sha256"] != digest or not item["url"].startswith("https://files.pythonhosted.org/"):
                raise ValueError("Unexpected fixture artifact metadata")
            with urllib.request.urlopen(item["url"],timeout=30) as response:
                raw = response.read(2*1024*1024)
            if len(raw) != item["size"] or hashlib.sha256(raw).hexdigest() != digest:
                raise ValueError("Invalid fixture archive")
            entry = tarfile.TarInfo(f"{SUPPLY.name}/{filename}")
            entry.size = len(raw)
            archive.addfile(entry, io.BytesIO(raw))
        archive.add(__file__,arcname="requests-fixture-probe.py")
    if not container.put_archive("/tmp",data.getvalue()):
        raise RuntimeError("Could not supply the evaluation fixture")


def install():
    """Install wheels and use unmodified pure-Python libraries from the three pinned sdists."""
    wheels = sorted(SUPPLY.glob("*.whl"))
    if len(wheels) != 7 or {p.name for p in SUPPLY.glob("*.tar.gz")} != {s+".tar.gz" for s in SOURCE_PACKAGES}:
        raise ValueError("Incomplete Requests fixture distributions")
    PREFIX.mkdir()
    subprocess.run([sys.executable, "-m", "pip", "install", "--disable-pip-version-check",
                    "--no-index", "--no-deps", "--no-compile", "--no-cache-dir", "--target", str(PREFIX),
                    *map(str,wheels)], check=True)
    for distribution, module in SOURCE_PACKAGES.items():
        with tarfile.open(SUPPLY / (distribution+".tar.gz"), "r:gz") as archive:
            for member in archive:
                parts = member.name.split("/")
                if (len(parts) < 2 or parts[0] != distribution or
                        not (parts[1] == module or parts[1].lower() == distribution.split("-")[0].lower()+".egg-info")):
                    continue
                if member.isdir():
                    continue
                if not member.isfile() or any(p in {"", ".", ".."} or "\\" in p for p in parts):
                    raise ValueError("Unexpected source package member")
                destination = PREFIX.joinpath(*parts[1:])
                destination.parent.mkdir(parents=True, exist_ok=True)
                with archive.extractfile(member) as src, destination.open("xb") as dest:
                    copyfileobj(src, dest)
        init = PREFIX / module if module.endswith(".py") else PREFIX / module / "__init__.py"
        if not init.is_file():
            raise ValueError(f"Missing public library in {distribution}")


def probe():
    for library in ("flask", "markupsafe", "itsdangerous", "jinja2", "werkzeug", "decorator",
                    "six", "pytest_mock", "pytest_httpbin", "httpbin"):
        origin = Path(importlib.import_module(library).__file__).resolve()
        if not origin.is_relative_to(PREFIX):
            raise RuntimeError(f"Fixture library loaded from outside the pinned supply: {library}")
    resolvers = [r.split()[1] for r in Path("/etc/resolv.conf").read_text().splitlines()
                 if r.split()[:1] == ["nameserver"]]
    if not resolvers or set(resolvers) - {"127.0.0.11", "127.0.0.1"}:
        raise RuntimeError("Unexpected DNS resolver in isolated evaluator")
    default_rows = [r.split() for r in Path("/proc/net/route").read_text().splitlines()[1:]]
    if any(r[1] == "00000000" for r in default_rows):
        raise RuntimeError("Isolated network unexpectedly has a default route")
    with socket.socket(socket.AF_INET,socket.SOCK_STREAM) as s:
        s.settimeout(0.1)
        if s.connect_ex(("192.0.2.1",80)) != errno.ENETUNREACH:
            raise RuntimeError("Off-subnet route unexpectedly present")
    with socket.socket(socket.AF_INET,socket.SOCK_STREAM) as s:
        s.settimeout(0.1)
        try:
            s.connect(("10.255.255.1",80))
        except socket.timeout:
            pass
        else:
            raise RuntimeError("Reserved LAN address accepted a connection")

    from pytest_httpbin import certs, serve
    from httpbin import app
    for factory in (serve.Server,serve.SecureServer):
        server = factory(application=app)
        server.start()
        try:
            ctx = ssl.create_default_context(cafile=certs.where()) if factory is serve.SecureServer else None
            # The published certificate has localhost as its DNS identity.
            url = server.url.replace("127.0.0.1","localhost") + "/get"
            with urllib.request.urlopen(url,timeout=5,context=ctx) as reply:
                if reply.status != 200 or "headers" not in json.load(reply):
                    raise RuntimeError("Published HTTP fixture failed")
        finally:
            server.stop()
    with tempfile.TemporaryDirectory(prefix="requests-public-probe-") as d:
        # Use original public sources from the exact frozen base; evaluator tests and candidate are untouched.
        with tempfile.TemporaryFile() as stream:
            subprocess.run(["git","-c","safe.directory=/testbed","-C","/testbed","archive",BASE],stdout=stream,check=True)
            stream.seek(0)
            subprocess.run(["tar","-xf","-","-C",d],stdin=stream,check=True)
        nodes = ["TestTimeout::test_connect_timeout","TestTimeout::test_total_timeout_connect",
                 "TestRequests::test_session_close_proxy_clear","TestRequests::test_HTTP_200_OK_GET_WITH_PARAMS"]
        command = [sys.executable,"-m","pytest","-q","--disable-warnings",*["tests/test_requests.py::"+n for n in nodes]]
        completed = subprocess.run(command,cwd=d,text=True,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,timeout=40)
        if completed.returncode or not re.search(r"\b4 passed\b",completed.stdout):
            print(completed.stdout[-4000:])
            raise RuntimeError("Public baseline fixture probe failed")
    print("Verified isolated TCP timeout, absent default/off-subnet route, loopback DNS upstream, "
          f"real HTTP and verified TLS, four public pytest cases; uid={os.geteuid()} python={sys.version.split()[0]}")


if __name__=="__main__":
    if sys.argv[1:] == ["install"]:
        install()
        subprocess.run([sys.executable,__file__,"probe"],check=True,env={**os.environ,"PYTHONPATH":str(PREFIX)})
    elif sys.argv[1:] == ["probe"]:
        probe()
    else:
        raise SystemExit("Expected install or probe")
