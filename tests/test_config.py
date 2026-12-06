import json
import os
import stat
import tempfile
import unittest
from pathlib import Path

from erniectrl.config import ErnieConfig, load_config, save_config


class TestErnieConfig(unittest.TestCase):
    def test_defaults(self):
        cfg = load_config(data_dir=Path(tempfile.mkdtemp()), env={})
        self.assertEqual(cfg.api_key, "")
        self.assertEqual(cfg.account_number, "")
        self.assertEqual(cfg.transport, "auto")
        self.assertIsNone(cfg.chrome_path)

    def test_env_overrides_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            cfg_file = tmp_path / "config.json"
            cfg_file.write_text(
                json.dumps(
                    {
                        "api_key": "sk_live_FILE_KEY",
                        "account_number": "A-FILE0001",
                        "transport": "api",
                        "chrome_path": "/usr/bin/chrome",
                    }
                )
            )
            env = {
                "ERNIE_API_KEY": "sk_live_DEMO_KEY",
                "ERNIE_ACCOUNT_NUMBER": "A-DEMO0001",
                "ERNIE_TRANSPORT": "browser",
                "ERNIE_DATA_DIR": str(tmp_path),
            }
            cfg = load_config(env=env)
            self.assertEqual(cfg.api_key, "sk_live_DEMO_KEY")
            self.assertEqual(cfg.account_number, "A-DEMO0001")
            self.assertEqual(cfg.transport, "browser")
            self.assertEqual(cfg.data_dir, tmp_path)
            self.assertEqual(cfg.chrome_path, "/usr/bin/chrome")

    def test_save_config_creates_parents_and_sets_0600(self):
        with tempfile.TemporaryDirectory() as tmp:
            nested_dir = Path(tmp) / "nested" / "data"
            cfg = ErnieConfig(
                api_key="sk_live_DEMO_KEY",
                account_number="A-DEMO0001",
                transport="api",
                data_dir=nested_dir,
                chrome_path=None,
            )
            saved_path = save_config(cfg)
            self.assertTrue(saved_path.exists())
            mode = stat.S_IMODE(os.stat(saved_path).st_mode)
            self.assertEqual(mode, 0o600)

            loaded = load_config(data_dir=nested_dir, env={})
            self.assertEqual(loaded.api_key, "sk_live_DEMO_KEY")
            self.assertEqual(loaded.account_number, "A-DEMO0001")
            self.assertEqual(loaded.transport, "api")


if __name__ == "__main__":
    unittest.main()
