"""
CostCutter - elpriser.

Henter day-ahead spotpriser for DK2 fra Energinets Energi Data Service
(gratis, ingen nøgle) og gemmer dem i data/prices.csv. Morgendagens priser
offentliggøres ca. kl. 13. Siden oktober 2025 er prisen pr. kvarter; vi gemmer
både kvarterpriser og bruger timegennemsnit i beregningerne.

  data/prices.csv   tid_utc, spotpris_dkk_kwh   (uden moms, afgifter og tariffer)
"""

from __future__ import annotations

import json
import sys
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

from collect import merge_csv, norm_time

DATA = Path("data")
PRICE_AREA = "DK2"
API = "https://api.energidataservice.dk/dataset/"


def fetch(dataset: str, time_field: str, price_field: str, start: str, end: str) -> list[list]:
    params = urllib.parse.urlencode({
        "start": start, "end": end,
        "filter": json.dumps({"PriceArea": [PRICE_AREA]}),
        "sort": f"{time_field} asc", "limit": 2000,
    })
    with urllib.request.urlopen(f"{API}{dataset}?{params}", timeout=30) as resp:
        records = json.loads(resp.read())["records"]
    rows = []
    for r in records:
        if r.get(price_field) is not None:
            rows.append([norm_time(r[time_field]), round(r[price_field] / 1000, 5)])   # kr/MWh → kr/kWh
    return rows


def collect_prices() -> int:
    today = datetime.now(timezone.utc).date()
    start, end = (today - timedelta(days=3)).isoformat(), (today + timedelta(days=2)).isoformat()
    try:
        rows = fetch("DayAheadPrices", "TimeUTC", "DayAheadPriceDKK", start, end)
    except Exception as err:            # ældre datasæt som reserve
        print(f"  DayAheadPrices fejlede ({err}) - prøver Elspotprices")
        rows = fetch("Elspotprices", "HourUTC", "SpotPriceDKK", start, end)
    if rows:
        print(f"  priser fra {rows[0][0]} til {rows[-1][0]} ({len(rows)} rækker)")
    return merge_csv(DATA / "prices.csv", ["tid_utc", "spotpris_dkk_kwh"], rows)


if __name__ == "__main__":
    DATA.mkdir(exist_ok=True)
    try:
        print(f"Elpriser: {collect_prices()} nye rækker")
    except Exception as err:
        print(f"Elpriser fejlede: {type(err).__name__}: {err}")
    sys.exit(0)
