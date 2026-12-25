"""
Hothouse - husets isoleringsevne (data/cooling.svg).

Når varmepumpen er SLUKKET, falder indetemperaturen efter Newtons afkølingslov:

    fald pr. time  =  k * (inde - ude)  -  g

  k  = varmetabskoefficient (pr. time). Tidskonstanten tau = 1/k er antal timer,
       det tager før forskellen mellem inde og ude er faldet til ca. 37 %.
       Stor tau = godt isoleret / meget varmelagrende masse.
  g  = "gratis" varme (sol, køleskab, jordvarme) i °C pr. time.

Kun perioder hvor pumpen er slukket bruges, og de første 30 minutter efter
slukning springes over (varm luft blandes ud i rummet). Uden sluk-perioder
i data tegnes en forklaring i stedet for en graf.
"""

from __future__ import annotations

import json
import math
from datetime import timedelta
from pathlib import Path

from heatmodel import _lstsq, _read, _t, _value_at

DATA = Path("data")
SKIP_MIN = 30
MIN_HOURS = 4
W, H = 900, 380


def off_periods(acstates, now):
    rows = [(_t(r["tid_utc"]), r["taendt"] == "1") for r in acstates]
    periods = []
    for i, (t, on) in enumerate(rows):
        if not on:
            end = rows[i + 1][0] if i + 1 < len(rows) else now
            if end - t > timedelta(minutes=SKIP_MIN + 60):
                periods.append((t + timedelta(minutes=SKIP_MIN), end))
    return periods


def samples(indoor, outdoor, periods):
    """(timer siden start, inde, ude, fald pr. time) for hver time i sluk-perioderne."""
    ind = [(_t(r["tid_utc"]), float(r["inde_temp"])) for r in indoor if r.get("inde_temp")]
    out = [(_t(r["tid_utc"]), float(r["ude_temp"])) for r in outdoor if r.get("ude_temp")]
    result, curves = [], []
    for start, end in periods:
        curve, t = [], start
        while t + timedelta(hours=1) <= end:
            a, b = _value_at(ind, t, 0.5), _value_at(ind, t + timedelta(hours=1), 0.5)
            u = _value_at(out, t + timedelta(minutes=30), 1.5)
            if None not in (a, b, u):
                h = (t - start).total_seconds() / 3600
                result.append((h, a, u, a - b))
                curve.append((h, a, u))
            t += timedelta(hours=1)
        if curve:
            curves.append(curve)
    return result, curves


def fit(smp):
    if len(smp) < MIN_HOURS:
        return None
    dts = [inde - ude for _, inde, ude, _ in smp]
    y = [fald for *_, fald in smp]
    if max(dts) - min(dts) >= 3:
        k, g = _lstsq([[d, -1.0] for d in dts], y)
    else:                                   # for lidt spredning: antag g = 0
        k = sum(d * yy for d, yy in zip(dts, y)) / sum(d * d for d in dts)
        g = 0.0
    if k <= 0:
        return None
    return {"k": k, "g": g, "tau_timer": 1 / k, "timer": len(smp)}


def hours_to_fall(m, start, stop, ude):
    """Timer før inde falder fra start til stop ved konstant udetemperatur."""
    eq = ude + m["g"] / m["k"]               # temperaturen huset ender på uden varme
    if stop <= eq:
        return None                          # når aldrig så langt ned
    return math.log((start - eq) / (stop - eq)) / m["k"]


STYLE = """<style>
  .bg{fill:#ffffff}.grid{stroke:#e6e6e6}.ax{fill:#6b6b6b}.ink{fill:#1f1f1f}
  .inde{stroke:#257de0}.ude{stroke:#f47230}.fit{stroke:#8a8a8a}.bar{fill:#257de0}
  .dinde{fill:#257de0}.dude{fill:#f47230}
  @media (prefers-color-scheme: dark){
    .bg{fill:#191919}.grid{stroke:#333333}.ax{fill:#a3a3a3}.ink{fill:#ededed}
    .inde{stroke:#338ced}.ude{stroke:#e76624}.fit{stroke:#8f8f8f}.bar{fill:#338ced}
    .dinde{fill:#338ced}.dude{fill:#e76624}
  }
</style>"""


