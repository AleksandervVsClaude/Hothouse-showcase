"""
Hothouse v2 - model for husets opvarmning.

Idé (forenklet fysik):  Når varmepumpen arbejder på fuld kraft, stiger
indetemperaturen med en hastighed, der afhænger af:
  - hvor meget varme pumpen kan levere (falder når det er koldt udenfor)
  - hvor meget huset taber (stiger jo større forskel mellem inde og ude)

  stigning pr. time  =  a + b * ude_temp - c * (inde_temp - ude_temp)

a, b og c findes med lineær regression på de timer i historikken, hvor
varmepumpen varmede op (tændt, heat, og måltemperatur mindst 1 °C over inde).
Med for få data om forskellige udetemperaturer bruges en enklere model uden b.

Modellen bruges til at simulere: "hvis vi starter nu, hvor mange timer tager
det at nå 22 °C med den forventede udetemperatur?"
"""

from __future__ import annotations

import csv
import json
from dataclasses import dataclass, asdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

DATA = Path("data")
MIN_HOURS_FOR_MODEL = 12        # mindst så mange opvarmningstimer før modellen bruges
MIN_OUTDOOR_SPREAD = 5.0        # °C spredning i udetemp. før b (udetemp.-effekt) estimeres
# Varmepumpen yder mindre, jo tættere måltemperaturen er på indetemperaturen.
# Derfor bruges kun opvarmning med måltemperatur som ved lejerankomst (22 °C).
MIN_TARGET_FOR_MODEL = 21


