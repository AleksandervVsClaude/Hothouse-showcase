"""
Hothouse v1 - automatisk varmestyring af sommerhuset.

Kører hver time (GitHub Actions) og:
  1. Henter bookinger fra Google Kalender (privat iCal-link)
  2. Beslutter hvad varmepumpen skal: 22 °C fra 24 timer før ankomst til afrejse,
     ellers 18 °C grundvarme
  3. Sender kun en kommando til Sensibo, hvis indstillingen faktisk skal ændres
  4. Sender advarsel på mail, hvis noget ser forkert ud:
       - temperaturen stiger ikke under opvarmning
       - huset er ikke varmt nok 3 timer før ankomst
       - huset er for koldt (frostrisiko)
       - Sensibo har ikke rapporteret i lang tid
       - kalender eller Sensibo kan ikke kontaktes
  5. Logger temperatur og indstilling i data/log.csv (datagrundlag til version 2)

Hemmeligheder læses fra miljøvariabler (GitHub secrets) - se README.
Kør med DRY_RUN=true for at se beslutningen uden at ændre noget.
"""

from __future__ import annotations

import csv
import gzip
import json
import os
import re
import smtplib
import sys
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from email.message import EmailMessage
from pathlib import Path
from zoneinfo import ZoneInfo

# --------------------------------------------------------------------------
# INDSTILLINGER - ret her
# --------------------------------------------------------------------------
DEVICE_ID = os.environ.get("SENSIBO_DEVICE_ID", "")      # Sensibo-enhedens id
COMFORT_TEMP = 22                # °C når lejere kommer / er i huset
BOOST_TEMP = 25                  # °C indstilling under opvarmning, indtil Sensibo måler COMFORT_TEMP
BASE_TEMP = 16                   # °C grundvarme når huset står tomt (16 viste sig billigere end 18 uden ulemper)
PRICE_STOP_CLEARANCE_H = 30       # ingen prisstop hvis en booking ankommer inden for så mange timer
PREHEAT_HOURS = 24               # timer før ankomst opvarmningen starter
ARRIVAL_HOUR = 15                # ankomsttidspunkt hvis kalenderen kun har datoer
DEPARTURE_HOUR = 10              # afrejsetidspunkt hvis kalenderen kun har datoer

# Advarsler
FROST_ALERT_TEMP = 15            # advar hvis huset er koldere end dette
SLOW_HEAT_CHECK_HOURS = 4        # efter så mange timers opvarmning tjekkes stigningen
SLOW_HEAT_MIN_RISE = 1.0         # ... og den skal være steget mindst så mange grader
NOT_READY_HOURS = 3              # tjek X timer før ankomst om huset er varmt
NOT_READY_MARGIN = 1.5           # ... advar hvis under COMFORT_TEMP minus dette
SENSOR_STALE_HOURS = 2           # advar hvis Sensibo ikke har målt i så mange timer

# Kalenderbegivenheder hvis titel starter med dette er Hothouses egen log af
# varmepumpen (skrevet af Google-scriptet) og er IKKE bookinger.
LOG_PREFIX = "Hothouse-log:"
# Begivenheder hvis titel starter med dette SLUKKER varmepumpen i perioden
# (fx til en isoleringstest). Bookinger går altid forud, og falder indetemperaturen
# under SHUTOFF_MIN_TEMP, tændes der igen på grundvarme.
SHUTOFF_PREFIX = "Hothouse-sluk:"
SHUTOFF_MIN_TEMP = 16

TZ = ZoneInfo("Europe/Copenhagen")
SENSIBO_URL = "https://home.sensibo.com/api/v2"
DATA_DIR = Path("data")
STATE_FILE = DATA_DIR / "state.json"
LOG_FILE = DATA_DIR / "log.csv"


def log(msg: str) -> None:
    print(msg, flush=True)


# --------------------------------------------------------------------------
# Kalender (iCal)
# --------------------------------------------------------------------------
@dataclass
class Booking:
    arrival: datetime
    departure: datetime
    summary: str
    kind: str = "booking"          # "booking" eller "sluk"
    start_override: datetime | None = None     # CostCutters planlagte start (ellers PREHEAT_HOURS før)

    @property
    def preheat_start(self) -> datetime:
        if self.start_override is not None:
            return self.start_override
        return self.arrival - timedelta(hours=PREHEAT_HOURS)


