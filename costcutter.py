"""
CostCutter v.1 (skyggetilstand) - hvornår er det billigst at starte opvarmningen?

Regner PÅ en opvarmning, men STYRER INTET. Skriver en rapport til loggen.

Model (bevidst enkel og gennemsigtig):
  1. Opvarmningstid  T_heat  = målt tid fra koldt hus til 22 °C med boost (fra data/acstates.csv
     og data/indoor.csv: seneste forløb hvor pumpen blev sat til boost).
  2. Mens pumpen boost'er forbruger den  P_BOOST kW. Når 22 °C er nået og indtil ankomst
     holdes temperaturen med  P_HOLD kW.   (ANTAGELSER - erstattes af målt forbrug fra
     Eloverblik, når tokenet er på plads.)
  3. Pris pr. kWh = (spot + Andel-tillæg + nettarif C + elafgift) * moms.
  4. Sikkerhed: opvarmningen skal være færdig mindst MARGIN_H før ankomst, og vi regner
     med at kørslen (startet hver time af Google Apps Script) kan komme op til DELAY_H for sent.

Sammenligner "som i dag" (start 24 t før ankomst) med billigste lovlige starttidspunkt.
"""

from __future__ import annotations

import os
import csv
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

DATA = Path("data")
CPH = ZoneInfo("Europe/Copenhagen")
SURCHARGE = float(os.environ.get("SURCHARGE", "0.15"))        # kr/kWh, elselskabets tillæg (fra elregningen)
ELAFGIFT = 0.008          # kr/kWh ekskl. moms, 2026-2027 (nedsat)
ENERGINET = 0.115         # kr/kWh ekskl. moms: systemtarif 7,2 + transmission 4,3 øre (2026)
MOMS = 1.25
P_BOOST = 1.5             # kW el under boost  (MÅLT 1/12: 1,4-1,7 kW i 6,7 t, Eloverblik)
P_HOLD = 0.9              # kW el når 22 °C holdes (MÅLT: kun én time, 0,98 kWh) - opdateres med flere data
MARGIN_H = 2.0            # færdig så mange timer før ankomst
DELAY_H = 2.0             # luft til forsinkelse af kørslerne (Apps Script-takten er ca. 1 t)
BASELINE_LEAD_H = 24.0    # nuværende regel: start 24 t før ankomst


