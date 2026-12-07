import json
import os
import stat
import tempfile
import unittest
from pathlib import Path

from erniectrl.config import ErnieConfig, load_config, resolve_default_data_dir, save_config


class TestErnieConfig(unittest.TestCase):
    def test_defaults(self):
        cfg = load_config(data_dir=Path(tempfile.mkdtemp()), env={})
        self.assertEqual(cfg.api_key, "")
        self.assertEqual(cfg.account_number, "")
        self.assertEqual(cfg.email, "")
        self.assertEqual(cfg.refresh_token, "")
        self.assertEqual(cfg.password, "")
        self.assertFalse(cfg.has_credentials)
        self.assertEqual(cfg.transport, "auto")
        self.assertIsNone(cfg.chrome_path)
        self.assertIsNone(cfg.profile_dir)
        self.assertEqual(cfg.browser_channel, "chrome")
        self.assertFalse(cfg.browser_session)
        self.assertEqual(cfg.eta_threshold_seconds, 10.0)
        self.assertEqual(cfg.browser_timeout_ms, 20_000)
        self.assertEqual(cfg.resolved_profile_dir, cfg.data_dir / "chrome-profile")
        self.assertEqual(cfg.api_base_url, "https://api.octopus.energy/v1")
        self.assertEqual(cfg.electricity_mpan, "")
        self.assertEqual(cfg.electricity_serial, "")
        self.assertEqual(cfg.gas_mprn, "")
        self.assertEqual(cfg.gas_serial, "")

    def test_has_credentials(self):
        self.assertFalse(ErnieConfig().has_credentials)
        self.assertTrue(ErnieConfig(api_key="sk_live_DEMO").has_credentials)
        self.assertTrue(ErnieConfig(refresh_token="rt_demo").has_credentials)
        self.assertFalse(ErnieConfig(email="user@example.com").has_credentials)
        self.assertFalse(ErnieConfig(password="secret").has_credentials)
        self.assertTrue(ErnieConfig(email="user@example.com", password="secret").has_credentials)
        self.assertTrue(ErnieConfig(browser_session=True).has_credentials)

    def test_env_overrides_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            cfg_file = tmp_path / "config.json"
            cfg_file.write_text(
                json.dumps(
                    {
                        "api_key": "sk_live_FILE_KEY",
                        "account_number": "A-FILE0001",
                        "email": "file@example.com",
                        "refresh_token": "rt_file",
                        "transport": "api",
                        "chrome_path": "/usr/bin/chrome",
                    }
                )
            )
            env = {
                "ERNIE_API_KEY": "sk_live_DEMO_KEY",
                "ERNIE_ACCOUNT_NUMBER": "A-DEMO0001",
                "ERNIE_EMAIL": "demo@example.com",
                "ERNIE_PASSWORD": "demo-password",
                "ERNIE_REFRESH_TOKEN": "rt_demo",
                "ERNIE_TRANSPORT": "browser",
                "ERNIE_DATA_DIR": str(tmp_path),
            }
            cfg = load_config(env=env)
            self.assertEqual(cfg.api_key, "sk_live_DEMO_KEY")
            self.assertEqual(cfg.account_number, "A-DEMO0001")
            self.assertEqual(cfg.email, "demo@example.com")
            self.assertEqual(cfg.password, "demo-password")
            self.assertEqual(cfg.refresh_token, "rt_demo")
            self.assertEqual(cfg.transport, "browser")
            self.assertEqual(cfg.data_dir, tmp_path)
            self.assertEqual(cfg.chrome_path, "/usr/bin/chrome")

    def test_save_config_creates_parents_and_sets_0600(self):
        with tempfile.TemporaryDirectory() as tmp:
            nested_dir = Path(tmp) / "nested" / "data"
            cfg = ErnieConfig(
                api_key="sk_live_DEMO_KEY",
                account_number="A-DEMO0001",
                email="demo@example.com",
                refresh_token="rt_demo",
                password="never-save-this",
                transport="api",
                data_dir=nested_dir,
                chrome_path=None,
            )
            saved_path = save_config(cfg)
            self.assertTrue(saved_path.exists())
            mode = stat.S_IMODE(os.stat(saved_path).st_mode)
            self.assertEqual(mode, 0o600)

            raw_saved = json.loads(saved_path.read_text(encoding="utf-8"))
            self.assertNotIn("password", raw_saved)

            loaded = load_config(data_dir=nested_dir, env={})
            self.assertEqual(loaded.api_key, "sk_live_DEMO_KEY")
            self.assertEqual(loaded.account_number, "A-DEMO0001")
            self.assertEqual(loaded.email, "demo@example.com")
            self.assertEqual(loaded.refresh_token, "rt_demo")
            self.assertEqual(loaded.password, "")
            self.assertEqual(loaded.transport, "api")

    def test_profile_dir_and_browser_session_env_and_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            cfg_file = tmp_path / "config.json"
            cfg_file.write_text(
                json.dumps(
                    {
                        "profile_dir": str(tmp_path / "file-profile"),
                        "browser_channel": "chromium",
                        "browser_session": False,
                    }
                )
            )
            cfg_from_file = load_config(data_dir=tmp_path, env={})
            self.assertEqual(cfg_from_file.profile_dir, tmp_path / "file-profile")
            self.assertEqual(cfg_from_file.resolved_profile_dir, tmp_path / "file-profile")
            self.assertEqual(cfg_from_file.browser_channel, "chromium")
            self.assertFalse(cfg_from_file.browser_session)

            env = {
                "ERNIE_DATA_DIR": str(tmp_path),
                "ERNIE_PROFILE_DIR": str(tmp_path / "env-profile"),
                "ERNIE_BROWSER_CHANNEL": "msedge",
                "ERNIE_BROWSER_SESSION": "yes",
            }
            cfg_from_env = load_config(env=env)
            self.assertEqual(cfg_from_env.profile_dir, tmp_path / "env-profile")
            self.assertEqual(cfg_from_env.browser_channel, "msedge")
            self.assertTrue(cfg_from_env.browser_session)

    def test_save_config_serializes_profile_dir(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            custom_profile = tmp_path / "my-profile"
            cfg = ErnieConfig(
                data_dir=tmp_path,
                profile_dir=custom_profile,
                browser_channel="chrome",
                browser_session=True,
            )
            saved_path = save_config(cfg)
            raw = json.loads(saved_path.read_text(encoding="utf-8"))
            self.assertEqual(raw["profile_dir"], str(custom_profile))
            self.assertEqual(raw["browser_channel"], "chrome")
            self.assertTrue(raw["browser_session"])

    def test_eta_threshold_and_browser_timeout_env_and_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            cfg_file = tmp_path / "config.json"
            cfg_file.write_text(
                json.dumps(
                    {
                        "eta_threshold_seconds": 15.5,
                        "browser_timeout_ms": 35000,
                    }
                )
            )
            cfg_from_file = load_config(data_dir=tmp_path, env={})
            self.assertEqual(cfg_from_file.eta_threshold_seconds, 15.5)
            self.assertEqual(cfg_from_file.browser_timeout_ms, 35000)

            env = {
                "ERNIE_DATA_DIR": str(tmp_path),
                "ERNIE_ETA_THRESHOLD_SECONDS": "7.5",
                "ERNIE_BROWSER_TIMEOUT_MS": "12000",
            }
            cfg_from_env = load_config(env=env)
            self.assertEqual(cfg_from_env.eta_threshold_seconds, 7.5)
            self.assertEqual(cfg_from_env.browser_timeout_ms, 12000)

            saved_path = save_config(cfg_from_env)
            raw = json.loads(saved_path.read_text(encoding="utf-8"))
            self.assertEqual(raw["eta_threshold_seconds"], 7.5)
            self.assertEqual(raw["browser_timeout_ms"], 12000)

    def test_resolve_default_data_dir_precedence(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            env_dir = root / "env-data"
            arg_dir = root / "arg-data"
            cwd_dir = root / "cwd"
            cwd_data = cwd_dir / "data"
            pkg_root = root / "pkg"
            pkg_data = pkg_root / "data"

            cwd_data.mkdir(parents=True)
            pkg_data.mkdir(parents=True)

            # 1) ERNIE_DATA_DIR takes highest precedence
            self.assertEqual(
                resolve_default_data_dir(
                    data_dir=arg_dir,
                    env={"ERNIE_DATA_DIR": str(env_dir)},
                    cwd=cwd_dir,
                    package_root=pkg_root,
                ),
                env_dir,
            )

            # 2) Explicit data_dir takes precedence over cwd and package_root
            self.assertEqual(
                resolve_default_data_dir(
                    data_dir=arg_dir,
                    env={"ERNIE_DATA_DIR": ""},
                    cwd=cwd_dir,
                    package_root=pkg_root,
                ),
                arg_dir,
            )

            # 3) cwd/data with config.json or ernie.db takes precedence over package_root/data
            (pkg_data / "config.json").write_text("{}", encoding="utf-8")
            (cwd_data / "ernie.db").write_text("", encoding="utf-8")
            self.assertEqual(
                resolve_default_data_dir(
                    env={},
                    cwd=cwd_dir,
                    package_root=pkg_root,
                ),
                cwd_data,
            )

            # 4) package_root/data when cwd/data has neither config.json nor ernie.db
            (cwd_data / "ernie.db").unlink()
            self.assertEqual(
                resolve_default_data_dir(
                    env={},
                    cwd=cwd_dir,
                    package_root=pkg_root,
                ),
                pkg_data,
            )
            # Also check ernie.db and chrome-profile in package_root/data
            (pkg_data / "config.json").unlink()
            (pkg_data / "ernie.db").write_text("", encoding="utf-8")
            self.assertEqual(
                resolve_default_data_dir(env={}, cwd=cwd_dir, package_root=pkg_root),
                pkg_data,
            )
            (pkg_data / "ernie.db").unlink()
            (pkg_data / "chrome-profile").mkdir()
            self.assertEqual(
                resolve_default_data_dir(env={}, cwd=cwd_dir, package_root=pkg_root),
                pkg_data,
            )

            # 5) Fallback to cwd_data (or Path("./data") when cwd is None)
            (pkg_data / "chrome-profile").rmdir()
            self.assertEqual(
                resolve_default_data_dir(env={}, cwd=cwd_dir, package_root=pkg_root),
                cwd_data,
            )
            orig_cwd = Path.cwd()
            try:
                os.chdir(cwd_dir)
                self.assertEqual(
                    resolve_default_data_dir(env={}, cwd=None, package_root=pkg_root),
                    Path("./data"),
                )
            finally:
                os.chdir(orig_cwd)

    def test_api_base_url_and_meter_overrides_env_file_and_save(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            cfg_file = tmp_path / "config.json"
            cfg_file.write_text(
                json.dumps(
                    {
                        "api_base_url": "https://example.invalid/v1",
                        "electricity_mpan": "1000000000001",
                        "electricity_serial": "E-FILE-01",
                        "gas_mprn": "2000000001",
                        "gas_serial": "G-FILE-01",
                    }
                )
            )
            cfg_from_file = load_config(data_dir=tmp_path, env={})
            self.assertEqual(cfg_from_file.api_base_url, "https://example.invalid/v1")
            self.assertEqual(cfg_from_file.electricity_mpan, "1000000000001")
            self.assertEqual(cfg_from_file.electricity_serial, "E-FILE-01")
            self.assertEqual(cfg_from_file.gas_mprn, "2000000001")
            self.assertEqual(cfg_from_file.gas_serial, "G-FILE-01")

            env = {
                "ERNIE_DATA_DIR": str(tmp_path),
                "ERNIE_API_BASE_URL": "https://override.invalid/v1",
                "ERNIE_ELECTRICITY_MPAN": "1000000000002",
                "ERNIE_ELECTRICITY_SERIAL": "E-ENV-02",
                "ERNIE_GAS_MPRN": "2000000002",
                "ERNIE_GAS_SERIAL": "G-ENV-02",
            }
            cfg_from_env = load_config(env=env)
            self.assertEqual(cfg_from_env.api_base_url, "https://override.invalid/v1")
            self.assertEqual(cfg_from_env.electricity_mpan, "1000000000002")
            self.assertEqual(cfg_from_env.electricity_serial, "E-ENV-02")
            self.assertEqual(cfg_from_env.gas_mprn, "2000000002")
            self.assertEqual(cfg_from_env.gas_serial, "G-ENV-02")

            save_config(cfg_from_env)
            reloaded = load_config(data_dir=tmp_path, env={})
            self.assertEqual(reloaded.api_base_url, "https://override.invalid/v1")
            self.assertEqual(reloaded.electricity_mpan, "1000000000002")
            self.assertEqual(reloaded.electricity_serial, "E-ENV-02")
            self.assertEqual(reloaded.gas_mprn, "2000000002")
            self.assertEqual(reloaded.gas_serial, "G-ENV-02")


if __name__ == "__main__":
    unittest.main()
