"""
Hothouse - graf over de seneste 7 dage (data/chart.svg).

Tegner indetemperatur, udetemperatur og varmepumpens indstilling på én akse (°C).
Perioder med opvarmning (indstilling over grundvarme) er skraveret.
Ren Python, ingen ekstra pakker. Vises i README.md og opdateres ved hver kørsel.
"""

from __future__ import annotations

import csv
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

DATA = Path("data")
TZ = ZoneInfo("Europe/Copenhagen")
MONTHS_DA = ["januar", "februar", "marts", "april", "maj", "juni", "juli", "august",
             "september", "oktober", "november", "december"]
ARCHIVE = DATA / "arkiv"


def month_bounds(year: int, month: int):
    """(start, slut) for en kalendermåned i dansk tid, som UTC-tidspunkter."""
    a = datetime(year, month, 1, tzinfo=TZ)
    b = datetime(year + (month == 12), month % 12 + 1, 1, tzinfo=TZ)
    return a.astimezone(timezone.utc), b.astimezone(timezone.utc)


def month_label(year: int, month: int) -> str:
    return f"{MONTHS_DA[month - 1]} {year}"


def archive_name(year: int, month: int) -> str:
    return f"chart-{year}-{month:02d}-{MONTHS_DA[month - 1]}.svg"
BASE_TEMP = 18

W, H = 900, 380 + 150 + 160
L, R, T, B = 48, 120, 40, 44          # margener (højre plads til direkte labels)
PW, PH = W - L - R, 380 - T - B