# ---------------------------------------------------------------- data
def _t(s: str) -> datetime:
    return datetime.strptime(s[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc)


def _read(name: str) -> list[dict]:
    p = DATA / name
    if not p.exists():
        return []
    with p.open(newline="") as f:
        return list(csv.DictReader(f))


def _value_at(series: list[tuple[datetime, float]], when: datetime, max_gap_h: float = 1.0):
    """Lineær interpolation i en tidsserie."""
    prev = None
    for t, v in series:
        if t >= when:
            if prev is None:
                return v if (t - when) <= timedelta(hours=max_gap_h) else None
            t0, v0 = prev
            if (t - t0) > timedelta(hours=max_gap_h * 2):
                return None
            frac = (when - t0).total_seconds() / max((t - t0).total_seconds(), 1)
            return v0 + frac * (v - v0)
        prev = (t, v)
    return None


def heating_samples(indoor, outdoor, acstates, step_h: float = 1.0,
                    min_target: float = MIN_TARGET_FOR_MODEL) -> list[tuple[float, float, float]]:
    """Find (inde, ude, stigning pr. time) for hver time hvor pumpen varmede op."""
    ind = [(_t(r["tid_utc"]), float(r["inde_temp"])) for r in indoor if r.get("inde_temp")]
    out = [(_t(r["tid_utc"]), float(r["ude_temp"])) for r in outdoor if r.get("ude_temp")]
    ac = [(_t(r["tid_utc"]), r["taendt"] == "1", r["tilstand"],
           float(r["maal_temp"]) if r["maal_temp"] else None) for r in acstates]
    if not ind or not out or not ac:
        return []

    def state_at(when):
        cur = None
        for t, on, mode, target in ac:
            if t <= when:
                cur = (on, mode, target)
        return cur

    samples = []
    t = ind[0][0].replace(minute=0, second=0) + timedelta(hours=1)
    end = ind[-1][0] - timedelta(hours=step_h)
    while t <= end:
        s0, s1 = state_at(t), state_at(t + timedelta(hours=step_h))
        ti0 = _value_at(ind, t, 0.5)
        ti1 = _value_at(ind, t + timedelta(hours=step_h), 0.5)
        to = _value_at(out, t + timedelta(hours=step_h / 2), 1.5)
        if (s0 and s0 == s1 and s0[0] and s0[1] == "heat" and s0[2] is not None
                and s0[2] >= min_target
                and None not in (ti0, ti1, to)
                and s0[2] - max(ti0, ti1) >= 1.0):       # langt fra mål → pumpen kører fuldt
            samples.append((ti0, to, (ti1 - ti0) / step_h))
        t += timedelta(hours=1)
    return samples


# ---------------------------------------------------------------- model
def _lstsq(X: list[list[float]], y: list[float]) -> list[float]:
    """Mindste kvadraters metode via normalligninger (ingen numpy nødvendig)."""
    n = len(X[0])
    A = [[sum(r[i] * r[j] for r in X) for j in range(n)] for i in range(n)]
    v = [sum(r[i] * yy for r, yy in zip(X, y)) for i in range(n)]
    for i in range(n):                       # Gauss-elimination
        p = max(range(i, n), key=lambda k: abs(A[k][i]))
        A[i], A[p], v[i], v[p] = A[p], A[i], v[p], v[i]
        if abs(A[i][i]) < 1e-12:
            raise ValueError("singulær matrix")
        for k in range(i + 1, n):
            f = A[k][i] / A[i][i]
            A[k] = [a - f * b for a, b in zip(A[k], A[i])]
            v[k] -= f * v[i]
    x = [0.0] * n
    for i in reversed(range(n)):
        x[i] = (v[i] - sum(A[i][j] * x[j] for j in range(i + 1, n))) / A[i][i]
    return x


@dataclass
class HeatModel:
    a: float
    b: float
    c: float
    n_hours: int
    residual_std: float
    outdoor_range: tuple[float, float]
    kind: str

    def rate(self, inde: float, ude: float) -> float:
        return self.a + self.b * ude - self.c * (inde - ude)

    def hours_to_reach(self, start: float, target: float, outdoor_forecast: list[float]) -> float | None:
        """Simulér opvarmning i kvarterer. outdoor_forecast: udetemp. pr. time fra nu."""
        temp, minutes = start, 0
        while temp < target:
            hour = minutes // 60
            ude = outdoor_forecast[min(hour, len(outdoor_forecast) - 1)] if outdoor_forecast else 0.0
            r = self.rate(temp, ude)
            if r <= 0.05:
                return None                  # modellen siger: når aldrig målet
            temp += r / 4
            minutes += 15
            if minutes > 72 * 60:
                return None
        return minutes / 60


def fit(samples: list[tuple[float, float, float]]) -> HeatModel | None:
    if len(samples) < MIN_HOURS_FOR_MODEL:
        return None
    udes = [s[1] for s in samples]
    spread = max(udes) - min(udes)
    y = [s[2] for s in samples]
    if spread >= MIN_OUTDOOR_SPREAD:
        X = [[1.0, ude, -(inde - ude)] for inde, ude, _ in samples]
        a, b, c = _lstsq(X, y)
        kind = "fuld (a + b*ude - c*(inde-ude))"
    else:
        X = [[1.0, -(inde - ude)] for inde, ude, _ in samples]
        a, c = _lstsq(X, y)
        b = 0.0
        kind = "enkel (a - c*(inde-ude)) - for lidt variation i udetemperatur"
    model = HeatModel(a, b, c, len(samples), 0.0, (min(udes), max(udes)), kind)
    res = [yy - model.rate(inde, ude) for (inde, ude, _), yy in zip(samples, y)]
    model.residual_std = (sum(r * r for r in res) / max(len(res) - 1, 1)) ** 0.5
    return model


def build() -> tuple[HeatModel | None, list]:
    samples = heating_samples(_read("indoor.csv"), _read("outdoor.csv"), _read("acstates.csv"))
    return fit(samples), samples


def report() -> None:
    model, samples = build()
    other = heating_samples(_read("indoor.csv"), _read("outdoor.csv"), _read("acstates.csv"), min_target=0)
    print(f"Opvarmningstimer i alt: {len(other)}, heraf med måltemperatur ≥ {MIN_TARGET_FOR_MODEL} °C: {len(samples)}")
    if len(other) > len(samples):
        print("Opvarmning mod lavere måltemperatur (kun til info, bruges ikke i modellen):")
        for inde, ude, r in [x for x in other if x not in samples][:24]:
            print(f"  inde {inde:5.1f} °C  ude {ude:5.1f} °C  →  {r:+.2f} °C/time")
    print("Opvarmning mod komfort-temperatur (bruges i modellen):")
    for inde, ude, r in samples[:48]:
        print(f"  inde {inde:5.1f} °C  ude {ude:5.1f} °C  →  {r:+.2f} °C/time")
    if not model:
        print(f"For få data til en model (kræver {MIN_HOURS_FOR_MODEL} timer). v1-reglen (24 timer) bruges.")
        return
    print(f"\nModel: {model.kind}")
    print(f"  a={model.a:.3f}  b={model.b:.3f}  c={model.c:.4f}  "
          f"(usikkerhed ±{model.residual_std:.2f} °C/time, udetemp. {model.outdoor_range[0]:.0f} til {model.outdoor_range[1]:.0f} °C)")
    print("\nForventet tid fra 18 °C til 22 °C:")
    for ude in (10, 5, 0, -5, -10):
        h = model.hours_to_reach(18, 22, [ude])
        flag = "" if model.outdoor_range[0] - 3 <= ude <= model.outdoor_range[1] + 3 else "  (uden for data - usikkert)"
        print(f"  ude {ude:+3d} °C:  " + (f"{h:4.1f} timer" if h else "når ikke målet") + flag)
    (DATA / "model.json").write_text(json.dumps(asdict(model), indent=2))


if __name__ == "__main__":
    report()
