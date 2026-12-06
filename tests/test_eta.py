import io
import json
import os
import stat
import tempfile
import unittest
from pathlib import Path

from erniectrl.config import ErnieConfig
from erniectrl.eta import (
    DEFAULT_ETA_THRESHOLD_SECONDS,
    DEFAULT_OPERATION_ESTIMATES,
    ProgressReporter,
    TimingStore,
    estimate_operation,
)


class TestTimingStore(unittest.TestCase):
    def test_record_and_median_seconds_and_permissions(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            store = TimingStore(tmp_path, max_samples=3)
            self.assertIsNone(store.median_seconds("sync:all:api"))

            store.record("sync:all:api", 10000)
            store.record("sync:all:api", 14000)
            store.record("sync:all:api", 20000)
            self.assertAlmostEqual(store.median_seconds("sync:all:api"), 14.0)

            # Rolling window of max_samples=3: [14000, 20000, 26000] -> median 20.0
            store.record("sync:all:api", 26000)
            self.assertAlmostEqual(store.median_seconds("sync:all:api"), 20.0)

            timing_file = tmp_path / "timing.json"
            self.assertTrue(timing_file.exists())
            mode = stat.S_IMODE(os.stat(timing_file).st_mode)
            self.assertEqual(mode, 0o600)

            # Reload from disk
            reloaded = TimingStore(tmp_path, max_samples=3)
            self.assertAlmostEqual(reloaded.median_seconds("sync:all:api"), 20.0)


class TestEstimateOperation(unittest.TestCase):
    def test_defaults_and_threshold_announcement(self):
        self.assertEqual(DEFAULT_ETA_THRESHOLD_SECONDS, 10.0)
        self.assertIn(("sync:all", "api"), DEFAULT_OPERATION_ESTIMATES)
        self.assertIn(("sync:all", "browser"), DEFAULT_OPERATION_ESTIMATES)
        self.assertIn(("browser-login", "browser"), DEFAULT_OPERATION_ESTIMATES)

        api_cfg = ErnieConfig(transport="api", api_key="sk_test", eta_threshold_seconds=10.0)
        res_fast = estimate_operation("bills", config=api_cfg)
        self.assertEqual(res_fast["operation"], "bills")
        self.assertLessEqual(res_fast["estimated_seconds"], 10.0)
        self.assertFalse(res_fast["should_announce"])
        self.assertEqual(res_fast["eta_text"], "")
        self.assertEqual(res_fast["source"], "default")

        res_slow = estimate_operation("sync", config=api_cfg, scope="all")
        self.assertEqual(res_slow["estimated_seconds"], 14)
        self.assertTrue(res_slow["should_announce"])
        self.assertEqual(res_slow["eta_text"], "It'll take me about 14 seconds.")
        self.assertEqual(res_slow["source"], "default")
        self.assertEqual(
            res_slow["recommended_stages"],
            ["account", "bills", "usage", "tariffs", "perks"],
        )

    def test_cached_local_read_is_fast(self):
        browser_cfg = ErnieConfig(transport="browser", browser_session=True)
        res_cached = estimate_operation("bills", config=browser_cfg, has_cached_data=True)
        self.assertEqual(res_cached["estimated_seconds"], 1)
        self.assertFalse(res_cached["should_announce"])
        self.assertEqual(res_cached["eta_text"], "")

    def test_calibrated_store_overrides_default(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = TimingStore(Path(tmp))
            store.record("sync:all:api", 18000)
            cfg = ErnieConfig(transport="api", api_key="sk_test", eta_threshold_seconds=10.0)
            res = estimate_operation("sync", config=cfg, scope="all", store=store)
            self.assertEqual(res["estimated_seconds"], 18)
            self.assertTrue(res["should_announce"])
            self.assertEqual(res["eta_text"], "It'll take me about 18 seconds.")
            self.assertEqual(res["source"], "calibrated")

    def test_browser_login_estimate(self):
        cfg = ErnieConfig(transport="auto")
        res = estimate_operation("browser-login", config=cfg)
        self.assertEqual(res["estimated_seconds"], 60)
        self.assertTrue(res["should_announce"])
        self.assertEqual(res["eta_text"], "It'll take me about 60 seconds.")


class TestProgressReporter(unittest.TestCase):
    def test_disabled_emits_nothing(self):
        buf = io.StringIO()
        reporter = ProgressReporter(enabled=False, stream=buf)
        reporter.emit("account", 1, 5, "Fetching account")
        self.assertEqual(buf.getvalue(), "")

    def test_enabled_emits_ndjson(self):
        buf = io.StringIO()
        reporter = ProgressReporter(enabled=True, stream=buf)
        reporter.emit("bills", 2, 5, "Fetching bills", elapsed_ms=420)
        line = buf.getvalue().strip()
        payload = json.loads(line)
        self.assertEqual(payload["event"], "progress")
        self.assertEqual(payload["stage"], "bills")
        self.assertEqual(payload["step"], 2)
        self.assertEqual(payload["total"], 5)
        self.assertEqual(payload["message"], "Fetching bills")
        self.assertEqual(payload["elapsed_ms"], 420)


if __name__ == "__main__":
    unittest.main()