def _t(s: str) -> datetime:
    return datetime.strptime(s[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc)


def _read(name: str) -> list[dict]:
    p = DATA / name
    if not p.exists():
        return []
    with p.open(newline="") as f:
        return list(csv.DictReader(f))


def load(start: datetime, now: datetime):
    indoor, last = [], None
    for r in _read("indoor.csv"):
        t = _t(r["tid_utc"])
        if start <= t <= now and r.get("inde_temp") and (last is None or t - last >= timedelta(minutes=15)):
            indoor.append((t, float(r["inde_temp"])))
            last = t
    outdoor = [(_t(r["tid_utc"]), float(r["ude_temp"])) for r in _read("outdoor.csv")
               if r.get("ude_temp") and start <= _t(r["tid_utc"]) <= now]
    states = [(_t(r["tid_utc"]), r["taendt"] == "1", float(r["maal_temp"] or 0)) for r in _read("acstates.csv")]
    # Indstilling som trappefunktion, startende med tilstanden ved periodens start
    setp, cur = [], None
    for t, on, target in states:
        val = target if on else None
        if t < start:
            cur = val
            continue
        if t > now:
            break
        if not setp and (cur is not None or any(tt < start for tt, *_ in states)):
            setp.append((start, cur))              # kendt tilstand ved periodens start (ellers først fra første måling)
        setp.append((t, val))
    if not setp and any(tt < start for tt, *_ in states):
        setp.append((start, cur))
    if setp:
        setp.append((now, setp[-1][1]))
    return start, indoor, outdoor, setp


def cost_panel(start, end, now) -> list[str]:
    """Nederste panel: udgift pr. døgn = timeforbrug (Eloverblik, hele huset) x samlet timepris, kr inkl. moms."""
    top0 = T + PH + 40 + 100 + 52
    ph = 100
    out = [f'<text class="ink" x="{L}" y="{top0 - 6}" font-size="13" font-weight="600">'
           'Eludgift pr. døgn (kr inkl. moms) = forbrug x elpris</text>']
    try:
        import costcutter
        prices = costcutter.hourly_prices()
        cost, kwh = {}, {}
        for r in _read("consumption.csv"):
            t = _t(r["tid_utc"])
            if start <= t < end and t in prices:
                d = t.astimezone(TZ).date()
                cost[d] = cost.get(d, 0.0) + float(r["kwh"]) * prices[t]
                kwh[d] = kwh.get(d, 0.0) + float(r["kwh"])
    except Exception:
        cost, kwh = {}, {}
    if not cost:
        return out + [f'<text class="ax" x="{L}" y="{top0 + 30}">Ingen forbrugsdata endnu (Eloverblik ligger 1-2 dage bagud).</text>']
    first = start.astimezone(TZ).date()
    ndays = round((end - start).total_seconds() / 86400)
    top = max(20, -(-max(cost.values()) // 10) * 10)
    y = lambda v: top0 + ph * (1 - v / top)
    step = 10 if top <= 60 else 20
    v = 0
    while v <= top:
        out.append(f'<line class="grid" x1="{L}" x2="{L + PW}" y1="{y(v):.1f}" y2="{y(v):.1f}" stroke-width="1"/>')
        out.append(f'<text class="ax" x="{L - 8}" y="{y(v) + 4:.1f}" text-anchor="end">{v}</text>')
        v += step
    bw = PW / ndays
    for i in range(ndays):
        d = first + timedelta(days=i)
        cx = L + (i + 0.5) * bw
        if d in cost:
            c = cost[d]
            out.append(f'<rect class="udg" x="{cx - bw * 0.35:.1f}" y="{y(c):.1f}" width="{bw * 0.7:.1f}" height="{ph * c / top:.1f}" rx="2">'
                       f'<title>{d:%d/%m}: {c:.0f} kr ({kwh[d]:.1f} kWh)</title></rect>')
            out.append(f'<text class="ax" x="{cx:.1f}" y="{y(c) - 3:.1f}" text-anchor="middle" font-size="10">{c:.0f}</text>')
        out.append(f'<text class="ax" x="{cx:.1f}" y="{top0 + ph + 16}" text-anchor="middle">{d.day}</text>')
    tot = sum(cost.values())
    out.append(f'<text class="ax" x="{L}" y="{top0 + ph + 34}">I alt {tot:.0f} kr for {len(cost)} døgn med data '
               f'({sum(kwh.values()):.0f} kWh). Hele husets forbrug (Eloverblik, 1-2 dage forsinket).</text>')
    return out


def price_panel(now, start, x, end) -> list[str]:
    """Nedre panel: samlet elpris pr. time (kr/kWh inkl. net, afgifter og moms), samme tidsakse."""
    try:
        import costcutter
        prices = sorted((h, v) for h, v in costcutter.hourly_prices().items()
                        if start - timedelta(hours=1) <= h <= now)
    except Exception:
        prices = []
    top0 = T + PH + 40                    # panelets top
    ph = 100
    out = [f'<text class="ink" x="{L}" y="{top0 - 6}" font-size="13" font-weight="600">Elpris pr. time (kr/kWh inkl. net, afgifter og moms)</text>']
    if len(prices) < 2:
        return out + [f'<text class="ax" x="{L}" y="{top0 + 30}">Ingen prisdata endnu.</text>']
    hi = max(5.0, -(-max(v for _, v in prices) // 2) * 2)
    y = lambda v: top0 + ph * (1 - v / hi)
    v = 0
    while v <= hi:
        out.append(f'<line class="grid" x1="{L}" x2="{L + PW}" y1="{y(v):.1f}" y2="{y(v):.1f}" stroke-width="1"/>')
        out.append(f'<text class="ax" x="{L - 8}" y="{y(v) + 4:.1f}" text-anchor="end">{v:g}</text>')
        v += 2 if hi > 6 else 1
    day = start.astimezone(TZ).replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
    while day < end:
        out.append(f'<line class="grid" x1="{x(day):.1f}" x2="{x(day):.1f}" y1="{top0}" y2="{top0 + ph}" stroke-width="1"/>')
        day += timedelta(days=1)
    pts = []
    for h, val in prices:                 # trappelinje: prisen gælder hele timen
        pts += [(max(h, start), val), (min(h + timedelta(hours=1), now), val)]
    d = " ".join(f"{'M' if i == 0 else 'L'}{x(t):.1f},{y(val):.1f}" for i, (t, val) in enumerate(pts))
    avg = sum(v for _, v in prices) / len(prices)
    out.append(f'<line class="gns" x1="{L}" x2="{L + PW}" y1="{y(avg):.1f}" y2="{y(avg):.1f}" stroke-width="1.5" stroke-dasharray="4 3"/>')
    out.append(f'<path class="pris" d="{d}" fill="none" stroke-width="2" stroke-linejoin="round"/>')
    last = prices[-1][1]
    out.append(f'<circle class="dpris" cx="{L + PW + 12}" cy="{y(last) - 4:.1f}" r="4"/>')
    out.append(f'<text class="ink" x="{L + PW + 20}" y="{y(last):.1f}">Elpris</text>')
    out.append(f'<text class="ax" x="{L + PW + 20}" y="{y(last) + 14:.1f}">nu {last:.2f} kr/kWh</text>')
    out.append(f'<text class="ax" x="{L + PW + 20}" y="{max(y(avg) + 4, y(last) + 32) if abs(y(avg) - y(last)) < 30 else y(avg) + 4:.1f}">gns. {avg:.2f}</text>')
    return out


def render(year: int, month: int, now: datetime | None = None) -> str:
    now = now or datetime.now(timezone.utc)
    start, end = month_bounds(year, month)
    now = min(now, end)                                   # data til nu (eller månedens slutning)
    start, indoor, outdoor, setp = load(start, now)
    vals = [v for _, v in indoor + outdoor] + [v for _, v in setp if v is not None]
    lo = min(vals + [0]) // 5 * 5
    hi = -(-max(vals + [25]) // 5) * 5
    span = (end - start).total_seconds()

    def x(t):
        return L + PW * (t - start).total_seconds() / span

    def y(v):
        return T + PH * (hi - v) / (hi - lo)

    def path(points):
        return " ".join(f"{'M' if i == 0 else 'L'}{x(t):.1f},{y(v):.1f}" for i, (t, v) in enumerate(points))

    out = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" font-family="system-ui,-apple-system,Segoe UI,sans-serif" font-size="12">',
           """<style>
  .bg{fill:#ffffff}.grid{stroke:#e6e6e6}.ax{fill:#6b6b6b}.ink{fill:#1f1f1f}
  .inde{stroke:#257de0}.ude{stroke:#f47230}.set{stroke:#00b894}.band{fill:#00b894;opacity:.10}.off{fill:#d6455d;opacity:.12}.stby{fill:#8a8a8a;opacity:.14}
  .udg{fill:#2f9e8f}.pris{stroke:#8e5bd9}.gns{stroke:#8a8a8a}.dpris{fill:#8e5bd9}
  .dinde{fill:#257de0}.dude{fill:#f47230}.dset{fill:#00b894}
  @media (prefers-color-scheme: dark){
    .bg{fill:#191919}.grid{stroke:#333333}.ax{fill:#a3a3a3}.ink{fill:#ededed}
    .inde{stroke:#338ced}.ude{stroke:#e76624}.set{stroke:#00a888}.band{fill:#00a888;opacity:.16}.off{fill:#e5677b;opacity:.18}.stby{fill:#a3a3a3;opacity:.18}
    .udg{fill:#3dbcab}.pris{stroke:#a77be8}.gns{stroke:#8f8f8f}.dpris{fill:#a77be8}
    .dinde{fill:#338ced}.dude{fill:#e76624}.dset{fill:#00a888}
  }
</style>""",
           f'<rect class="bg" width="{W}" height="{H}" rx="8"/>',
           f'<text class="ink" x="{L}" y="22" font-size="14" font-weight="600">Sommerhuset {month_label(year, month)} (°C)</text>']

    # Skravering: perioder hvor pumpen er sat over grundvarme (opvarmning/boost)
    for (t0, v0), (t1, _) in zip(setp, setp[1:]):
        if v0 is not None and v0 > BASE_TEMP:
            out.append(f'<rect class="band" x="{x(t0):.1f}" y="{T}" width="{max(x(t1) - x(t0), 1):.1f}" height="{PH}"/>')
        elif v0 is not None:                               # pumpen tændt på grundvarme (18 °C)
            out.append(f'<rect class="stby" x="{x(t0):.1f}" y="{T}" width="{max(x(t1) - x(t0), 1):.1f}" height="{PH}"/>')
        elif v0 is None:                                   # pumpen slukket (sluk-periode/prisstop)
            out.append(f'<rect class="off" x="{x(t0):.1f}" y="{T}" width="{max(x(t1) - x(t0), 1):.1f}" height="{PH}"/>')

    # Gitter og akser
    v = lo
    while v <= hi:
        out.append(f'<line class="grid" x1="{L}" x2="{L + PW}" y1="{y(v):.1f}" y2="{y(v):.1f}" stroke-width="1"/>')
        out.append(f'<text class="ax" x="{L - 8}" y="{y(v) + 4:.1f}" text-anchor="end">{v:.0f}</text>')
        v += 5
    day = start.astimezone(TZ).replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
    while day <= end:
        out.append(f'<line class="grid" x1="{x(day):.1f}" x2="{x(day):.1f}" y1="{T}" y2="{T + PH}" stroke-width="1"/>')
        out.append(f'<text class="ax" x="{x(day - timedelta(hours=12)):.1f}" y="{T + PH + 18}" text-anchor="middle">{(day - timedelta(days=1)).day}</text>')
        day += timedelta(days=1)

    # Indstilling som trappelinje
    steps, prev = [], None
    for t, val in setp:
        if val is None:
            continue
        if prev is not None:
            steps.append((t, prev))
        steps.append((t, val))
        prev = val
    series = [("set", "Pumpe-indstilling", steps, "4 3"), ("ude", "Udetemperatur", outdoor, None),
              ("inde", "Indetemperatur", indoor, None)]
    labels = []
    for cls, name, pts, dash in series:
        if len(pts) < 2:
            continue
        d = f' stroke-dasharray="{dash}"' if dash else ""
        out.append(f'<path class="{cls}" d="{path(pts)}" fill="none" stroke-width="2" stroke-linejoin="round"{d}/>')
        labels.append([y(pts[-1][1]), cls, name, pts[-1][1] if not (cls == "set" and setp[-1][1] is None) else None])

    # Direkte labels i højre side, skubbet fra hinanden så de ikke overlapper
    labels.sort()
    for i in range(1, len(labels)):
        labels[i][0] = max(labels[i][0], labels[i - 1][0] + 30)
    for ly, cls, name, last in labels:
        out.append(f'<circle class="d{cls}" cx="{L + PW + 12}" cy="{ly - 4:.1f}" r="4"/>')
        out.append(f'<text class="ink" x="{L + PW + 20}" y="{ly:.1f}">{name}</text>')
        out.append(f'<text class="ax" x="{L + PW + 20}" y="{ly + 14:.1f}">{"nu slukket" if last is None else f"nu {last:.1f} °C"}</text>')

    out += price_panel(now, start, x, end)
    out += cost_panel(start, end, now)
    lx2 = L
    for cls, txt in (("band", "opvarmning/boost (over 18 °C)"), ("stby", "tændt, grundvarme 18 °C"),
                     ("off", "slukket")):
        out.append(f'<rect class="{cls}" x="{lx2}" y="{H - 18}" width="10" height="10"/>'
                   f'<text class="ax" x="{lx2 + 14}" y="{H - 8}">{txt}</text>')
        lx2 += 14 + len(txt) * 6.4 + 16
    out.append(f'<text class="ax" x="{lx2 + 10}" y="{H - 8}">{"Arkiveret måned" if now >= end else f"Opdateret {now.astimezone(TZ):%d/%m %H:%M}"}</text>')
    out.append("</svg>")
    return "\n".join(out)


def months_in_data() -> list[tuple[int, int]]:
    seen = set()
    for r in _read("indoor.csv"):
        t = _t(r["tid_utc"]).astimezone(TZ)
        seen.add((t.year, t.month))
    return sorted(seen)


def update_archive_index(archived: list[tuple[int, int]]) -> None:
    """Skriv/ret listen over arkiverede måneder i README.md (mellem markørerne)."""
    readme = Path("README.md")
    if not readme.exists():
        return
    lines = [f"- [{month_label(y, m).capitalize()}](data/arkiv/{archive_name(y, m)})" for y, m in reversed(archived)]
    block = "<!--arkiv-->\n" + ("\n".join(lines) if lines else "_Ingen arkiverede måneder endnu._") + "\n<!--/arkiv-->"
    text = readme.read_text()
    if "<!--arkiv-->" in text:
        text = re.sub(r"<!--arkiv-->.*?<!--/arkiv-->", lambda _: block, text, flags=re.S)
    else:
        text = text.rstrip("\n") + "\n\n## Arkiv (tidligere måneder)\n\n" + block + "\n"
    readme.write_text(text)


if __name__ == "__main__":
    DATA.mkdir(exist_ok=True)
    today = datetime.now(timezone.utc).astimezone(TZ)
    (DATA / "chart.svg").write_text(render(today.year, today.month), encoding="utf-8")
    print(f"Graf gemt i data/chart.svg ({month_label(today.year, today.month)})")
    ARCHIVE.mkdir(exist_ok=True)
    archived = []
    for y, m in months_in_data():
        if (y, m) >= (today.year, today.month):
            continue
        f = ARCHIVE / archive_name(y, m)
        if not f.exists():                      # afsluttede måneder tegnes én gang og ændres ikke mere
            f.write_text(render(y, m), encoding="utf-8")
            print(f"  arkiveret: {f}")
        archived.append((y, m))
    update_archive_index(archived)
