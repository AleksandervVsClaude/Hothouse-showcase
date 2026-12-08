"""
Hothouse v2 - dataindsamling.

Sensibo gemmer kun ca. 7 dages historik, så dette script henter og gemmer
data løbende i repository'et (data/), så vi bygger et langt datagrundlag op:

  data/indoor.csv    tid (UTC), indetemperatur, luftfugtighed   (fra Sensibo, ~ hvert 5.-10. min)
  data/outdoor.csv   tid (UTC), udetemperatur                   (fra Open-Meteo, hver time)
  data/acstates.csv  tid (UTC), tændt, tilstand, måltemperatur  (ændringer af varmepumpen)

Eksisterende rækker bevares; nye tilføjes uden dubletter. Kan køres så tit man vil.
"""

from __future__ import annotations

import csv
import gzip
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

DEVICE_ID = os.environ.get("SENSIBO_DEVICE_ID", "")
# Husets omtrentlige position (bruges kun til vejrdata). Ret hvis nødvendigt.
LATITUDE = float(os.environ.get("LATITUDE", "55.0"))
LONGITUDE = float(os.environ.get("LONGITUDE", "12.0"))

DATA = Path("data")
SENSIBO = "https://home.sensibo.com/api/v2"


def get_json(url: str) -> dict:
    req = urllib.request.Request(url, headers={"Accept-Encoding": "gzip"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        raw = resp.read()
        if resp.headers.get("Content-Encoding") == "gzip":
            raw = gzip.decompress(raw)
        return json.loads(raw)


def norm_time(t: str) -> str:
    """Ensret tidsstempler til 'YYYY-MM-DDTHH:MM:SSZ' (UTC)."""
    t = t.replace("+00:00", "Z")
    if not t.endswith("Z"):
        t += "Z"
    if len(t) == 17:            # 'YYYY-MM-DDTHH:MMZ'
        t = t[:-1] + ":00Z"
    return t[:19] + "Z"


def merge_csv(path: Path, header: list[str], rows: list[list]) -> int:
    """Flet nye rækker ind i en CSV (nøgle = første kolonne). Returnér antal nye."""
    existing: dict[str, list] = {}
    if path.exists():
        with path.open(newline="") as f:
            r = csv.reader(f)
            next(r, None)
            for row in r:
                if row:
                    existing[row[0]] = row
    before = len(existing)
    for row in rows:
        existing.setdefault(str(row[0]), [str(x) for x in row])
    with path.open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(header)
        for key in sorted(existing):
            w.writerow(existing[key])
    return len(existing) - before


def collect_indoor(api_key: str) -> int:
    # Uden Sensibo Plus giver API'et måske kun adgang til kortere historik - prøv faldende
    last_err = None
    for days in (7, 2, 1):
        try:
            data = get_json(f"{SENSIBO}/pods/{DEVICE_ID}/historicalMeasurements?days={days}&apiKey={api_key}")
            print(f"  historik: {days} dag(e) tilgængelig")
            break
        except urllib.error.HTTPError as err:
            last_err = err
            print(f"  historik {days} dag(e): HTTP {err.code}")
    else:
        # Sidste udvej: gem den aktuelle måling, så vi bygger historikken op selv
        pod = get_json(f"{SENSIBO}/pods/{DEVICE_ID}?fields=measurements&apiKey={api_key}")["result"]
        m = pod.get("measurements") or {}
        t = (m.get("time") or {}).get("time")
        if not t:
            raise last_err
        return merge_csv(DATA / "indoor.csv", ["tid_utc", "inde_temp", "luftfugtighed"],
                         [[norm_time(t), m.get("temperature"), m.get("humidity", "")]])
    res = data.get("result", {})
    temps = {norm_time(p["time"]): p["value"] for p in res.get("temperature", [])}
    hums = {norm_time(p["time"]): p["value"] for p in res.get("humidity", [])}
    rows = [[t, temps[t], hums.get(t, "")] for t in temps]
    return merge_csv(DATA / "indoor.csv", ["tid_utc", "inde_temp", "luftfugtighed"], rows)


def collect_acstates(api_key: str) -> int:
    data = get_json(f"{SENSIBO}/pods/{DEVICE_ID}/acStates?limit=40&apiKey={api_key}")
    rows = []
    for entry in data.get("result", []):
        if entry.get("status", "Success").lower() != "success":
            continue
        t = (entry.get("time") or {}).get("time") or entry.get("time")
        ac = entry.get("acState") or {}
        if not isinstance(t, str):
            continue
        reason = entry.get("reason", "")
        rows.append([norm_time(t), int(bool(ac.get("on"))), ac.get("mode", ""), ac.get("targetTemperature", ""), reason])
        print(f"  {norm_time(t)}  on={ac.get('on')}  {ac.get('mode')} {ac.get('targetTemperature')}  årsag={reason or '?'}"
              f"  ændret={entry.get('changedProperties', '')}")
    return merge_csv(DATA / "acstates.csv", ["tid_utc", "taendt", "tilstand", "maal_temp", "aarsag"], rows)


def collect_outdoor() -> int:
    url = ("https://api.open-meteo.com/v1/forecast"
           f"?latitude={LATITUDE}&longitude={LONGITUDE}"
           "&hourly=temperature_2m&past_days=7&forecast_days=1&timezone=UTC")
    data = get_json(url)
    hourly = data["hourly"]
    from datetime import datetime, timezone
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M")
    rows = [[norm_time(t), v] for t, v in zip(hourly["time"], hourly["temperature_2m"])
            if v is not None and t <= now]          # kun målte timer, ikke prognose
    return merge_csv(DATA / "outdoor.csv", ["tid_utc", "ude_temp"], rows)


def main() -> int:
    api_key = os.environ.get("SENSIBO_API_KEY", "").strip()
    DATA.mkdir(exist_ok=True)
    ok = True
    for name, fn in [("indetemperatur", lambda: collect_indoor(api_key)),
                     ("varmepumpe-ændringer", lambda: collect_acstates(api_key)),
                     ("udetemperatur", collect_outdoor)]:
        try:
            print(f"Dataindsamling {name}: {fn()} nye rækker")
        except Exception as err:          # indsamling må aldrig stoppe varmestyringen
            print(f"Dataindsamling {name} fejlede: {type(err).__name__}: {err}")
            ok = False
    return 0 if ok else 0


if __name__ == "__main__":
    sys.exit(main())
