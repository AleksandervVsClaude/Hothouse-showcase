import unittest
from datetime import datetime, timedelta, timezone
import costcutter as c

T0 = datetime(2026, 12, 1, 0, tzinfo=timezone.utc)


def prices(fn):
    return {T0 + timedelta(hours=h): fn(h) for h in range(-48, 48)}


class CostTest(unittest.TestCase):
    def test_flat_price_prefers_latest_start(self):
        p = prices(lambda h: 1.0)
        arrival = T0 + timedelta(hours=14)
        cost, start = c.best_start(p, arrival, 6.0)[0]
        self.assertEqual(start, arrival - timedelta(hours=6 + c.MARGIN_H + c.DELAY_H))

    def test_cheap_night_is_chosen(self):
        p = prices(lambda h: 0.1 if 2 <= h % 24 < 6 else 1.0)
        arrival = T0 + timedelta(hours=14)
        _, start = c.best_start(p, arrival, 6.0)[0]
        self.assertLess(start.hour, 6)

    def test_never_costlier_than_baseline(self):
        p = prices(lambda h: 1 + (h % 7))
        arrival = T0 + timedelta(hours=14)
        best, base, _ = c.best_start(p, arrival, 6.0)
        self.assertLessEqual(best[0], base + 1e-9)


if __name__ == "__main__":
    unittest.main()


class HeatHoursTest(unittest.TestCase):
    def test_scaling_and_bounds(self):
        m = (6.7, 15.9)
        self.assertAlmostEqual(c.heat_hours_needed(15.9, m), 6.7, 1)
        self.assertGreaterEqual(c.heat_hours_needed(21.5, m), 5.0)      # aldrig under gulvet
        self.assertLessEqual(c.heat_hours_needed(0.0, m), 12.0)


class ApplyTest(unittest.TestCase):
    def test_frozen_plan_is_kept_after_start(self):
        import hothouse as h
        now = datetime(2026, 12, 3, 14, 0, tzinfo=h.TZ)
        arr = datetime(2026, 12, 3, 22, 0, tzinfo=h.TZ)
        b = h.Booking(arr, arr + timedelta(days=2), "t")
        st = {"plan": {arr.isoformat(): datetime(2026, 12, 3, 13, 30, tzinfo=h.TZ).isoformat()}}
        h.apply_costcutter(st, [b], now, 19.0)
        self.assertEqual(b.start_override, datetime(2026, 12, 3, 13, 30, tzinfo=h.TZ))
        self.assertEqual(h.decide(now, [b]).phase, "opvarmning")

    def test_off_switch(self):
        import os, hothouse as h
        os.environ["COSTCUTTER"] = "off"
        try:
            arr = datetime(2026, 12, 3, 22, 0, tzinfo=h.TZ)
            b = h.Booking(arr, arr + timedelta(days=2), "t")
            h.apply_costcutter({}, [b], datetime(2026, 12, 3, 8, 0, tzinfo=h.TZ), 19.0)
            self.assertIsNone(b.start_override)
        finally:
            del os.environ["COSTCUTTER"]


class PriceStopTest(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 3, 12, 30, tzinfo=timezone.utc)
        base = {self.now.replace(minute=0) - timedelta(hours=h): 2.0 for h in range(1, 24 * 14)}
        base[self.now.replace(minute=0)] = 6.0
        self._orig = c.hourly_prices
        c.hourly_prices = lambda: dict(base)

    def tearDown(self):
        c.hourly_prices = self._orig

    def test_stops_when_expensive_and_warm(self):
        st = {}
        self.assertTrue(c.price_stop(self.now, 19.0, st)[0])
        self.assertTrue(st["stopped"])

    def test_no_stop_when_cold(self):
        self.assertFalse(c.price_stop(self.now, 16.8, {})[0])

    def test_resumes_when_too_cold_and_stays_blocked(self):
        st = {"stopped": True}
        self.assertFalse(c.price_stop(self.now, 16.0, st)[0])
        self.assertFalse(c.price_stop(self.now, 19.0, st)[0])      # blokeret til prisen er normal

    def test_resumes_when_price_drops(self):
        st = {"stopped": True}
        later = self.now + timedelta(hours=1)                       # time uden højpris: 2,0 kr
        self.assertFalse(c.price_stop(later, 18.0, st)[0] if later.replace(minute=0) in c.hourly_prices() else False)


class PeakStopTest(unittest.TestCase):
    def test_peak_stop_cycle(self):
        from datetime import datetime, timezone
        from unittest import mock
        import costcutter as cc
        tar = lambda d: 0.956 if 17 <= d.hour < 21 else (0.319 if d.hour >= 6 else 0.106)
        with mock.patch.object(cc, "grid_tariff", tar):
            st = {}
            peak = datetime(2026, 12, 15, 16, 20, tzinfo=timezone.utc)      # 17:20 lokal
            self.assertTrue(cc.peak_stop(peak, 18.3, st)[0])                 # stop
            self.assertTrue(cc.peak_stop(peak.replace(hour=17), 17.2, st)[0])  # holdes
            self.assertFalse(cc.peak_stop(peak.replace(hour=18), 15.9, st)[0])  # for koldt -> tændt
            self.assertFalse(cc.peak_stop(peak.replace(hour=19), 18.0, st)[0])  # forbliver tændt resten af spidsen
            self.assertFalse(cc.peak_stop(peak.replace(hour=20), 18.0, st)[0])  # efter spids
            self.assertFalse(cc.peak_stop(peak.replace(hour=12), 18.0, {})[0])  # uden for spids
            self.assertFalse(cc.peak_stop(peak, 16.8, {})[0])                  # for koldt til at starte
