"""All tests use dummy credentials and a temporary path, never the user's store."""
import json
import os
from pathlib import Path
import tempfile
import unittest

from local_testnet_credentials import (
    CredentialError, NAMES, PROFILE, _crypt, load_credentials, merge_credentials, save_credentials,
)


@unittest.skipUnless(os.name == "nt", "Windows DPAPI")
class StoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "credentials.dpapi"
        self.key, self.secret = "A" * 64, "B" * 64

    def test_roundtrip_ciphertext_only(self):
        save_credentials(self.key, self.secret, self.path)
        self.assertNotIn(self.key.encode(), self.path.read_bytes())
        self.assertNotIn(self.secret.encode(), self.path.read_bytes())
        self.assertEqual(load_credentials(self.path), dict(zip(NAMES, (self.key, self.secret))))

    def test_localappdata_redirected_atomic_save(self):
        # Actual MSIX LocalAppData path, but isolated dummy-only temporary folder.
        with tempfile.TemporaryDirectory(prefix="quant1-save-test-", dir=os.environ["LOCALAPPDATA"]) as folder:
            path = Path(folder) / "dummy.dpapi"
            save_credentials(self.key, self.secret, path)
            self.assertEqual(load_credentials(path), dict(zip(NAMES, (self.key, self.secret))))

    def test_absent_no_effect(self):
        environment = {"PATH": "unchanged"}
        merge_credentials(environment, self.path)
        self.assertEqual(environment, {"PATH": "unchanged"})

    def test_override_never_mix(self):
        save_credentials(self.key, self.secret, self.path)
        env = {NAMES[0]: "C" * 64, NAMES[1]: "D" * 64}
        expected = env.copy()
        merge_credentials(env, self.path)
        self.assertEqual(env, expected)
        with self.assertRaises(CredentialError):
            merge_credentials({NAMES[0]: "C" * 64}, self.path)

    def test_tamper_fail_closed(self):
        self.path.write_bytes(b"broken ciphertext")
        with self.assertRaises(CredentialError):
            load_credentials(self.path)

    def test_no_live_or_unknown_fields(self):
        for profile in ("binance_spot_live", PROFILE):
            doc = dict(schema=1, profile=profile, api_key=self.key, api_secret=self.secret)
            if profile == PROFILE:
                doc["endpoint"] = "arbitrary"
            self.path.write_bytes(_crypt(json.dumps(doc).encode(), decrypt=False))
            with self.assertRaises(CredentialError):
                load_credentials(self.path)

    def test_invalid_does_not_overwrite_and_valid_has_backup(self):
        save_credentials(self.key, self.secret, self.path)
        old = self.path.read_bytes()
        with self.assertRaises(CredentialError):
            save_credentials("bad", self.secret, self.path)
        self.assertEqual(self.path.read_bytes(), old)
        save_credentials("C" * 64, "D" * 64, self.path)
        backup = list(self.path.parent.glob("*.bak-*"))
        self.assertEqual(len(backup), 1)
        self.assertEqual(backup[0].read_bytes(), old)


if __name__ == "__main__":
    unittest.main()
