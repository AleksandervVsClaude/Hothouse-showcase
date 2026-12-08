import unittest
import eloverblik as e

DOC = {"result": [{"MyEnergyData_MarketDocument": {"TimeSeries": [{"Period": [{
    "resolution": "PT1H", "timeInterval": {"start": "2026-11-30T23:00:00Z", "end": "2026-12-01T01:00:00Z"},
    "Point": [{"position": "1", "out_Quantity.quantity": "0.5"}, {"position": "2", "out_Quantity.quantity": "1.25"}]}]}]}}]}


class ParseTest(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(e.parse(DOC), [["2026-11-30T23:00:00", 0.5], ["2026-12-01T00:00:00", 1.25]])


if __name__ == "__main__":
    unittest.main()
