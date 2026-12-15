import base64
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from license_client import build_key


class PinTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        env = patch.dict(os.environ, AEROOPT_ED25519_PUBLIC_KEY="", AEROOPT_LICENSE_SERVER="")
        env.start()
        self.addCleanup(env.stop)
        private = Ed25519PrivateKey.generate()
        self.pin = base64.b64encode(private.public_key().public_bytes_raw()).decode()
        payload = {"algorithm": "Ed25519", "public_key": self.pin}
        sig = private.sign(json.dumps(payload, separators=(",", ":")).encode())
        self.reply = dict(payload, ok=True, signature=base64.b64encode(sig).decode())
        mock = patch.object(build_key, "urlopen")
        self.request = mock.start()
        self.addCleanup(mock.stop)
        response = self.request.return_value.__enter__.return_value
        response.geturl.return_value = build_key.LicenseChecker.DEFAULT_URL+"/v1/public_key"
        response.read.side_effect = lambda _: json.dumps(self.reply).encode()

    def test_release_offline(self):
        self.assertIsNone(build_key.prepare(self.folder))
        self.assertFalse(list(self.folder.iterdir()))
        self.request.assert_not_called()
        os.environ["AEROOPT_ED25519_PUBLIC_KEY"] = self.pin
        os.environ["AEROOPT_LICENSE_SERVER"] = "https://example.invalid"
        with patch("sys.frozen", True, create=True), patch.object(
                build_key.LicenseChecker, "_load_state"):
            client = build_key.LicenseChecker()
        self.assertEqual(client._server_url, client.DEFAULT_URL)
        self.assertEqual(client._public_key, build_key.RELEASE_PUBLIC_KEY)
        self.assertFalse(client._hmac_key)

    def test_release_signature(self):
        payload = {"algorithm": "Ed25519", "public_key": build_key.RELEASE_PUBLIC_KEY}
        signature = "ziT5tQyUQ80UlzoUwrmUFaP/ZP4eY4/B8YzMGQ5xdrE6Bk7IkN9TgOqBA0qKPfuTfgTa+bXUgpnoAbWG9BKtCQ=="
        build_key.validate(build_key.RELEASE_PUBLIC_KEY).verify(
            base64.b64decode(signature), json.dumps(payload, separators=(",", ":")).encode())

    def test_remote_diagnostic(self):
        self.assertEqual(build_key.obtain(build_key.LicenseChecker.DEFAULT_URL), self.pin)

    def test_corruption(self):
        self.reply["signature"] = base64.b64encode(bytes(64)).decode()
        with self.assertRaises(InvalidSignature):
            build_key.obtain(build_key.LicenseChecker.DEFAULT_URL)
        self.assertFalse(list(self.folder.iterdir()))

    def test_manual(self):
        os.environ["AEROOPT_LICENSE_SERVER"] = "https://example.invalid"
        with self.assertRaises(ValueError):
            build_key.prepare(self.folder)
        os.environ["AEROOPT_ED25519_PUBLIC_KEY"] = self.pin
        build_key.prepare(self.folder)
        os.environ["AEROOPT_ED25519_PUBLIC_KEY"] = "different"
        with self.assertRaises(ValueError):
            build_key.prepare(self.folder)
        self.request.assert_not_called()


if __name__ == "__main__":
    unittest.main()
