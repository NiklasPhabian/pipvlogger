import asyncio
import unittest
from unittest import mock

from energy_meter import KasaEnergyMeter


class KasaEnergyMeterTests(unittest.TestCase):
    def setUp(self):
        self.meter = KasaEnergyMeter(host="192.0.2.1", username="u", password="p")

    def test_get_power_or_none_returns_power(self):
        with mock.patch.object(self.meter, "get_power", mock.AsyncMock(return_value=42.0)):
            self.assertEqual(asyncio.run(self.meter.get_power_or_none()), 42.0)

    def test_get_power_or_none_returns_none_when_device_unsupported(self):
        error = Exception("Unsupported device 192.0.2.1 of type SMART.KASAPLUG with encrypt_type TPAP")
        with mock.patch.object(self.meter, "get_power", mock.AsyncMock(side_effect=error)):
            with self.assertLogs("energy_meter", level="WARNING"):
                self.assertIsNone(asyncio.run(self.meter.get_power_or_none()))


if __name__ == "__main__":
    unittest.main()
