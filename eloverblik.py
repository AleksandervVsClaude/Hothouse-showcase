"""
CostCutter - rigtigt forbrug fra Eloverblik (Energinets datahub).

Bruger ELOVERBLIK_TOKEN (refresh-token, GitHub-secret) til at hente et kortvarigt
adgangstoken og derefter timeforbrug for de seneste dage. Gemmer KUN timeværdier i
data/consumption.csv (tid_utc, kwh) - aldrig token eller målepunkts-id.
"""

from __future__ import annotations

import json
import os
import sys
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

from collect import merge_csv

DATA = Path("data")
BASE = "https://api.eloverblik.dk/customerapi/api"
DAYS = 14
CITY = os.environ.get("ELOVERBLIK_CITY", "")    # kun sommerhusets målepunkt gemmes


def call(path: str, token: str, body: dict | None = None) -> dict:
    req = urllib.request.Request(
        f"{BASE}/{path}", headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        data=json.dumps(body).encode() if body is not None else None,
        method="POST" if body is not None else "GET")
    with urllib.request.urlopen(req, timeout=60) as resp:
        return json.loads(resp.read())


def parse(doc: dict) -> list[list]:
    rows = []
    for res in doc.get("result", []):
        for ts in res.get("MyEnergyData_MarketDocument", {}).get("TimeSeries", []):
            for per in ts.get("Period", []):
                start = datetime.strptime(per["timeInterval"]["start"][:16], "%Y-%m-%dT%H:%M").replace(tzinfo=timezone.utc)
                step = timedelta(hours=1) if per.get("resolution") == "PT1H" else timedelta(minutes=15)
                for p in per.get("Point", []):
                    t = start + step * (int(p["position"]) - 1)
                    rows.append([t.strftime("%Y-%m-%dT%H:%M:%S"), float(p["out_Quantity.quantity"])])
    return rows


def collect() -> int:
    refresh = os.environ.get("ELOVERBLIK_TOKEN", "").strip()
    if not refresh:
        print("Eloverblik: ELOVERBLIK_TOKEN mangler - springer over")
        return 0
    access = call("token", refresh)["result"]
    points = call("meteringpoints/meteringpoints?includeAll=true", access)["result"]
    ids = [p["meteringPointId"] for p in points if p.get("typeOfMP") == "E17" and p.get("cityName") == CITY]
    print(f"  {len(points)} målepunkter, {len(ids)} matcher by '{CITY}'")
    if not ids:
        print("Eloverblik: sommerhusets målepunkt ikke fundet")
        return 0
    end = datetime.now(timezone.utc).date()
    start = end - timedelta(days=DAYS)
    doc = call(f"meterdata/gettimeseries/{start}/{end}/Hour", access, {"meteringPoints": {"meteringPoint": ids}})
    rows = parse(doc)
    if rows:
        print(f"  forbrug fra {rows[0][0]} til {rows[-1][0]} ({len(rows)} rækker, sum {sum(r[1] for r in rows):.1f} kWh)")
    return merge_csv(DATA / "consumption.csv", ["tid_utc", "kwh"], rows)


if __name__ == "__main__":
    DATA.mkdir(exist_ok=True)
    try:
        print(f"Eloverblik: {collect()} nye rækker")
    except Exception as err:
        print(f"Eloverblik fejlede: {type(err).__name__}: {err}")
    sys.exit(0)
