"""Tests for Dreo transport, config fields, and Saving Session SQLite persistence."""

from __future__ import annotations

import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import MagicMock, patch

from erniectrl.config import ErnieConfig, load_config, save_config
from erniectrl.models import (
    AuthError,
    DreoHeater,
    HeaterSnapshot,
    SavingSessionRun,
    SavingSessionRunStatus,
    TransportError,
)
from erniectrl.store import SQLiteStore
from erniectrl.transport.dreo_client import DreoCloudTransport, MockDreoTransport


class MockDreoTransportTests(unittest.TestCase):
    def test_lists_two_default_atom_one_s_heaters(self) -> None:
        transport = MockDreoTransport()
        heaters = transport.list_heaters()
        self.assertEqual(len(heaters), 2)
        self.assertTrue(all(h.model == "DR-HSH004S" for h in heaters))

    def test_turn_off_and_restore_heater_state(self) -> None:
        transport = MockDreoTransport()
        heaters = transport.list_heaters()
        first = heaters[0]
        self.assertTrue(first.power_on)

        updated = transport.set_heater_power(first.device_sn, power_on=False)
        self.assertFalse(updated.power_on)

        restored = transport.restore_heater(
            first.device_sn,
            mode="eco",
            target_temp_c=22,
            heat_level=2,
        )
        self.assertTrue(restored.power_on)
        self.assertEqual(restored.mode, "eco")
        self.assertEqual(restored.target_temp_c, 22)


class DreoCloudTransportTests(unittest.TestCase):
    def test_eu_region_base_url(self) -> None:
        client = DreoCloudTransport(email="user@example.com", password="secret", region="EU")
        self.assertEqual(client.base_url, "https://app-api-eu.dreo-tech.com")

    def test_login_and_list_heaters_parses_dr_hsh004s(self) -> None:
        login_resp = MagicMock()
        login_resp.read.return_value = json.dumps(
            {"code": 0, "data": {"access_token": "tok_eu_123"}}
        ).encode("utf-8")
        login_resp.__enter__.return_value = login_resp

        devices_resp = MagicMock()
        devices_resp.read.return_value = json.dumps(
            {
                "code": 0,
                "data": {
                    "list": [
                        {
                            "sn": "DREO-001",
                            "deviceName": "Living Room Heater",
                            "model": "DR-HSH004S",
                            "controlsConf": {},
                            "status": {
                                "poweron": True,
                                "mode": "eco",
                                "ecolevel": 21,
                                "htalevel": 2,
                                "connected": True,
                            },
                        },
                        {
                            "sn": "DREO-FAN-99",
                            "deviceName": "Bedroom Fan",
                            "model": "DR-HTF001S",
                            "status": {"poweron": False, "connected": True},
                        },
                    ]
                },
            }
        ).encode("utf-8")
        devices_resp.__enter__.return_value = devices_resp

        with patch("urllib.request.urlopen", side_effect=[login_resp, devices_resp]):
            client = DreoCloudTransport(email="user@example.com", password="secret", region="EU")
            heaters = client.list_heaters()

        self.assertEqual(len(heaters), 1)
        self.assertEqual(heaters[0].device_sn, "DREO-001")
        self.assertEqual(heaters[0].model, "DR-HSH004S")
        self.assertTrue(heaters[0].power_on)
        self.assertEqual(heaters[0].target_temp_c, 21)

    def test_login_failure_raises_auth_error(self) -> None:
        fail_resp = MagicMock()
        fail_resp.read.return_value = json.dumps(
            {"code": 401, "msg": "Invalid credentials"}
        ).encode("utf-8")
        fail_resp.__enter__.return_value = fail_resp

        with patch("urllib.request.urlopen", return_value=fail_resp):
            client = DreoCloudTransport(email="user@example.com", password="bad", region="EU")
            with self.assertRaises(AuthError):
                client.list_heaters()


class SavingSessionStoreTests(unittest.TestCase):
    def test_upsert_and_get_saving_session_run(self) -> None:
        store = SQLiteStore(":memory:")
        snap = HeaterSnapshot(
            device_sn="DREO-001",
            name="Living Room Heater",
            power_on=True,
            mode="eco",
            target_temp_c=21,
            heat_level=2,
            captured_at="2026-12-22T17:00:00+00:00",
        )
        run = SavingSessionRun(
            session_id="SS-2026-12-22",
            start_at="2026-12-22T17:00:00+00:00",
            end_at="2026-12-22T18:00:00+00:00",
            status=SavingSessionRunStatus.ACTIVE,
            snapshots=[snap],
            notes="Turned off 1 heater",
        )
        store.upsert_saving_session_run(run)

        loaded = store.get_saving_session_run("SS-2026-12-22")
        self.assertIsNotNone(loaded)
        assert loaded is not None
        self.assertEqual(loaded.status, SavingSessionRunStatus.ACTIVE)
        self.assertEqual(len(loaded.snapshots), 1)
        self.assertEqual(loaded.snapshots[0].device_sn, "DREO-001")
        self.assertEqual(loaded.snapshots[0].target_temp_c, 21)
        store.close()


class DreoConfigTests(unittest.TestCase):
    def test_dreo_config_roundtrip_and_env_override(self) -> None:
        with TemporaryDirectory() as tmpdir:
            cfg = ErnieConfig(
                data_dir=Path(tmpdir),
                dreo_email="me@example.com",
                dreo_region="EU",
                dreo_transport="mock",
            )
            save_config(cfg)
            loaded = load_config(data_dir=tmpdir, env={"ERNIE_DREO_PASSWORD": "pw123"})
            self.assertEqual(loaded.dreo_email, "me@example.com")
            self.assertEqual(loaded.dreo_password, "pw123")
            self.assertEqual(loaded.dreo_region, "EU")
            self.assertEqual(loaded.dreo_transport, "mock")


if __name__ == "__main__":
    unittest.main()
