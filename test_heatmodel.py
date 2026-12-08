"""Tests af opvarmningsmodellen med syntetiske data, hvor vi kender svaret."""

import unittest
from datetime import datetime, timedelta, timezone

import heatmodel as hm

TRUE_A, TRUE_B, TRUE_C = 2.0, 0.03, 0.04      # "sandt" hus


def synth(episodes):
    """Lav syntetiske Sensibo/vejr-data for en række opvarmningsforløb."""
    indoor, outdoor, ac = [], [], []
    t = datetime(2026, 11, 1, tzinfo=timezone.utc)
    for ude, start in episodes:
        ac.append({"tid_utc": t.strftime("%Y-%m-%dT%H:%M:%SZ"), "taendt": "1", "tilstand": "heat", "maal_temp": "22"})
        inde = start
        for minute in range(0, 20 * 60, 10):
            now = t + timedelta(minutes=minute)
            indoor.append({"tid_utc": now.strftime("%Y-%m-%dT%H:%M:%SZ"), "inde_temp": f"{inde:.3f}"})
            if minute % 60 == 0:
                outdoor.append({"tid_utc": now.strftime("%Y-%m-%dT%H:%M:%SZ"), "ude_temp": str(ude)})
            if inde < 22:
                inde += (TRUE_A + TRUE_B * ude - TRUE_C * (inde - ude)) / 6
        t += timedelta(hours=20)
        ac.append({"tid_utc": t.strftime("%Y-%m-%dT%H:%M:%SZ"), "taendt": "1", "tilstand": "heat", "maal_temp": "18"})
        t += timedelta(hours=4)
    return indoor, outdoor, ac


class TestHeatModel(unittest.TestCase):
    def test_finder_de_sande_parametre(self):
        samples = hm.heating_samples(*synth([(8, 12), (0, 10), (-6, 9), (4, 15)]))
        m = hm.fit(samples)
        self.assertIsNotNone(m)
        self.assertTrue(m.kind.startswith("fuld"))
        self.assertAlmostEqual(m.c, TRUE_C, delta=0.01)
        self.assertAlmostEqual(m.b, TRUE_B, delta=0.02)

    def test_enkel_model_ved_lille_spredning(self):
        m = hm.fit(hm.heating_samples(*synth([(5, 6), (6, 8)])))
        self.assertIsNotNone(m)
        self.assertTrue(m.kind.startswith("enkel"))

    def test_for_lidt_data(self):
        self.assertIsNone(hm.fit([(18, 5, 1.0)] * 3))

    def test_koldere_tager_laengere(self):
        m = hm.fit(hm.heating_samples(*synth([(8, 12), (0, 10), (-6, 9)])))
        self.assertGreater(m.hours_to_reach(18, 22, [-5]), m.hours_to_reach(18, 22, [10]))

    def test_ingen_opvarmning_naer_maal(self):
        # Timer hvor inde er tæt på måltemperaturen tæller ikke med
        samples = hm.heating_samples(*synth([(8, 21.5)]))
        self.assertEqual(samples, [])


if __name__ == "__main__":
    unittest.main()
