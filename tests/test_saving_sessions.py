"""Unit and CLI tests for SavingSessionController and Dreo heater automation."""

from __future__ import annotations

import json
import unittest
from datetime import datetime, timezone
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from erniectrl.cli import main as cli_main
from erniectrl.models import (
    DreoHeater,
    MutationType,
    SavingSessionRunStatus,
    SavingSessionWindow,
)
from erniectrl.saving_sessions import SavingSessionController
from erniectrl.store import SQLiteStore
from erniectrl.transport.dreo_client import MockDreoTransport


class SavingSessionControllerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.store = SQLiteStore(":memory:")
        self.heaters = [
            DreoHeater(
                device_sn="DR-HSH004S-1",
                name="Living Room Dreo",
                power_on=True,
                mode="eco",
                target_temp_c=22,
                heat_level=2,
            ),
            DreoHeater(
                device_sn="DR-HSH004S-2",
                name="Bedroom Dreo",
                power_on=False,
                mode="power_heat",
                target_temp_c=19,
                heat_level=3,
            ),
        ]
        self.dreo = MockDreoTransport(self.heaters)
        self.opted_in_ids: list[str] = []
        self.window = SavingSessionWindow(
            session_id="SS-2026-12-22-1700",
            title="Saving Session 5-6 PM",
            start_at="2026-12-22T17:00:00+00:00",
            end_at="2026-12-22T18:00:00+00:00",
            is_opted_in=False,
            reward_points=800,
        )
        self.controller = SavingSessionController(
            store=self.store,
            dreo_transport=self.dreo,
            fetch_windows=lambda: [self.window],
            opt_in_callback=self._opt_in,
        )

    def tearDown(self) -> None:
        self.store.close()

    def _opt_in(self, session_id: str) -> dict:
        self.opted_in_ids.append(session_id)
        self.window.is_opted_in = True
        return {"session_id": session_id, "status": "opted_in"}

    def test_before_session_auto_opts_in_and_schedules_without_touching_heaters(self) -> None:
        now = datetime(2026, 12, 22, 16, 30, tzinfo=timezone.utc)
        result = self.controller.tick(now=now)

        self.assertEqual(self.opted_in_ids, ["SS-2026-12-22-1700"])
        self.assertTrue(self.dreo.get_heater("DR-HSH004S-1").power_on)
        self.assertFalse(self.dreo.get_heater("DR-HSH004S-2").power_on)

        run = self.store.get_saving_session_run("SS-2026-12-22-1700")
        self.assertIsNotNone(run)
        assert run is not None
        self.assertEqual(run.status, SavingSessionRunStatus.SCHEDULED)
        self.assertEqual(result["sessions_processed"], 1)

    def test_during_session_snapshots_and_turns_off_only_running_heaters_idempotently(self) -> None:
        now = datetime(2026, 12, 22, 17, 5, tzinfo=timezone.utc)
        res1 = self.controller.tick(now=now)

        self.assertEqual(self.opted_in_ids, ["SS-2026-12-22-1700"])
        self.assertFalse(self.dreo.get_heater("DR-HSH004S-1").power_on)
        self.assertFalse(self.dreo.get_heater("DR-HSH004S-2").power_on)
        shutoff_actions = [a for a in res1["actions"] if a["action"] == "shutoff"]
        self.assertEqual(len(shutoff_actions), 1)
        self.assertEqual(shutoff_actions[0]["turned_off"], ["DR-HSH004S-1"])

        run = self.store.get_saving_session_run("SS-2026-12-22-1700")
        assert run is not None
        self.assertEqual(run.status, SavingSessionRunStatus.ACTIVE)
        self.assertEqual(len(run.snapshots), 2)

        # Second tick during same window is idempotent
        res2 = self.controller.tick(now=datetime(2026, 12, 22, 17, 30, tzinfo=timezone.utc))
        self.assertEqual(res2["actions"], [])

        # Audit log recorded the heater shutoff
        audits = self.store.list_audit_log()
        self.assertTrue(any(a.mutation_type == MutationType.HEATER_CONTROL.value for a in audits))

    def test_after_session_restores_only_previously_on_heater(self) -> None:
        self.controller.tick(now=datetime(2026, 12, 22, 17, 5, tzinfo=timezone.utc))
        self.assertFalse(self.dreo.get_heater("DR-HSH004S-1").power_on)

        res = self.controller.tick(now=datetime(2026, 12, 22, 18, 1, tzinfo=timezone.utc))
        self.assertEqual(res["actions"][0]["action"], "restore")
        self.assertEqual(res["actions"][0]["restored"], ["DR-HSH004S-1"])

        h1 = self.dreo.get_heater("DR-HSH004S-1")
        h2 = self.dreo.get_heater("DR-HSH004S-2")
        self.assertTrue(h1.power_on)
        self.assertEqual(h1.mode, "eco")
        self.assertEqual(h1.target_temp_c, 22)
        self.assertFalse(h2.power_on)

        run = self.store.get_saving_session_run("SS-2026-12-22-1700")
        assert run is not None
        self.assertEqual(run.status, SavingSessionRunStatus.RESTORED)

    def test_manual_override_mid_session_skips_restore_for_that_heater(self) -> None:
        self.controller.tick(now=datetime(2026, 12, 22, 17, 5, tzinfo=timezone.utc))
        # User manually turns heater 1 back on to power_heat during the session
        self.dreo.restore_heater("DR-HSH004S-1", mode="power_heat", target_temp_c=25, heat_level=3)

        res = self.controller.tick(now=datetime(2026, 12, 22, 18, 1, tzinfo=timezone.utc))
        self.assertEqual(res["actions"][0]["action"], "restore")
        self.assertEqual(res["actions"][0]["restored"], [])
        self.assertEqual(res["actions"][0]["skipped_manual_override"], ["DR-HSH004S-1"])

        # User's manual setting is preserved
        h1 = self.dreo.get_heater("DR-HSH004S-1")
        self.assertEqual(h1.mode, "power_heat")
        self.assertEqual(h1.target_temp_c, 25)


class SavingSessionsCliTests(unittest.TestCase):
    def test_cli_dreo_configure_status_and_saving_sessions_run(self) -> None:
        with TemporaryDirectory() as tmpdir:
            buf = StringIO()
            with patch("sys.stdout", buf):
                code = cli_main(
                    [
                        "--data-dir",
                        tmpdir,
                        "--json",
                        "dreo",
                        "configure",
                        "--email",
                        "jeff@example.com",
                        "--region",
                        "EU",
                        "--transport",
                        "mock",
                    ]
                )
            self.assertEqual(code, 0)
            cfg_out = json.loads(buf.getvalue())
            data = cfg_out.get("data", cfg_out)
            self.assertEqual(data["dreo_email"], "jeff@example.com")
            self.assertEqual(data["dreo_transport"], "mock")

            buf2 = StringIO()
            with patch("sys.stdout", buf2):
                code2 = cli_main(["--data-dir", tmpdir, "--json", "dreo", "status"])
            self.assertEqual(code2, 0)
            heaters = json.loads(buf2.getvalue())
            heaters_data = heaters.get("data", heaters)
            self.assertEqual(len(heaters_data), 2)

            buf3 = StringIO()
            with patch("sys.stdout", buf3):
                code3 = cli_main(["--data-dir", tmpdir, "--json", "saving-sessions", "status"])
            self.assertEqual(code3, 0)
            status_out = json.loads(buf3.getvalue())
            status_data = status_out.get("data", status_out)
            self.assertIn("runs", status_data)


if __name__ == "__main__":
    unittest.main()
