"""Prepare and verify the disposable default CA store for a legacy Requests evaluator."""
from hashlib import sha256
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import urllib.request
import zipfile


VERSION = "2024.8.30"
WHEEL = "certifi-2024.8.30-py3-none-any.whl"
# This pure-Python wheel is also registered in requirements/scientific-build.txt.
WHEEL_SHA256 = "922820b53db7a7257ffbda3f597266d435245903d80737e34f8a45ff3e3230d8"
OVERLAY = "/tmp/benchmark-session-trust"
BASE = "091991be0da19de9108dbe5e3752917fea3d7fdc"
SESSION_CA_OK = "Verified frozen Requests default and prepared sessions, original roots retained, unrelated CA and wrong hostname rejected"


def wheel_bytes():
    with urllib.request.urlopen(f"https://pypi.org/pypi/certifi/{VERSION}/json", timeout=15) as response:
        metadata = json.load(response)
    item, = [entry for entry in metadata["urls"] if entry["filename"] == WHEEL]
    if item["digests"]["sha256"] != WHEEL_SHA256 or not item["url"].startswith("https://files.pythonhosted.org/"):
        raise ValueError("Unexpected certifi artifact")
    with urllib.request.urlopen(item["url"], timeout=25) as response:
        wheel = response.read(512 * 1024)
    if sha256(wheel).hexdigest() != WHEEL_SHA256:
        raise ValueError("Unexpected certifi wheel digest")
    return wheel


def extend_bundle(path, original, issuer):
    if not original.count(b"-----BEGIN CERTIFICATE-----") or issuer.count(b"-----BEGIN CERTIFICATE-----") != 1:
        raise ValueError("Expected an original certificate bundle and a single fixture certificate")
    if issuer.strip() in original or b"PRIVATE KEY" in issuer:
        raise ValueError("Unexpected fixture certificate")
    # Retain the original viewer's exact PEM bytes, including all existing roots.
    path.write_bytes(original + b"\n" + issuer)


CHECK = """
import socket, ssl, sys
from pathlib import Path
overlay, checkout, old = sys.argv[1:]
sys.path[0:0]=[overlay, checkout]
import certifi, requests
bundle=Path(certifi.where()).resolve()
assert bundle == Path(overlay)/'certifi/cacert.pem'
assert Path(requests.__file__).resolve().is_relative_to(Path(checkout))
assert Path(requests.certs.where()).resolve() == bundle
url='https://httpbin.org/get'
# Every observation uses a fresh client and handshake.
for prepared in (False,True):
    with requests.Session() as client:
        response=(client.send(requests.Request('GET',url).prepare(),timeout=4) if prepared
                  else client.get(url,timeout=4))
        assert response.status_code==200 and response.json()['url']==url
ip=socket.gethostbyname('httpbin.org')
for target, options in ((url,{'verify': old}),('https://'+ip+'/get',{})):
    with requests.Session() as client:
        try:
            client.send(requests.Request('GET',target).prepare(),timeout=4,**options)
        except (requests.exceptions.SSLError,ssl.CertificateError):
            pass
        else:
            raise ValueError('Invalid issuer or origin was accepted')
"""


def prepare(wheel):
    if sha256(wheel).hexdigest() != WHEEL_SHA256:
        raise ValueError("Unexpected certifi wheel digest")
    overlay = Path(OVERLAY)
    overlay.mkdir(mode=0o755)
    with tempfile.TemporaryDirectory(prefix="benchmark-requests-base-") as directory:
        checkout = Path(directory)
        # Capture the pinned public client source only, before the evaluator applies any prediction.
        source = subprocess.check_output(["git", "-c", "safe.directory=/testbed", "-C", "/testbed",
                                          "archive", BASE, "requests"], timeout=15)
        subprocess.run(["tar", "-xf", "-", "-C", checkout], input=source, check=True, timeout=15)
        sys.path.insert(0, str(checkout))
        import requests
        if not Path(requests.__file__).resolve().is_relative_to(checkout):
            raise ValueError("Expected the frozen public client")
        original = Path(requests.certs.where()).read_bytes()
        old = checkout / "original-authorities.pem"
        old.write_bytes(original)
        # Use Requests' supported external certifi provider. It is scoped to the
        # grading subprocess and works with both packaged and vendored original roots.
        with zipfile.ZipFile(io.BytesIO(wheel)) as archive:
            files = [n for n in archive.namelist() if n.startswith("certifi/")]
            if any(not Path(n).name or Path(n).parent.as_posix() != "certifi" for n in files):
                raise ValueError("Unexpected certifi package layout")
            for name in files:
                archive.extract(name, overlay)
        extend_bundle(overlay / "certifi/cacert.pem", original, Path("/tmp/benchmark-http-ca.pem").read_bytes())
        subprocess.run([sys.executable, "-I", "-c", CHECK, str(overlay), str(checkout), str(old)],
                       check=True, timeout=35)
    print(SESSION_CA_OK)


if __name__ == "__main__":
    prepare(sys.stdin.buffer.read(512 * 1024))
