import io
from pathlib import Path
import subprocess
import tarfile
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from scripts import score_requests_environment as fixture
from scripts.study_archive import openssl


class OfflineRequestsServiceTests(unittest.TestCase):
    def test_certification_grants_only_service_identity(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            ca, leaf = fixture.certificates(root)
            self.assertEqual(set(ca), {fixture.CA_NAME})
            self.assertEqual(set(leaf), {"server.crt", "server.key"})
            self.assertIn(b"CERTIFICATE", ca[fixture.CA_NAME])
            self.assertNotIn(b"PRIVATE KEY", ca[fixture.CA_NAME])
            verify = ["verify", "-CAfile", root / fixture.CA_NAME, "-verify_hostname"]
            cert = root / "server.crt"
            self.assertIn(b": OK", openssl(*verify, "httpbin.org", cert))
            with self.assertRaises(subprocess.CalledProcessError):
                openssl(*verify, "www.google.co.uk", cert)
            with self.assertRaises(subprocess.CalledProcessError):
                openssl("verify", "-no-CAfile", "-no-CApath", cert)

    def test_only_requested_files_reach_container_tmp(self):
        with patch.object(subprocess, "run") as run:
            fixture.supply(SimpleNamespace(id="isolated-grader"), {fixture.CA_NAME: b"public cert"})
        args, kwargs = run.call_args
        self.assertEqual(args[0], ["docker", "exec", "-i", "isolated-grader", "tar", "-x", "-C", "/tmp", "-f", "-"])
        with tarfile.open(fileobj=io.BytesIO(kwargs["input"])) as data:
            self.assertEqual(data.getnames(), [fixture.CA_NAME])
            self.assertEqual(data.getmember(fixture.CA_NAME).mode, 0o444)
            self.assertEqual(data.extractfile(fixture.CA_NAME).read(), b"public cert")
        with self.assertRaises(ValueError):
            fixture.supply(SimpleNamespace(id="isolated-grader"), {"ca.key": b"test"})

    def test_disposable_provider_preserves_the_current_roots(self):
        from scripts import requests_session_ca as provider
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            ca, _ = fixture.certificates(root)
            original = (root / "server.crt").read_bytes()
            target = root / "overlay.pem"
            provider.extend_bundle(target, original, ca[fixture.CA_NAME])
            self.assertEqual(target.read_bytes(), original + b"\n" + ca[fixture.CA_NAME])
            with self.assertRaises(ValueError):
                provider.extend_bundle(target, target.read_bytes(), ca[fixture.CA_NAME])
            with self.assertRaises(ValueError):
                provider.extend_bundle(target, original, (root / "server.key").read_bytes())
        compile(provider.CHECK, "frozen-client-probe", "exec")
        self.assertEqual(provider.SESSION_CA_OK, fixture.SESSION_CA_OK)

    def test_default_scoring_entry_is_unchanged(self):
        shell = Path("scripts/evaluate.sh").read_text()
        self.assertIn("scorer=scripts/official_evaluation.py", shell)
        self.assertIn('if [[ "${EVAL_REQUESTS_TLS_REVIEW:-}" == true ]]; then', shell)
        self.assertIn('&& "$INSTANCE" == psf__requests-2317 ]]', shell)
        compile(fixture.PROBE, "independent-fixture-probe", "exec")


if __name__ == "__main__":
    unittest.main()