def _t(s: str) -> datetime:
    return datetime.strptime(s[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc)


def grid_tariff(local_dt: datetime) -> float:
    """Nettarif C (kr/kWh) for en lokal time, fra data/tariffs.csv."""
    day = local_dt.strftime("%Y-%m-%d")
    with (DATA / "tariffs.csv").open(newline="") as f:
        for r in csv.DictReader(f):
            if r["gyldig_fra"] <= day and (not r["gyldig_til"] or day < r["gyldig_til"]):
                return float(r[f"time{local_dt.hour + 1}"])
    raise KeyError(f"ingen nettarif for {day}")


def hourly_prices() -> dict[datetime, float]:
    """Samlet pris pr. UTC-time i kr/kWh inkl. moms: (spot + tillæg + nettarif + afgift) * moms."""
    acc = defaultdict(list)
    with (DATA / "prices.csv").open(newline="") as f:
        for r in csv.DictReader(f):
            t = _t(r["tid_utc"])
            acc[t.replace(minute=0, second=0)].append(float(r["spotpris_dkk_kwh"]))
    out = {}
    for h, v in acc.items():
        try:
            tariff = grid_tariff(h.astimezone(CPH))
        except (KeyError, FileNotFoundError):
            continue
        out[h] = (sum(v) / len(v) + SURCHARGE + tariff + ELAFGIFT + ENERGINET) * MOMS
    return out


def measured_heating_hours(min_start_temp: float = 21.0) -> tuple[float, float] | None:
    """Seneste boost-forløb: (timer fra start til 22 °C, starttemperatur)."""
    ac = [(_t(r["tid_utc"]), r["taendt"] == "1", float(r["maal_temp"] or 0))
          for r in csv.DictReader((DATA / "acstates.csv").open(newline=""))]
    ind = [(_t(r["tid_utc"]), float(r["inde_temp"]))
           for r in csv.DictReader((DATA / "indoor.csv").open(newline="")) if r.get("inde_temp")]
    best = None
    for t0, on, target in ac:
        if on and target >= 24:                      # boost startet
            after = [(t, v) for t, v in ind if t >= t0]
            if not after:
                continue
            start_temp = after[0][1]
            if start_temp >= min_start_temp:
                continue
            reached = next((t for t, v in after if v >= 22.0), None)
            if reached:
                best = ((reached - t0).total_seconds() / 3600, start_temp)
    return best


def cost(prices: dict[datetime, float], start: datetime, arrival: datetime, t_heat: float) -> float:
    """Pris (kr) for boost i t_heat timer fra start og hold af 22 °C indtil ankomst."""
    total, t = 0.0, start
    step = timedelta(minutes=10)
    while t < arrival:
        hour = t.replace(minute=0, second=0)
        if hour not in prices:
            raise KeyError(hour)
        kw = P_BOOST if (t - start).total_seconds() / 3600 < t_heat else P_HOLD
        total += kw * prices[hour] * (10 / 60)
        t += step
    return total


def best_start(prices, arrival: datetime, t_heat: float):
    """Prøv alle starttidspunkter (hvert kvarter) og returnér (billigste, baseline, alle)."""
    latest = arrival - timedelta(hours=t_heat + MARGIN_H + DELAY_H)
    earliest = arrival - timedelta(hours=BASELINE_LEAD_H)
    options, t = [], earliest
    while t <= latest:
        try:
            options.append((cost(prices, t, arrival, t_heat), t))
        except KeyError:
            break
        t += timedelta(minutes=15)
    if not options:
        return None
    baseline = cost(prices, earliest, arrival, t_heat)
    return min(options), baseline, options


def heat_hours_needed(temp_now: float | None, measured: tuple[float, float] | None) -> float:
    """Forventet opvarmningstid fra nuværende temperatur til 22 °C (skaleret efter målt forløb)."""
    t_meas, t0 = measured
    deficit = max(22.0 - (temp_now if temp_now is not None else 18.0), 5.0)    # mindst 5 K (plateau nær 21 °C)
    return min(max(t_meas * deficit / max(22.0 - t0, 1.0), 5.0), 12.0)


def plan_start(arrival: datetime, temp_now: float | None) -> tuple[datetime, str, float, float] | None:
    """Billigste lovlige starttidspunkt for opvarmning før ankomst, eller None hvis data mangler."""
    m = measured_heating_hours()
    if not m:
        return None
    prices = hourly_prices()
    t_heat = heat_hours_needed(temp_now, m)
    res = best_start(prices, arrival.astimezone(timezone.utc), t_heat)
    if not res:
        return None
    (c_best, start), c_base, _ = res
    return start, (f"CostCutter: opvarmning {t_heat:.1f} t, start {local(start)} "
                   f"({c_best:.0f} kr mod {c_base:.0f} kr ved start 24 t før)"), c_best, c_base


STOP_RATIO = 1.5          # sluk grundvarmen når timeprisen er over 1,5 x gennemsnittet
RESUME_RATIO = 1.25       # tænd igen når prisen er under 1,25 x gennemsnittet (hysterese)
STOP_MIN_TEMP = 17.0      # sluk kun hvis huset er mindst så varmt
RESUME_TEMP = 16.5        # tænd altid igen under denne temperatur
AVG_DAYS = 14


PEAK_START_MIN_TEMP = 17.0   # spidslast-stop: sluk kun hvis huset er mindst så varmt
PEAK_FLOOR = 16.0            # ... og tænd igen under denne temperatur (resten af spidslastperioden)


def is_peak(local_dt: datetime) -> bool:
    """Spidslast = timer hvor nettariffen er mindst 80 % af dagens højeste og mindst 2 x dagens laveste.
    Læses fra tarifdata (ændrer sig med sæson), ikke hardkodet til 17-21."""
    day = local_dt.replace(hour=0, minute=0, second=0, microsecond=0)
    t = [grid_tariff(day + timedelta(hours=h)) for h in range(24)]
    here = grid_tariff(local_dt)
    return here >= 0.8 * max(t) and max(t) >= 2 * min(t)


def peak_stop(now: datetime, temp: float | None, st: dict) -> tuple[bool, str]:
    """Spidslast-stop: sluk grundvarmen i dyre nettarif-timer. st["peak"] = {stopped, aborted_hour}."""
    ps = st.setdefault("peak", {})
    try:
        peak = is_peak(now.astimezone(CPH))
    except (KeyError, FileNotFoundError):
        peak = False
    hour = now.astimezone(CPH).strftime("%Y-%m-%dT%H")
    if not peak or temp is None:
        ps["stopped"] = False
        ps.pop("aborted", None)
        return False, ""
    if ps.get("aborted") == now.astimezone(CPH).strftime("%Y-%m-%d"):
        return False, ""
    if ps.get("stopped"):
        if temp < PEAK_FLOOR:
            ps["stopped"], ps["aborted"] = False, now.astimezone(CPH).strftime("%Y-%m-%d")
            return False, f"spidslast, men huset er nede på {temp:.1f} °C - tændt igen"
        return True, "spidslast (dyr nettarif)"
    if temp >= PEAK_START_MIN_TEMP:
        ps["stopped"] = True
        return True, "spidslast (dyr nettarif)"
    return False, ""


def price_stop(now: datetime, temp: float | None, st: dict) -> tuple[bool, str]:
    """Skal grundvarmen være slukket nu (spidslast eller høj elpris)? Opdaterer st.
    Returnerer (sluk, begrundelse). Kaldes kun når der ikke er booking på vej."""
    stop, why = peak_stop(now, temp, st)
    if stop:
        st["stopped"] = False            # spidslast-stop overtager; prisstoppets egen tilstand nulstilles
        return True, why
    if why:
        return False, why
    prices = hourly_prices()
    hour = now.astimezone(timezone.utc).replace(minute=0, second=0, microsecond=0)
    window = [v for h, v in prices.items() if now - timedelta(days=AVG_DAYS) <= h < now]
    if hour not in prices or len(window) < 24 or temp is None:
        st["stopped"] = False
        return False, "ingen prisgrundlag"
    avg, p = sum(window) / len(window), prices[hour]
    ratio = p / avg
    if ratio < RESUME_RATIO:
        st["blocked"] = False                                    # prisen er normal igen
    if st.get("stopped"):
        if temp < RESUME_TEMP:
            st["stopped"], st["blocked"] = False, True           # for koldt - tænd og bliv tændt til prisen er normal
            return False, f"huset er nede på {temp:.1f} °C - tændt igen"
        if ratio < RESUME_RATIO:
            st["stopped"] = False
            return False, f"prisen er faldet til {p:.2f} kr/kWh ({ratio:.1f} x gns.)"
        return True, f"pris {p:.2f} kr/kWh = {ratio:.1f} x gns. {avg:.2f}"
    if ratio >= STOP_RATIO and temp >= STOP_MIN_TEMP and not st.get("blocked"):
        st["stopped"] = True
        return True, f"pris {p:.2f} kr/kWh = {ratio:.1f} x gns. {avg:.2f}"
    return False, ""


def local(t: datetime) -> str:
    return t.astimezone(CPH).strftime("%a %d/%m %H:%M")


def report() -> None:
    m = measured_heating_hours()
    if not m:
        print("CostCutter: ingen målt boost-opvarmning fra koldt hus endnu.")
        return
    t_heat, start_temp = m
    prices = hourly_prices()
    print(f"CostCutter (skygge) - målt opvarmning: {t_heat:.1f} timer fra {start_temp:.1f} til 22 °C")
    print(f"Antagelser: boost {P_BOOST} kW, hold {P_HOLD} kW, tillæg {SURCHARGE * 100:.2f} øre/kWh, "
          f"margin {MARGIN_H:g} t + forsinkelse {DELAY_H:g} t. Priser inkl. nettarif C, elafgift og moms.")
    last_hour = max(prices)
    # Ankomster at vurdere i hindsight: kvarterer 15:00 hver dag hvor priserne dækker hele vinduet
    day = (last_hour - timedelta(days=1)).astimezone(CPH).replace(hour=15, minute=0).astimezone(timezone.utc)
    shown = 0
    while shown < 3 and day > last_hour - timedelta(days=6):
        res = best_start(prices, day, t_heat)
        if res:
            (c_best, s_best), c_base, options = res
            c_late = options[-1][0]                      # senest tilladte start (kortest hold)
            timing = c_base - c_late                     # besparelse ved blot at starte senere
            price = c_late - c_best                      # ekstra besparelse ved at vælge billige timer
            print(f"  Hypotetisk ankomst {local(day)}: nu {c_base:5.1f} kr | billigste start {local(s_best)} {c_best:5.1f} kr "
                  f"| besparelse {c_base - c_best:4.1f} kr, heraf {timing:4.1f} kr ved at starte senere "
                  f"og {price:4.1f} kr ved at vælge billige timer")
            shown += 1
        day -= timedelta(days=1)


if __name__ == "__main__":
    report()
