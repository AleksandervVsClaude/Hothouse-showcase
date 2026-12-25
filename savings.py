"""
CostCutter - besparelsesrapport (data/savings.json + data/savings.svg).

Faktisk pris:  Eloverblik-timeforbrug x samlet timepris (spot + tillæg + net + afgift) x moms.
Besparelser (ESTIMATER - der findes ikke et ægte "uden optimering"-forbrug at måle):
  - timing:   for hver booking: pris ved start 24 t før minus pris ved den valgte start (modellen, gemt ved planlægning)
  - spidslast: som prisstop, men for timer i nettarifspidsen (cc.is_peak) - pumpen slukket pga. spidslast-stop
  - prisstop: for hver time pumpen var slukket efter første prisstop:
              P_STANDBY kW x (timepris - 14-dages-gennemsnit)   [genopvarmning købes til gennemsnitsprisen]
"""

from __future__ import annotations

import csv
import json
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

import costcutter as cc

DATA = Path("data")
P_STANDBY = 0.6          # kW grundvarme ved 18 °C (målt 29-30/11, Eloverblik)
DAYS = 30
W, H = 900, 340
L, R_, T, B = 52, 20, 44, 40


def _read(name):
    p = DATA / name
    return list(csv.DictReader(p.open(newline=""))) if p.exists() else []


def day_of(t: datetime) -> str:
    return t.astimezone(cc.CPH).strftime("%Y-%m-%d")


def compute(now=None):
    now = now or datetime.now(timezone.utc)
    prices = cc.hourly_prices()
    window = list(prices.values())
    avg = sum(window) / len(window) if window else 0.0
    actual, stop, timing, peak = defaultdict(float), defaultdict(float), defaultdict(float), defaultdict(float)
    for r in _read("consumption.csv"):
        t = cc._t(r["tid_utc"])
        if t in prices:
            actual[day_of(t)] += float(r["kwh"]) * prices[t]
    state = json.loads((DATA / "state.json").read_text()) if (DATA / "state.json").exists() else {}
    first = (state.get("pricestop") or {}).get("first")
    if first:
        t0 = datetime.fromisoformat(first).astimezone(timezone.utc)
        ac = [(cc._t(r["tid_utc"]), r["taendt"] == "1") for r in _read("acstates.csv")]
        for i, (t, on) in enumerate(ac):
            if on or t < t0:
                continue
            end = ac[i + 1][0] if i + 1 < len(ac) else now
            h = t.replace(minute=0, second=0)
            while h < end:
                ov = (min(end, h + timedelta(hours=1)) - max(t, h)).total_seconds() / 3600
                if h in prices and ov > 0:
                    try:
                        in_peak = cc.is_peak(h.astimezone(cc.CPH))
                    except (KeyError, FileNotFoundError):
                        in_peak = False
                    (peak if in_peak else stop)[day_of(h)] += P_STANDBY * ov * (prices[h] - avg)
                h += timedelta(hours=1)
    for key, info in (state.get("plan_info") or {}).items():
        arr = datetime.fromisoformat(key)
        if arr <= now:
            timing[day_of(arr)] += info["kr_24t"] - info["kr_plan"]
    days = sorted(set(actual) | set(stop) | set(timing) | set(peak))
    months = defaultdict(lambda: {"faktisk": 0.0, "timing": 0.0, "prisstop": 0.0, "spidslast": 0.0})
    for d in days:
        m = months[d[:7]]
        m["faktisk"] += actual[d]; m["timing"] += timing[d]; m["prisstop"] += stop[d]; m["spidslast"] += peak[d]
    return days, actual, stop, timing, peak, {k: {a: round(b, 1) for a, b in v.items()} for k, v in months.items()}


STYLE = """<style>
  .bg{fill:#fff}.ax{fill:#6b6b6b}.ink{fill:#1f1f1f}.grid{stroke:#e6e6e6}.a{fill:#257de0}.s{fill:#f47230}
  @media (prefers-color-scheme: dark){.bg{fill:#191919}.ax{fill:#a3a3a3}.ink{fill:#ededed}.grid{stroke:#333}.a{fill:#338ced}.s{fill:#e76624}}
</style>"""


def render(days, actual, stop, timing, peak, months) -> str:
    days = days[-DAYS:]
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" font-family="system-ui,sans-serif" font-size="12">',
           STYLE, f'<rect class="bg" width="{W}" height="{H}" rx="8"/>',
           '<text class="ink" x="24" y="24" font-size="14" font-weight="600">Elpris pr. dag: faktisk og estimeret besparelse (kr inkl. moms)</text>']
    if not days:
        out += ['<text class="ax" x="24" y="64">Ingen data endnu.</text></svg>']
        return "\n".join(out)
    top = max(actual[d] + max(stop[d], 0) + max(timing[d], 0) + max(peak[d], 0) for d in days) or 1
    top = (int(top / 10) + 1) * 10
    pw, ph = W - L - R_, H - T - B
    y = lambda v: T + ph * (1 - v / top)
    for v in range(0, top + 1, max(10, top // 5 // 10 * 10 or 10)):
        out.append(f'<line class="grid" x1="{L}" x2="{W - R_}" y1="{y(v):.1f}" y2="{y(v):.1f}"/>'
                   f'<text class="ax" x="{L - 6}" y="{y(v) + 4:.1f}" text-anchor="end">{v}</text>')
    bw = pw / len(days)
    for i, d in enumerate(days):
        x = L + i * bw + bw * 0.15
        w = bw * 0.7
        a = actual[d]
        out.append(f'<rect class="a" x="{x:.1f}" y="{y(a):.1f}" width="{w:.1f}" height="{ph * a / top:.1f}" rx="2"><title>{d}: faktisk {a:.0f} kr</title></rect>')
        sv = max(stop[d], 0) + max(timing[d], 0) + max(peak[d], 0)
        if sv > 0:
            out.append(f'<rect class="s" x="{x:.1f}" y="{y(a + sv):.1f}" width="{w:.1f}" height="{ph * sv / top:.1f}" rx="2">'
                       f'<title>{d}: sparet ca. {sv:.0f} kr (prisstop {stop[d]:.0f}, spidslast {peak[d]:.0f}, timing {timing[d]:.0f})</title></rect>')
        if i % max(1, len(days) // 8) == 0:
            out.append(f'<text class="ax" x="{x + w / 2:.1f}" y="{H - 18}" text-anchor="middle">{d[8:]}/{d[5:7]}</text>')
    out.append(f'<rect class="a" x="{L}" y="{T - 10}" width="10" height="10"/><text class="ink" x="{L + 16}" y="{T - 1}">Faktisk pris (Eloverblik)</text>')
    out.append(f'<rect class="s" x="{L + 190}" y="{T - 10}" width="10" height="10"/><text class="ink" x="{L + 206}" y="{T - 1}">Estimeret besparelse (ville være betalt uden CostCutter)</text>')
    out.append("</svg>")
    return "\n".join(out)


if __name__ == "__main__":
    days, actual, stop, timing, peak, months = compute()
    (DATA / "savings.svg").write_text(render(days, actual, stop, timing, peak, months), encoding="utf-8")
    (DATA / "savings.json").write_text(json.dumps(months, indent=2, ensure_ascii=False))
    for m, v in sorted(months.items()):
        print(f"Besparelse {m}: faktisk {v['faktisk']:.0f} kr, timing {v['timing']:.0f} kr, prisstop {v['prisstop']:.0f} kr, spidslast {v['spidslast']:.0f} kr (estimater)")
