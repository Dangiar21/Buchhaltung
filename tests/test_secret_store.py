import json
import os
import shutil
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from src.core import secret_store
from src.core.config import ConfigManager


class TestSecretStore(unittest.TestCase):
    def test_env_var_takes_precedence_over_keyring(self):
        mock_kr = MagicMock()
        mock_kr.get_password.return_value = "from-keyring"
        with patch.dict(os.environ, {"GEMINI_API_KEY": "from-env"}, clear=False):
            with patch.dict("sys.modules", {"keyring": mock_kr}):
                val, source = secret_store.get_api_key_with_source("gemini")
        self.assertEqual(val, "from-env")
        self.assertEqual(source, "env:GEMINI_API_KEY")

    def test_set_get_delete_with_mocked_keyring(self):
        import types

        store = {}
        fake_fail_cls = type("FailKeyring", (), {})
        fake_pwd_delete_err = type("PasswordDeleteError", (Exception,), {})

        mock_kr = MagicMock()
        mock_kr.get_keyring.return_value = object()
        mock_kr.set_password.side_effect = lambda svc, acct, pw: store.__setitem__((svc, acct), pw)
        mock_kr.get_password.side_effect = lambda svc, acct: store.get((svc, acct))
        mock_kr.delete_password.side_effect = lambda svc, acct: store.pop((svc, acct), None)

        fake_fail_mod = types.SimpleNamespace(Keyring=fake_fail_cls)
        fake_backends_mod = types.SimpleNamespace(fail=fake_fail_mod)
        fake_errors_mod = types.SimpleNamespace(PasswordDeleteError=fake_pwd_delete_err)

        env_clean = {k: v for k, v in os.environ.items() if k not in ("GEMINI_API_KEY", "GOOGLE_API_KEY")}
        with patch.dict(os.environ, env_clean, clear=True):
            with patch.dict(
                "sys.modules",
                {
                    "keyring": mock_kr,
                    "keyring.backends": fake_backends_mod,
                    "keyring.backends.fail": fake_fail_mod,
                    "keyring.errors": fake_errors_mod,
                },
            ):
                ok, msg = secret_store.set_api_key("gemini", "gem_test_123")
                self.assertTrue(ok, msg)
                self.assertEqual(secret_store.get_api_key_with_source("gemini"), ("gem_test_123", "keyring"))
                ok_d, msg_d = secret_store.delete_api_key("gemini")
                self.assertTrue(ok_d, msg_d)
                self.assertEqual(secret_store.get_api_key("gemini"), "")

    def test_config_manager_strips_all_secret_keys(self):
        tmpdir = tempfile.mkdtemp()
        try:
            cfg_path = os.path.join(tmpdir, "config.json")
            with open(cfg_path, "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "language": "DE",
                        "gemini_api_key": "secret1",
                        "api_key": "secret2",
                        "llm_api_key": "secret3",
                    },
                    f,
                )
            cm = ConfigManager(cfg_path)
            cm.save()
            with open(cfg_path, "r", encoding="utf-8") as f:
                saved = f.read()
            for s in ("secret1", "secret2", "secret3"):
                self.assertNotIn(s, saved)
        finally:
            shutil.rmtree(tmpdir, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
