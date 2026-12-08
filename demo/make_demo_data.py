"""
Genererer SYNTETISKE demodata (opdigtet hus, opdigtede priser) og tegner graferne i docs/.

  python demo/make_demo_data.py

Intet her stammer fra et rigtigt hus. Formålet er kun at vise hvordan graferne ser ud.
"""

from __future__ import annotations

import csv
import json
import math
import random
import shutil
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

UTC = timezone.utc
START = datetime(2026, 12, 31, 23, 0, tzinfo=UTC)        # 1. januar 2027 kl. 00:00 dansk tid
NOW = datetime(2027, 1, 21, 12, 0, tzinfo=UTC)
ARRIVAL = datetime(2027, 1, 10, 14, 0, tzinfo=UTC)       # lejere ankommer
DEPARTURE = datetime(2027, 1, 15, 9, 0, tzinfo=UTC)
BOOST_START = ARRIVAL - timedelta(hours=8)
PRICE_STOPS = [(datetime(2027, 1, 4, 16, 0, tzinfo=UTC), 9), (datetime(2027, 1, 18, 7, 0, tzinfo=UTC), 7),
               (datetime(2027, 1, 19, 16, 0, tzinfo=UTC), 6)]
rnd = random.Random(7)


def iso(t, secs=True):
    return t.strftime("%Y-%m-%dT%H:%M:%SZ" if secs else "%Y-%m-%dT%H:%M:%S")


def outdoor(t):
    return 1.5 + 2.5 * math.sin((t.hour - 9) / 24 * 2 * math.pi) + 2 * math.sin(t.timetuple().tm_yday / 3.5)


def spot(t):
    h = (t + timedelta(hours=1)).hour
    base = 0.7 if h < 6 else 1.3 if h < 17 else 2.4 if h < 21 else 1.4
    spike = 3.0 if any(a <= t < a + timedelta(hours=d) for a, d in PRICE_STOPS) else 0.0
    return round(base + spike + 0.4 * math.sin(t.timetuple().tm_yday) + rnd.uniform(-.1, .1), 3)


def pump_state(t):
    """(tændt, indstilling) - lejerne styrer selv pumpen under udlejning."""
    if ARRIVAL <= t < DEPARTURE:
        return True, 22
    if BOOST_START <= t < ARRIVAL:
        return True, 25
    if any(a <= t < a + timedelta(hours=d) for a, d in PRICE_STOPS):
        return False, 18
    return True, 18


def main() -> None:
    work = Path(tempfile.mkdtemp())
    data = work / "data"
    data.mkdir()
    t, T, rows_in, rows_out, ac, kwh = START, 17.0, [], [], [], {}
    prev = None
    while t < NOW:
        on, target = pump_state(t)
        out = outdoor(t)
        heat = 0.0
        if on and T < target + 1.5 * (1 if target < 25 else 0.2):
            heat = min(2.4, 1.1 * (target + 1.5 - T))
        T += 0.25 * (-0.04 * (T - out) + 0.22 + heat)               # 15-minters trin
        duty = heat / 2.4
        if (on, target) != prev:
            ac.append([iso(t), int(on), "heat", target, "UserAPI"])
            prev = (on, target)
        if t.minute == 0:
            rows_out.append([iso(t), round(out, 1)])
        rows_in.append([iso(t), round(T + rnd.uniform(-.05, .05), 1), round(50 + rnd.uniform(-2, 2), 1)])
        h = t.replace(minute=0, second=0)
        kwh[h] = kwh.get(h, 0) + 0.25 * ((0.55 + 1.2 * duty if on else 0.05) + 0.03)
        t += timedelta(minutes=15)

    def write(name, header, rows):
        with (data / name).open("w", newline="") as f:
            w = csv.writer(f)
            w.writerow(header)
            w.writerows(rows)

    write("indoor.csv", ["tid_utc", "inde_temp", "luftfugtighed"], rows_in)
    write("outdoor.csv", ["tid_utc", "ude_temp"], rows_out)
    write("acstates.csv", ["tid_utc", "taendt", "tilstand", "maal_temp", "aarsag"], ac)
    write("consumption.csv", ["tid_utc", "kwh"], [[iso(h, False), round(v, 2)] for h, v in kwh.items() if h < NOW - timedelta(days=2)])
    prices, h = [], START - timedelta(days=15)
    while h < NOW + timedelta(hours=12):
        prices.append([iso(h), spot(h)])
        h += timedelta(hours=1)
    write("prices.csv", ["tid_utc", "spotpris_dkk_kwh"], prices)
    tariff = [0.15] * 6 + [0.45] * 11 + [1.30] * 4 + [0.45] * 3                 # opdigtet, 3 niveauer
    write("tariffs.csv", ["gyldig_fra", "gyldig_til", "note"] + [f"time{i}" for i in range(1, 25)],
          [["2026-10-01", "2027-04-01", "Nettarif C"] + tariff])
    (data / "state.json").write_text(json.dumps({
        "alerts_sent": {}, "plan": {},
        "plan_info": {ARRIVAL.astimezone().isoformat(): {"kr_plan": 24.0, "kr_24t": 41.0}},
        "pricestop": {"stopped": False, "first": PRICE_STOPS[0][0].isoformat()}}))

    import os
    os.chdir(work)
    import chart, cooling, savings
    chart.DATA = cooling.DATA = savings.DATA = Path("data")
    out = ROOT / "docs"
    out.mkdir(exist_ok=True)
    mark = lambda svg: svg.replace("Sommerhuset januar 2027", "DEMO med syntetiske data: sommerhus januar 2027")
    (out / "demo-chart.svg").write_text(mark(chart.render(2027, 1, NOW)), encoding="utf-8")
    (out / "demo-cooling.svg").write_text(cooling.render(NOW), encoding="utf-8")
    days, actual, stop, timing, months = savings.compute(NOW)
    (out / "demo-savings.svg").write_text(savings.render(days, actual, stop, timing, months), encoding="utf-8")
    shutil.rmtree(work)
    print("Demografer gemt i docs/")


if __name__ == "__main__":
    main()