def _parse_ical_time(value: str, params: str, is_end: bool) -> datetime:
    """Omsæt en iCal-dato/tid til en tidszone-bevidst datetime."""
    if "VALUE=DATE" in params or re.fullmatch(r"\d{8}", value):
        d = datetime.strptime(value, "%Y%m%d").date()
        if is_end:
            # Heldagsbegivenheder: DTEND er dagen EFTER sidste dag.
            # Afrejse = sidste dag i begivenheden kl. DEPARTURE_HOUR.
            d = d - timedelta(days=1)
            return datetime(d.year, d.month, d.day, DEPARTURE_HOUR, tzinfo=TZ)
        return datetime(d.year, d.month, d.day, ARRIVAL_HOUR, tzinfo=TZ)
    if value.endswith("Z"):
        return datetime.strptime(value, "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc).astimezone(TZ)
    m = re.search(r"TZID=([^;:]+)", params)
    tz = ZoneInfo(m.group(1)) if m else TZ
    return datetime.strptime(value, "%Y%m%dT%H%M%S").replace(tzinfo=tz).astimezone(TZ)


def parse_ical(text: str) -> list[Booking]:
    """Simpel iCal-læser: finder alle VEVENT med start og slut."""
    # "Unfold" linjer: linjer der starter med mellemrum hører til forrige linje
    text = re.sub(r"\r?\n[ \t]", "", text)
    bookings: list[Booking] = []
    event: dict | None = None
    for line in text.splitlines():
        if line == "BEGIN:VEVENT":
            event = {}
        elif line == "END:VEVENT" and event is not None:
            title = event.get("summary", "").strip().lower()
            is_log = title.startswith(LOG_PREFIX.lower())
            kind = "sluk" if title.startswith(SHUTOFF_PREFIX.lower()) else "booking"
            if "start" in event and event.get("status") != "CANCELLED" and not is_log:
                start = event["start"]
                end = event.get("end", start)   # DTEND kan mangle på heldagsbegivenheder
                if end <= start:
                    # Fx en heldagsbegivenhed på kun én dag: antag afrejse næste dag
                    nxt = start.date() + timedelta(days=1)
                    end = datetime(nxt.year, nxt.month, nxt.day, DEPARTURE_HOUR, tzinfo=TZ)
                bookings.append(Booking(start, end, event.get("summary", ""), kind))
            event = None
        elif event is not None and ":" in line:
            key_part, value = line.split(":", 1)
            key, _, params = key_part.partition(";")
            if key == "DTSTART":
                event["start"] = _parse_ical_time(value, params, is_end=False)
            elif key == "DTEND":
                event["end"] = _parse_ical_time(value, params, is_end=True)
            elif key == "SUMMARY":
                event["summary"] = value
            elif key == "STATUS":
                event["status"] = value
    return sorted(bookings, key=lambda b: b.arrival)


def fetch_bookings(url: str) -> list[Booking]:
    with urllib.request.urlopen(url, timeout=30) as resp:
        return parse_ical(resp.read().decode("utf-8", errors="replace"))


# --------------------------------------------------------------------------
# Beslutningslogik (ren funktion - let at teste)
# --------------------------------------------------------------------------
@dataclass
class Decision:
    phase: str                  # "opvarmning", "udlejet" eller "tomt"
    target: int
    booking: Booking | None


def decide(now: datetime, bookings: list[Booking]) -> Decision:
    for b in bookings:
        if b.kind != "booking":
            continue
        if b.preheat_start <= now < b.arrival:
            return Decision("opvarmning", COMFORT_TEMP, b)
        if b.arrival <= now < b.departure:
            return Decision("udlejet", COMFORT_TEMP, b)
    for b in bookings:                      # sluk-perioder kun når der ikke er en booking
        if b.kind == "sluk" and b.arrival <= now < b.departure:
            return Decision("slukket", BASE_TEMP, b)
    return Decision("tomt", BASE_TEMP, None)


def setpoint(decision: Decision, temp: float | None, reached: bool = False) -> int:
    """Boost: under opvarmning før ankomst sættes pumpen højere, så den ikke drosler
    ned for tidligt (pumpens egen føler sidder typisk varmere end Sensibo).
    Når Sensibo først har målt komfort-temperaturen (reached), bliver den på
    COMFORT_TEMP resten af opvarmningen - så den ikke skifter frem og tilbage."""
    if decision.phase == "opvarmning" and not reached and temp is not None and temp < COMFORT_TEMP:
        return BOOST_TEMP
    return decision.target


def check_alerts(now: datetime, decision: Decision, temp: float | None,
                 temp_at_preheat_start: float | None, measured_at: datetime | None) -> list[tuple[str, str]]:
    """Returnér liste af (nøgle, besked). Nøglen sikrer at samme advarsel kun sendes én gang."""
    alerts = []
    today = now.date().isoformat()

    if measured_at is None or now - measured_at > timedelta(hours=SENSOR_STALE_HOURS):
        alerts.append((f"stale:{today}",
                       f"Sensibo har ikke rapporteret en måling siden {measured_at}. "
                       "Enheden kan være offline (strøm eller internet i huset?)."))

    if decision.phase == "udlejet":
        return alerts                    # under udlejning: kun besked hvis forbindelsen til Sensibo er tabt

    if temp is not None and temp < FROST_ALERT_TEMP:
        alerts.append((f"frost:{today}",
                       f"Indetemperaturen er kun {temp:.1f} °C (grænse {FROST_ALERT_TEMP} °C)."))

    b = decision.booking
    if decision.phase == "opvarmning" and b is not None and temp is not None:
        key_id = b.arrival.isoformat()
        hours_heating = (now - b.preheat_start).total_seconds() / 3600
        if hours_heating >= SLOW_HEAT_CHECK_HOURS and temp_at_preheat_start is not None:
            rise = temp - temp_at_preheat_start
            if rise < SLOW_HEAT_MIN_RISE and temp < COMFORT_TEMP - 1:
                alerts.append((f"slowheat:{key_id}",
                               f"Opvarmningen startede for {hours_heating:.0f} timer siden ved "
                               f"{temp_at_preheat_start:.1f} °C, men temperaturen er nu {temp:.1f} °C "
                               f"(steget {rise:+.1f} °C). Ankomst {b.arrival:%d-%m-%Y kl. %H:%M}."))
        hours_to_arrival = (b.arrival - now).total_seconds() / 3600
        if hours_to_arrival <= NOT_READY_HOURS and temp < COMFORT_TEMP - NOT_READY_MARGIN:
            alerts.append((f"notready:{key_id}",
                           f"Lejerne ankommer om {hours_to_arrival:.1f} timer "
                           f"({b.arrival:%d-%m-%Y kl. %H:%M}), men huset er kun {temp:.1f} °C."))
    return alerts


# --------------------------------------------------------------------------
# Sensibo
# --------------------------------------------------------------------------
def sensibo(method: str, path: str, api_key: str, params: str = "", body: dict | None = None) -> dict:
    url = f"{SENSIBO_URL}{path}?apiKey={api_key}" + (f"&{params}" if params else "")
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers={
        "Accept-Encoding": "gzip", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            raw = resp.read()
            if resp.headers.get("Content-Encoding") == "gzip":
                raw = gzip.decompress(raw)
            return json.loads(raw)
    except urllib.error.HTTPError as err:
        # Vis aldrig URL'en - den indeholder API-nøglen
        raise RuntimeError(f"Sensibo svarede HTTP {err.code} på {method} {path}") from None


def temp_at(history: list[dict], when: datetime) -> float | None:
    """Find den målte temperatur tættest på et tidspunkt i Sensibos historik."""
    best = None
    for point in history:
        t = datetime.fromisoformat(point["time"].replace("Z", "+00:00"))
        diff = abs((t - when).total_seconds())
        if best is None or diff < best[0]:
            best = (diff, point["value"])
    if best and best[0] < 2 * 3600:
        return best[1]
    return None


# --------------------------------------------------------------------------
# Tilstand, log og mail
# --------------------------------------------------------------------------
def load_state() -> dict:
    if STATE_FILE.exists():
        return json.loads(STATE_FILE.read_text())
    return {"alerts_sent": {}}


def save_state(state: dict) -> None:
    # Ryd gamle advarsler (ældre end 30 dage) så filen ikke vokser
    cutoff = (datetime.now(TZ) - timedelta(days=30)).isoformat()
    state["alerts_sent"] = {k: v for k, v in state["alerts_sent"].items() if v > cutoff}
    state["comfort_reached"] = {k: v for k, v in state.get("comfort_reached", {}).items() if v > cutoff}
    state["shutoff_aborted"] = {k: v for k, v in state.get("shutoff_aborted", {}).items() if v > cutoff}
    STATE_FILE.write_text(json.dumps(state, indent=2, ensure_ascii=False))


def append_log(row: dict) -> None:
    new = not LOG_FILE.exists()
    with LOG_FILE.open("a", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(row.keys()))
        if new:
            w.writeheader()
        w.writerow(row)


def send_mail(subject: str, body: str) -> bool:
    """Send mail. Returnerer False hvis det ikke lykkedes - fejler aldrig hele kørslen."""
    user = os.environ.get("GMAIL_USER", "").strip()
    pwd = os.environ.get("GMAIL_APP_PASSWORD", "").replace(" ", "").strip()
    to = os.environ.get("ALERT_TO", "").strip() or user
    if not (user and pwd):
        log("[MAIL IKKE SENDT - GMAIL_USER/GMAIL_APP_PASSWORD mangler]")
        return False
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = user
    msg["To"] = to
    msg.set_content(body)
    try:
        with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=30) as s:
            s.login(user, pwd)
            s.send_message(msg)
    except Exception as err:
        log(f"[MAIL IKKE SENDT - {type(err).__name__}: {err}]")
        return False
    log(f"Mail sendt: {subject}")
    return True


# Sættes til True hvis en advarsel ikke kunne mailes. Så markeres kørslen som
# fejlet i GitHub, og GitHub sender selv en mail til kontoens e-mailadresse.
UNDELIVERED = False


OUTBOX = DATA_DIR / "outbox.json"


def queue_outbox(key: str, message: str) -> bool:
    try:
        DATA_DIR.mkdir(exist_ok=True)
        items = json.loads(OUTBOX.read_text()) if OUTBOX.exists() else []
        items.append({"id": f"{key}@{datetime.now(TZ).isoformat(timespec='minutes')}",
                      "emne": "Hothouse: advarsel fra sommerhuset", "tekst": message})
        OUTBOX.write_text(json.dumps(items[-50:], indent=2, ensure_ascii=False))
        return True
    except Exception as err:
        log(f"Kunne ikke skrive outbox: {err}")
        return False


def alert_once(state: dict, key: str, message: str, dry_run: bool) -> None:
    global UNDELIVERED
    if key in state["alerts_sent"]:
        log(f"(Advarsel allerede sendt: {key})")
        return
    log(f"ADVARSEL: {message}")
    if dry_run:
        log("(DRY_RUN - ingen mail sendt)")
        return
    ok = send_mail("Hothouse: advarsel fra sommerhuset", message +
                   "\n\nTjek Sensibo-appen, og se loggen i GitHub Actions for detaljer.")
    if not ok:
        # Reserve: læg advarslen i data/outbox.json - Google Apps Script henter den og mailer den
        if queue_outbox(key, message):
            log("Advarslen er lagt i data/outbox.json (Apps Script mailer den).")
        else:
            UNDELIVERED = True
            log("::error::Advarsel kunne ikke mailes: " + message)
    # Registreres også ved fejl, så samme advarsel ikke fejler kørslen hver time
    state["alerts_sent"][key] = datetime.now(TZ).isoformat()


# --------------------------------------------------------------------------
# Hovedprogram
# --------------------------------------------------------------------------
def apply_costcutter(state: dict, bookings: list[Booking], now: datetime, temp: float | None) -> None:
    """Sæt start_override på kommende bookinger. Planen fryses når opvarmningen er startet."""
    if os.environ.get("COSTCUTTER", "on").lower() in ("off", "0", "nej"):
        return
    plans = state.setdefault("plan", {})
    for b in bookings:
        if b.kind != "booking" or b.arrival <= now:
            continue
        key = b.arrival.isoformat()
        frozen = plans.get(key)
        if frozen and datetime.fromisoformat(frozen) <= now:      # allerede startet - ændr ikke
            b.start_override = datetime.fromisoformat(frozen)
            continue
        if b.arrival - now > timedelta(hours=PREHEAT_HOURS):
            continue
        try:
            import costcutter
            res = costcutter.plan_start(b.arrival, temp)
        except Exception as err:
            log(f"CostCutter fejlede ({type(err).__name__}: {err}) - bruger {PREHEAT_HOURS} t før ankomst.")
            continue
        if res:
            b.start_override = res[0].astimezone(b.arrival.tzinfo)
            plans[key] = b.start_override.isoformat()
            state.setdefault("plan_info", {})[key] = {"kr_plan": round(res[2], 2), "kr_24t": round(res[3], 2)}
            log(res[1])


def main() -> int:
    dry_run = os.environ.get("DRY_RUN", "").lower() in ("1", "true", "yes", "ja")
    api_key = os.environ.get("SENSIBO_API_KEY", "").strip()
    cal_url = os.environ.get("CALENDAR_ICS_URL", "").strip()
    if not api_key or not cal_url:
        log("Fejl: SENSIBO_API_KEY og CALENDAR_ICS_URL skal være sat som secrets.")
        return 1

    DATA_DIR.mkdir(exist_ok=True)
    state = load_state()
    now = datetime.now(TZ)
    log(f"Tidspunkt: {now:%Y-%m-%d %H:%M} {'(DRY_RUN)' if dry_run else ''}")

    # 1. Kalender
    try:
        bookings = fetch_bookings(cal_url)
    except Exception as err:
        alert_once(state, f"calerror:{now.date()}",
                   f"Kunne ikke hente Google Kalender: {type(err).__name__}. "
                   "Varmepumpen beholder sin nuværende indstilling.", dry_run)
        save_state(state)
        return 1
    upcoming = [b for b in bookings if b.departure > now and b.kind == "booking"]
    for b in bookings:
        if b.kind == "sluk" and b.departure > now:
            log(f"Sluk-periode: {b.arrival:%d-%m-%Y %H:%M} → {b.departure:%d-%m-%Y %H:%M}  ({b.summary})")
    log(f"Kommende/aktuelle bookinger: {len(upcoming)}")
    for b in upcoming[:5]:
        log(f"  - {b.arrival:%d-%m-%Y %H:%M} → {b.departure:%d-%m-%Y %H:%M}  "
            f"(opvarmning fra {b.preheat_start:%d-%m %H:%M})")

    # 2. Sensibo: nuværende tilstand
    try:
        pod = sensibo("GET", f"/pods/{DEVICE_ID}", api_key, "fields=acState,measurements")["result"]
    except Exception as err:
        alert_once(state, f"sensiboerror:{now.date()}",
                   f"Kunne ikke kontakte Sensibo: {err}", dry_run)
        save_state(state)
        return 1
    ac = pod.get("acState") or {}
    m = pod.get("measurements") or {}
    temp = m.get("temperature")
    measured_at_raw = (m.get("time") or {}).get("time")
    measured_at = (datetime.fromisoformat(measured_at_raw.replace("Z", "+00:00")).astimezone(TZ)
                   if measured_at_raw else None)
    log(f"Indetemperatur: {temp} °C (målt {measured_at:%H:%M})" if measured_at else f"Indetemperatur: {temp}")
    log(f"Varmepumpe nu: {'tændt' if ac.get('on') else 'slukket'}, {ac.get('mode')}, "
        f"{ac.get('targetTemperature')} °C")

    # 2b. CostCutter: vælg billigste starttidspunkt (udkoblet med COSTCUTTER=off; ellers reglen PREHEAT_HOURS)
    apply_costcutter(state, bookings, now, temp)

    # 3. Beslutning
    decision = decide(now, bookings)
    reached = False
    if decision.phase == "opvarmning" and decision.booking:
        key = decision.booking.arrival.isoformat()
        if temp is not None and temp >= COMFORT_TEMP:
            state.setdefault("comfort_reached", {}).setdefault(key, now.isoformat())
        reached = key in state.get("comfort_reached", {})
    target = setpoint(decision, temp, reached)
    log(f"Fase: {decision.phase} → mål {decision.target} °C"
        + (f" (boost: pumpen sættes til {target} °C)" if target != decision.target else ""))

    wanted = {"on": True, "mode": "heat", "targetTemperature": target, "temperatureUnit": "C"}
    if decision.phase == "slukket":
        skey = decision.booking.arrival.isoformat()
        aborted = state.setdefault("shutoff_aborted", {})
        if temp is not None and temp < SHUTOFF_MIN_TEMP and skey not in aborted:
            aborted[skey] = now.isoformat()          # husk det: pumpen forbliver tændt resten af perioden
        if skey in aborted:
            log(f"Sluk-periode afbrudt (under {SHUTOFF_MIN_TEMP} °C) - grundvarme resten af perioden.")
            alert_once(state, f"shutoffabort:{skey}",
                       f"Sluk-perioden ({decision.booking.summary}) er afbrudt, fordi indetemperaturen faldt til "
                       f"under {SHUTOFF_MIN_TEMP} °C. Varmepumpen er tændt igen på {BASE_TEMP} °C og forbliver tændt "
                       "resten af perioden.", dry_run)
        else:
            wanted = {"on": False}
    if decision.phase == "tomt" and wanted.get("on") and os.environ.get("COSTCUTTER", "on").lower() not in ("off", "0", "nej"):
        nxt = min((b.arrival for b in bookings if b.kind == "booking" and b.arrival > now), default=None)
        if nxt is None or nxt - now > timedelta(hours=PRICE_STOP_CLEARANCE_H):
            try:
                import costcutter
                stop, why = costcutter.price_stop(now, temp, state.setdefault("pricestop", {}))
                if stop:
                    state["pricestop"].setdefault("first", now.isoformat())
                    log(f"Prisstop: grundvarmen slukket - {why}")
                    wanted = {"on": False}
                elif why:
                    log(f"Prisstop: {why}")
            except Exception as err:
                log(f"Prisstop fejlede ({type(err).__name__}: {err}) - grundvarme som normalt.")
        else:
            state.setdefault("pricestop", {})["stopped"] = False
    hands_off = decision.phase == "udlejet"
    if hands_off:
        wanted = {}                      # under udlejning rører Hothouse ikke varmepumpen
        log("Udlejet: Hothouse styrer ikke varmepumpen (overvåger kun forbindelsen til Sensibo).")
    needs_change = any(ac.get(k) != v for k, v in wanted.items())
    if needs_change:
        new_state = {**ac, **wanted}
        if dry_run:
            log(f"(DRY_RUN) Ville sende til Sensibo: {wanted}")
        else:
            try:
                sensibo("POST", f"/pods/{DEVICE_ID}/acStates", api_key, body={"acState": new_state})
                log("Varmepumpe slukket (sluk-periode/prisstop)" if not wanted["on"] else f"Varmepumpe sat til: heat {target} °C")
            except Exception as err:
                alert_once(state, f"sensiboset:{now.date()}",
                           f"Kunne ikke ændre varmepumpen til {target} °C: {err}", dry_run)
    elif not hands_off:
        log("Varmepumpen står allerede korrekt - ingen ændring.")

    # 4. Advarsler
    temp_start = None
    if decision.phase == "opvarmning" and decision.booking:
        try:
            hist = sensibo("GET", f"/pods/{DEVICE_ID}/historicalMeasurements", api_key, "days=1")
            temp_start = temp_at(hist["result"].get("temperature", []), decision.booking.preheat_start)
        except Exception as err:
            log(f"Kunne ikke hente historik: {err}")
    for key, message in check_alerts(now, decision, temp, temp_start, measured_at):
        alert_once(state, key, message, dry_run)

    # 5. Log til version 2
    if not dry_run:
        append_log({
            "tid": now.isoformat(timespec="minutes"),
            "inde_temp": temp,
            "luftfugtighed": m.get("humidity"),
            "fase": decision.phase,
            "maal_temp": target,
            "pumpe_tilstand_foer": f"{'on' if ac.get('on') else 'off'}/{ac.get('mode')}/{ac.get('targetTemperature')}",
        })
        save_state(state)
    if UNDELIVERED:
        log("Kørslen markeres som fejlet, fordi en advarsel ikke kunne mailes. "
            "Varmestyringen er udført normalt.")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
