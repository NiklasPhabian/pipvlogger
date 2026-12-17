import asyncio
from collections import defaultdict
from datetime import timedelta
import importlib.util
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest import mock

from requests.exceptions import Timeout

from database import SQLiteDatabase, SQLiteTable


class HaslachShellyTests(unittest.TestCase):
    def test_polls_both_plugs_and_drives_both_blowers_from_compressor(self):
        pump_host = "192.0.2.166"
        blower_host = "192.0.2.168"
        fan_relay = mock.Mock()
        fan_relay.read_relay_state.side_effect = [False, True, OSError("no relay feedback"), True]
        sensor = mock.Mock()
        for read in (
            "read_active_power", "read_total_active_power", "read_active_power_l1",
            "read_active_power_l2", "read_active_power_l3", "read_temperature",
            "read_humidity", "read_t1", "read_t2", "read_relay2_elpatron", "get_temp",
        ):
            getattr(sensor, read).return_value = None
        # The compressor demand deliberately differs from the reported relay state.
        sensor.read_relay1_kompressor.side_effect = [
            True, False, True, OSError("no compressor feedback"),
        ]
        devices = SimpleNamespace(
            SHT20=mock.Mock(return_value=sensor),
            SDM230=mock.Mock(return_value=sensor),
            Finder7M38_8_400=mock.Mock(return_value=sensor),
            SDM72DM_V2=mock.Mock(return_value=sensor),
            FHS280=mock.Mock(return_value=sensor),
            WaveshareESP32S3Relay1CH=mock.Mock(return_value=fan_relay),
        )
        hardware = {
            "display": SimpleNamespace(Display=mock.Mock(return_value=None)),
            "energy_meter": SimpleNamespace(EcoTracker=mock.Mock(
                return_value=SimpleNamespace(get_power=mock.AsyncMock(return_value=100.0)),
            )),
            "relay": SimpleNamespace(Relay=mock.Mock()),
            "plotter": SimpleNamespace(Plotter=mock.Mock()),
            "temperature_sensor": SimpleNamespace(TemperatureSensor=mock.Mock(return_value=sensor)),
            "modbus": SimpleNamespace(devices=devices, transport=SimpleNamespace(
                ModbusController=mock.Mock(),
            )),
        }
        hardware.update({
            "modbus.devices": devices,
            "modbus.transport": hardware["modbus"].transport,
        })
        pump_samples = iter([Timeout("pump offline"), {"apower": 7.5}, {"apower": 8.0}, {"apower": 8.5}])
        blower_samples = iter([{"apower": 13.5}, {"apower": 0.0}, {}, {"apower": 0.0}])
        writes = []

        def shelly_rpc(url, *, params, timeout):
            host, method = url.removeprefix("http://").split("/rpc/")
            if method == "Switch.Set":
                writes.append((host, params["on"]))
                return mock.Mock()
            self.assertEqual(method, "Switch.GetStatus")
            self.assertIn(host, (pump_host, blower_host))
            payload = next(pump_samples if host == pump_host else blower_samples)
            if isinstance(payload, Exception):
                raise payload
            return mock.Mock(**{"json.return_value": payload})

        with TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "haslach.db"
            with SQLiteDatabase(db_path) as db:
                table = SQLiteTable(db, "main", ["power_mains"])
                table.create_if_not_exists()
                table.insert_row({"timestamp": "2000-01-01", "power_mains": 42.0})

            config = defaultdict(lambda: defaultdict(lambda: "0"), {
                "controller": {
                    "hp_nominal_power_min": "450", "hp_nominal_power_max": "550",
                    "el_nominal_power": "1000", "safety_margin": "100", "min_hp_off_seconds": "300",
                },
                "sqlite": {"db_path": db_path, "table_name": "main"},
                "shelly_haslach": {"circulation_pump_host": pump_host, "blower_host": blower_host},
            })
            path = Path(__file__).resolve().parents[1] / "main_haslach.py"
            spec = importlib.util.spec_from_file_location("main_haslach_test", path)
            runtime = importlib.util.module_from_spec(spec)
            runtime_config = mock.MagicMock(config=config)
            runtime_config.__getitem__.side_effect = config.__getitem__
            with mock.patch.dict(sys.modules, hardware), mock.patch(
                "config.Config", return_value=runtime_config,
            ):
                spec.loader.exec_module(runtime)

            with mock.patch("shelly_plug_m_gen3.requests.get", side_effect=shelly_rpc), \
                    mock.patch.object(runtime, "HTMLWriter"), \
                    mock.patch.object(runtime, "LOG_INTERVAL", timedelta(0)), \
                    mock.patch.object(runtime.asyncio, "sleep", side_effect=[
                        None, None, None, asyncio.CancelledError,
                    ]), \
                    self.assertRaises(asyncio.CancelledError):
                asyncio.run(runtime.main())

            with SQLiteDatabase(db_path) as db:
                table = SQLiteTable(db, "main", runtime.columns)
                table.create_if_not_exists(add_missing_columns=True)
                rows = db.conn.execute("""
                    SELECT power_mains, power_circulation_pump, power_blower, fan_relay_state
                    FROM main ORDER BY timestamp
                """).fetchall()
            self.assertEqual(rows, [
                (42.0, None, None, None),
                (100.0, None, 13.5, 0),
                (100.0, 7.5, 0.0, 1),
                (100.0, 8.0, None, None),
                (100.0, 8.5, 0.0, 1),
            ])
        expected_states = [True, False, True, False]
        self.assertEqual(fan_relay.set_relay.call_args_list, [mock.call(state) for state in expected_states])
        self.assertEqual(writes, [(blower_host, state) for state in expected_states])
