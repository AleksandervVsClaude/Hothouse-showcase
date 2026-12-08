"""
CostCutter - nettarif (dit netselskab) fra Energinets DatahubPricelist.

Gemmer de gældende tarifper (D03 = nettarif) som timepriser i data/tariffs.csv:
  gyldig_fra, gyldig_til, note, time1..time24 (kr/kWh, DANSK lokal time 1-24, ekskl. moms)
Vi gemmer alle nuværende og kommende rækker, så sommer/vinter-tarif og prisændringer kan slås op.
"""

from __future__ import annotations

import os
import csv
import json
import sys
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

DATA = Path("data")
OWNER = os.environ.get("GRID_OWNER", "")             # netselskabets navn i Energi Data Service
API = "https://api.energidataservice.dk/dataset/DatahubPricelist?"


def fetch() -> list[dict]:
    since = (datetime.now(timezone.utc) - timedelta(days=1)).strftime("%Y-%m-%d")
    q = urllib.parse.urlencode({
        "filter": json.dumps({"ChargeOwner": [OWNER], "ChargeType": ["D03"], "Note": ["Nettarif C"]}),
        "sort": "ValidFrom desc", "limit": 12})
    with urllib.request.urlopen(API + q, timeout=30) as r:
        recs = json.loads(r.read())["records"]
    return [x for x in recs if x.get("Note", "").startswith("Nettarif C") and (not x.get("ValidTo") or x["ValidTo"][:10] >= since)]


def collect() -> int:
    f = DATA / "tariffs.csv"
    if f.exists() and datetime.now().timestamp() - f.stat().st_mtime < 20 * 3600:
        print("  tarifferne er hentet inden for 20 timer - springer over")
        return 0
    recs = fetch()
    for x in recs:
        print(f"  {x.get('Note')} {x['ValidFrom'][:10]} -> {(x.get('ValidTo') or 'åben')[:10]} "
              f"{[round(x.get(f'Price{i}') or 0, 3) for i in (1, 6, 12, 17, 18, 21, 22)]}")
    cols = ["gyldig_fra", "gyldig_til", "note"] + [f"time{i}" for i in range(1, 25)]
    with (DATA / "tariffs.csv").open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(cols)
        for x in recs:
            w.writerow([x["ValidFrom"][:10], (x.get("ValidTo") or "")[:10], x.get("Note", "")] +
                       [x.get(f"Price{i}") if x.get(f"Price{i}") is not None else "" for i in range(1, 25)])
    return len(recs)


if __name__ == "__main__":
    DATA.mkdir(exist_ok=True)
    try:
        print(f"Nettarif: {collect()} rækker")
    except Exception as err:
        print(f"Nettarif fejlede: {type(err).__name__}: {err}")
    sys.exit(0)
