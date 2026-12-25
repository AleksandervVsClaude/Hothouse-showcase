"""
Tests af beslutningslogikken med falske bookinger.
Rører hverken Sensibo eller kalenderen. Kør: python -m unittest -v
"""

import unittest
from datetime import datetime, timedelta

import hothouse as h

TZ = h.TZ

ICAL = """BEGIN:VCALENDAR
BEGIN:VEVENT
DTSTART;VALUE=DATE:20260418
DTEND;VALUE=DATE:20260503
SUMMARY:Udlejet HUS1
END:VEVENT
BEGIN:VEVENT
DTSTART:20261220T140000Z
DTEND:20261227T090000Z
SUMMARY:Jul
END:VEVENT
BEGIN:VEVENT
DTSTART;VALUE=DATE:20260601
DTEND;VALUE=DATE:20260608
STATUS:CANCELLED
SUMMARY:Aflyst
END:VEVENT
END:VCALENDAR
"""


def at(s: str) -> datetime:
    return datetime.strptime(s, "%Y-%m-%d %H:%M").replace(tzinfo=TZ)


class TestIcal(unittest.TestCase):
    def setUp(self):
        self.b = h.parse_ical(ICAL)

    def test_antal_og_aflyst_ignoreres(self):
        self.assertEqual(len(self.b), 2)

    def test_heldags_booking_som_feriepartner_mail(self):
        # Mail: "perioden 18-04-2026 - 02-05-2026" → heldagsbegivenhed 18/4 til og med 2/5
        b = self.b[0]
        self.assertEqual(b.arrival, at("2026-04-18 15:00"))
        self.assertEqual(b.departure, at("2026-05-02 10:00"))
        self.assertEqual(b.preheat_start, at("2026-04-17 15:00"))

    def test_heldags_paa_en_enkelt_dag(self):
        b = h.parse_ical("BEGIN:VEVENT\nDTSTART;VALUE=DATE:20261127\n"
                         "DTEND;VALUE=DATE:20261128\nSUMMARY:TEST\nEND:VEVENT")[0]
        self.assertEqual(b.arrival, at("2026-11-27 15:00"))
        self.assertEqual(b.departure, at("2026-11-28 10:00"))

    def test_log_begivenheder_ignoreres(self):
        b = h.parse_ical("BEGIN:VEVENT\nDTSTART:20261128T080000Z\nDTEND:20261128T120000Z\n"
                         "SUMMARY:Hothouse-log: Boost 25 °C\nEND:VEVENT")
        self.assertEqual(b, [])

    def test_heldags_uden_dtend(self):
        b = h.parse_ical("BEGIN:VEVENT\nDTSTART;VALUE=DATE:20270408\nSUMMARY:X\nEND:VEVENT")[0]
        self.assertEqual(b.departure, at("2027-04-09 10:00"))

    def test_booking_med_klokkeslaet(self):
        b = self.b[1]
        self.assertEqual(b.arrival, at("2026-12-20 15:00"))  # 14:00 UTC = 15:00 dansk vintertid


class TestDecide(unittest.TestCase):
    def setUp(self):
        self.b = h.parse_ical(ICAL)

    def test_tomt_hus(self):
        d = h.decide(at("2026-04-10 12:00"), self.b)
        self.assertEqual((d.phase, d.target), ("tomt", h.BASE_TEMP))

    def test_lige_foer_opvarmning(self):
        self.assertEqual(h.decide(at("2026-04-17 14:59"), self.b).phase, "tomt")

    def test_opvarmning_starter_24_timer_foer(self):
        d = h.decide(at("2026-04-17 15:00"), self.b)
        self.assertEqual((d.phase, d.target), ("opvarmning", 22))

    def test_udlejet(self):
        self.assertEqual(h.decide(at("2026-04-25 03:00"), self.b).phase, "udlejet")

    def test_efter_afrejse(self):
        self.assertEqual(h.decide(at("2026-05-02 10:00"), self.b).phase, "tomt")


class TestSluk(unittest.TestCase):
    ICS = ("BEGIN:VEVENT\nDTSTART:20261130T110000Z\nDTEND:20261201T130000Z\n"
           "SUMMARY:Hothouse-sluk: isoleringstest\nEND:VEVENT\n"
           "BEGIN:VEVENT\nDTSTART:20261202T140000Z\nDTEND:20261202T150000Z\nSUMMARY:TEST\nEND:VEVENT")

    def test_sluk_periode(self):
        b = h.parse_ical(self.ICS)
        self.assertEqual(h.decide(at("2026-11-30 18:00"), b).phase, "slukket")

    def test_booking_gaar_forud_for_sluk(self):
        b = h.parse_ical(self.ICS)
        # opvarmning til 2/12 kl. 15 starter 1/12 kl. 15 - mens sluk stadig gælder til 14
        self.assertEqual(h.decide(at("2026-12-01 13:30"), b).phase, "slukket")
        self.assertEqual(h.decide(at("2026-12-01 15:30"), b).phase, "opvarmning")

    def test_efter_sluk(self):
        b = h.parse_ical(self.ICS)
        self.assertEqual(h.decide(at("2026-12-01 14:30"), b).phase, "tomt")