def render(now=None) -> str:
    from datetime import datetime, timezone
    now = now or datetime.now(timezone.utc)
    smp, curves = samples(_read("indoor.csv"), _read("outdoor.csv"), off_periods(_read("acstates.csv"), now))
    m = fit(smp)
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" '
           'font-family="system-ui,-apple-system,Segoe UI,sans-serif" font-size="12">', STYLE,
           f'<rect class="bg" width="{W}" height="{H}" rx="8"/>',
           '<text class="ink" x="24" y="24" font-size="14" font-weight="600">'
           'Husets isoleringsevne: afkøling med varmepumpen slukket</text>']
    if not m:
        out += [f'<text class="ax" x="24" y="60">Ikke nok målinger endnu ({len(smp)} af {MIN_HOURS} timer med pumpen slukket).</text>',
                '<text class="ax" x="24" y="82">Opret en begivenhed i booking-kalenderen med titlen "Hothouse-sluk: isoleringstest",</text>',
                '<text class="ax" x="24" y="104">så slukker Hothouse pumpen i perioden (tænder igen hvis huset kommer under 16 °C).</text>',
                "</svg>"]
        return "\n".join(out)

    # Venstre panel: målt afkøling + model
    L, T, PW, PH = 48, 50, 470, 270
    pts = [p for c in curves for p in c]
    hmax = max(h for h, *_ in pts) + 1
    lo = math.floor(min(min(u for *_, u in pts), 0) / 5) * 5
    hi = math.ceil(max(i for _, i, _ in pts) / 5) * 5
    x = lambda h: L + PW * h / hmax
    y = lambda v: T + PH * (hi - v) / (hi - lo)
    v = lo
    while v <= hi:
        out.append(f'<line class="grid" x1="{L}" x2="{L + PW}" y1="{y(v):.1f}" y2="{y(v):.1f}"/>')
        out.append(f'<text class="ax" x="{L - 8}" y="{y(v) + 4:.1f}" text-anchor="end">{v} °C</text>')
        v += 5
    step = max(1, round(hmax / 6))
    for h in range(0, int(hmax) + 1, step):
        out.append(f'<text class="ax" x="{x(h):.1f}" y="{T + PH + 18}" text-anchor="middle">{h} t</text>')
    out.append(f'<text class="ax" x="{L + PW / 2}" y="{T + PH + 36}" text-anchor="middle">timer efter slukning</text>')
    for c in curves:
        out.append('<path class="inde" fill="none" stroke-width="2" d="' +
                   " ".join(f"{'M' if i == 0 else 'L'}{x(h):.1f},{y(t):.1f}" for i, (h, t, _) in enumerate(c)) + '"/>')
        out.append('<path class="ude" fill="none" stroke-width="2" d="' +
                   " ".join(f"{'M' if i == 0 else 'L'}{x(h):.1f},{y(u):.1f}" for i, (h, _, u) in enumerate(c)) + '"/>')
        # model simuleret fra første punkt med de målte udetemperaturer
        temp, sim = c[0][1], []
        for h, _, u in c:
            sim.append((h, temp))
            temp -= m["k"] * (temp - u) - m["g"]
        out.append('<path class="fit" fill="none" stroke-width="2" stroke-dasharray="4 3" d="' +
                   " ".join(f"{'M' if i == 0 else 'L'}{x(h):.1f},{y(t):.1f}" for i, (h, t) in enumerate(sim)) + '"/>')
    lx = L + 8
    for cls, name, dash in (("inde", "Indetemperatur (målt)", ""), ("fit", "Model", ' stroke-dasharray="4 3"'),
                            ("ude", "Udetemperatur", "")):
        out.append(f'<line class="{cls}" x1="{lx}" x2="{lx + 18}" y1="{T - 8}" y2="{T - 8}" stroke-width="2"{dash}/>')
        out.append(f'<text class="ink" x="{lx + 24}" y="{T - 4}">{name}</text>')
        lx += 24 + len(name) * 6.6 + 18

    # Højre panel: timer fra 22 til 18 °C ved forskellige udetemperaturer
    BL, BW = 600, 260
    out.append(f'<text class="ink" x="{BL}" y="{T + 2}" font-weight="600">Timer fra 22 °C til 18 °C uden varme</text>')
    rows = [(u, hours_to_fall(m, 22, 18, u)) for u in (10, 5, 0, -5, -10)]
    hmax2 = max([h for _, h in rows if h] + [1])
    for i, (u, hrs) in enumerate(rows):
        yy = T + 22 + i * 40
        out.append(f'<text class="ax" x="{BL}" y="{yy + 15}">ude {u:+d} °C</text>')
        if hrs:
            w = BW * 0.75 * hrs / hmax2
            out.append(f'<rect class="bar" x="{BL + 70}" y="{yy + 3}" width="{max(w, 2):.1f}" height="16" rx="4"/>')
            out.append(f'<text class="ink" x="{BL + 76 + w:.1f}" y="{yy + 15}">{hrs:.0f} t</text>')
        else:
            out.append(f'<text class="ax" x="{BL + 70}" y="{yy + 15}">falder ikke til 18 °C</text>')
    out.append(f'<text class="ax" x="{BL}" y="{T + 236}">Tidskonstant τ = {m["tau_timer"]:.0f} timer</text>')
    out.append(f'<text class="ax" x="{BL}" y="{T + 254}">Varmetab: {10 * m["k"]:.2f} °C/time pr. 10 °C forskel inde-ude</text>')
    out.append(f'<text class="ax" x="{BL}" y="{T + 272}">Baseret på {m["timer"]} timer med pumpen slukket</text>')
    out.append("</svg>")
    (DATA / "cooling.json").write_text(json.dumps(m, indent=2))
    return "\n".join(out)


if __name__ == "__main__":
    DATA.mkdir(exist_ok=True)
    (DATA / "cooling.svg").write_text(render(), encoding="utf-8")
    print("Isoleringsgraf gemt i data/cooling.svg")