class TestBoost(unittest.TestCase):
    def setUp(self):
        self.b = h.parse_ical(ICAL)

    def test_boost_under_opvarmning(self):
        d = h.decide(at("2026-04-17 20:00"), self.b)
        self.assertEqual(h.setpoint(d, 19.0), h.BOOST_TEMP)

    def test_ingen_boost_naar_varmt(self):
        d = h.decide(at("2026-04-17 20:00"), self.b)
        self.assertEqual(h.setpoint(d, 22.1), 22)

    def test_ingen_boost_efter_maal_naaet(self):
        d = h.decide(at("2026-04-17 20:00"), self.b)
        self.assertEqual(h.setpoint(d, 21.5, reached=True), 22)

    def test_ingen_boost_med_lejere(self):
        d = h.decide(at("2026-04-20 20:00"), self.b)
        self.assertEqual(h.setpoint(d, 19.0), 22)

    def test_ingen_boost_tomt_hus(self):
        d = h.decide(at("2026-04-10 12:00"), self.b)
        self.assertEqual(h.setpoint(d, 15.0), h.BASE_TEMP)


class TestAlerts(unittest.TestCase):
    def setUp(self):
        self.b = h.parse_ical(ICAL)

    def keys(self, now, temp, temp_start):
        d = h.decide(now, self.b)
        return [k.split(":")[0] for k, _ in h.check_alerts(now, d, temp, temp_start, now)]

    def test_alt_ok(self):
        self.assertEqual(self.keys(at("2026-04-17 21:00"), 19.5, 17.0), [])

    def test_temperaturen_stiger_ikke(self):
        self.assertIn("slowheat", self.keys(at("2026-04-17 21:00"), 17.3, 17.0))

    def test_ikke_varmt_ved_ankomst(self):
        self.assertIn("notready", self.keys(at("2026-04-18 12:30"), 19.0, 17.0))

    def test_varmt_ved_ankomst(self):
        self.assertNotIn("notready", self.keys(at("2026-04-18 12:30"), 21.8, 17.0))

    def test_frost(self):
        self.assertIn("frost", self.keys(at("2026-04-10 12:00"), 9.1, None))

    def test_sensibo_offline(self):
        now = at("2026-04-10 12:00")
        d = h.decide(now, self.b)
        keys = [k.split(":")[0] for k, _ in h.check_alerts(now, d, 18.0, None, now - timedelta(hours=5))]
        self.assertIn("stale", keys)

    def test_udlejet_kun_forbindelsesadvarsel(self):
        now = at("2026-04-25 03:00")                      # midt i en udlejning
        d = h.decide(now, self.b)
        self.assertEqual(d.phase, "udlejet")
        # kold og ingen frost-/opvarmningsadvarsler - kun tabt forbindelse
        self.assertEqual([k for k, _ in h.check_alerts(now, d, 10.0, None, now)], [])
        keys = [k.split(":")[0] for k, _ in h.check_alerts(now, d, 10.0, None, now - timedelta(hours=5))]
        self.assertEqual(keys, ["stale"])


class OutboxTest(unittest.TestCase):
    def test_advarsel_gemmes_i_outbox_naar_mail_fejler(self):
        import tempfile, json, pathlib
        with tempfile.TemporaryDirectory() as d:
            old_dir, old_ob, old_send = h.DATA_DIR, h.OUTBOX, h.send_mail
            h.DATA_DIR, h.OUTBOX = pathlib.Path(d), pathlib.Path(d) / "outbox.json"
            h.send_mail = lambda *a, **k: False
            h.UNDELIVERED = False
            try:
                st = {"alerts_sent": {}}
                h.alert_once(st, "stale:2026-12-07", "Sensibo offline", False)
                items = json.loads(h.OUTBOX.read_text())
                self.assertEqual(len(items), 1)
                self.assertFalse(h.UNDELIVERED)
                h.alert_once(st, "stale:2026-12-07", "Sensibo offline", False)   # kun én gang
                self.assertEqual(len(json.loads(h.OUTBOX.read_text())), 1)
            finally:
                h.DATA_DIR, h.OUTBOX, h.send_mail = old_dir, old_ob, old_send


if __name__ == "__main__":
    unittest.main()
