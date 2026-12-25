# Hothouse

![Hothouse – arkitektur](docs/hothouse-arkitektur.svg)

**Automatic heating control for a holiday rental house, reacts on bookings and electricity prices.**
Python (standard library only), GitHub Actions and Google Apps Script. Built together with Claude as a way to learn
by doing. *(English summary below; the code comments and documentation are in Danish.)*

> Dette er den offentlige udgave. Den indeholder kun kode, tests og syntetiske demodata. Den rigtige installation
> (data, tidsplan, hemmeligheder og husets identitet) ligger i et privat repository.

![Demo: temperaturer, elpris og eludgift pr. døgn](docs/demo-chart.svg)

*Syntetisk demo: indetemperatur, pumpens tilstand (grøn = boost/opvarmning, grå = grundvarme, rød = slukket), elpris pr. time og eludgift pr. døgn.*

## Problemet

Et udlejningshus skal være 22 °C, når lejerne ankommer, ellers skal udlejer give en dags leje i kompensation. Resten af
tiden skal huset bare ikke fryse. En varmepumpe (Sensibo) kan styres via et API, men hvornår skal den starte?

## Sådan virker det

```
Feriepartner-mails ──► Apps Script ──► Google Kalender ──► hothouse.py ──► Sensibo API ──► varmepumpe
                       (mail → kalender)   (bookinger)      (GitHub Actions)
                                                                │
                              Energi Data Service (spotpris, nettarif)  ·  Eloverblik (forbrug)
```

Den faste takt kommer fra **Google Apps Script**, ikke fra GitHubs egen tidsplan (som kom op til 3 timer for sent):
`hothouse_trigger.gs` starter GitHub Actions-workflowet hver time via GitHub API'et (`workflow_dispatch`). GitHubs egen
`schedule` er kun en reserve, og samtidige kørsler står i kø efter hinanden. Alle Python-scripts kører som trin i
GitHub Actions-workflowet; Apps Script bestemmer kun, *hvornår* det starter.

| Fil | Rolle |
|---|---|
| `feriepartner_til_kalender.gs` | Apps Script: læser bookingmails og PDF-oversigter og lægger dem i en kalender; logger pumpens opvarmningsperioder |
| `hothouse_trigger.gs` | Apps Script: fast taktgiver hver time (GitHubs egen tidsplan kom op til 3 timer for sent) og mail-postkasse til advarsler |
| `hothouse.py` | Startes af Apps Script. Styringen: bookinger → fase (opvarmning / udlejet / tomt / slukket) → indstilling af pumpen. Advarsler kun når noget er galt |
| `collect.py`, `heatmodel.py`, `cooling.py` | Data fra Sensibo og vejret; model for hvor hurtigt huset varmes op og afkøles (Newtons afkølingslov) |
| `prices.py`, `tariffs.py`, `eloverblik.py` | Spotpris, nettarif og målt timeforbrug |
| `costcutter.py` | Kaldes af `hothouse.py` (og kører som eget rapporttrin i workflowet): vælger det billigste starttidspunkt for opvarmningen og slukker grundvarmen ved høje priser (se CostCutter) |
| `savings.py`, `chart.py` | Besparelsesrapport og grafer |
| `docs/hothouse.workflow.example.yml` | Eksempel på workflowet (startes af `workflow_dispatch` fra Apps Script, `schedule` som reserve) |

## CostCutter

`costcutter.py` bruges af `hothouse.py` ved hver kørsel (hver time, startet af Apps Script). Den styrer tre ting og kan
slås fra med miljøvariablen `COSTCUTTER=off`:

1. **Billigste starttidspunkt for opvarmning.** Fra 24 timer før ankomst vælger den det billigste starttidspunkt, hvor huset
   stadig er klar mindst `MARGIN_H` (2 t) før ankomst. Opvarmningstiden er målt og skaleres efter husets temperatur.
   `DELAY_H` (2 t) er luft til forsinkede kørsler; med Apps Script som taktgiver kommer kørslerne ca. hver time,
   så den luft er rigelig. Planen fryses, når opvarmningen er startet. Mangler priser eller målinger, bruges reglen
   "start 24 timer før".
2. **Spidslast-stop.** Uden booking inden for 30 timer slukkes grundvarmen i de dyre nettarif-timer (læses fra tarifdata), hvis huset er mindst 17,0 °C. Tænder igen under 16,0 °C eller når spidsen slutter.
3. **Prisstop.** Uden booking inden for 30 timer slukkes grundvarmen, når timeprisen er mindst 1,5 x 14-dages-gennemsnittet og
   huset er mindst 17 °C. Den tændes igen under 1,25 x gennemsnittet (hysterese) eller hvis huset kommer under 16,5 °C.

**Under udlejning styrer Hothouse ikke varmepumpen.** Fra ankomst til afrejse sendes ingen kommandoer; der kommer kun besked,
hvis forbindelsen til Sensibo er tabt. Prisen pr. kWh er (spot + elselskabets tillæg + nettarif + system-/transmissionstarif
+ elafgift) x moms; forbruget måles via Eloverblik. Besparelserne i rapporten er estimater og er mærket som sådan.

## Designvalg, jeg er stolt af

- **Alarmer kun ved fejl.** Intet at kvittere for, når alt går som det skal.
- **Sikker standard.** Hvis priser, kalender eller målinger mangler, falder styringen tilbage til en simpel regel (start 24 timer før).
  Under en udlejning rører systemet ikke pumpen, og det overvåger kun forbindelsen.
- **Hysterese og "sticky" afbrydelser**, så pumpen ikke svinger mellem to tilstande, og en sikkerhedsafbrydelse ikke fortrydes af sig selv.
- **Rene beslutningsfunktioner med tests** (`decide`, `setpoint`, `price_stop`, `best_start`), så logikken kan testes uden netværk.
- **Skyggetilstand først.** CostCutter regnede i flere dage uden at styre noget, før den fik lov at styre.
- **Estimater er mærket som estimater.** Besparelsesrapporten siger hvad der er målt, og hvad der er modelleret.

## Kom i gang

```bash
python -m unittest                  # kør testene (43 stk.)
python demo/make_demo_data.py       # tegn demografer med syntetiske data
```

Konfiguration sker via miljøvariabler/secrets (ingen er med i koden): `SENSIBO_API_KEY`, `SENSIBO_DEVICE_ID`, `CALENDAR_ICS_URL`,
`ELOVERBLIK_TOKEN`, `ELOVERBLIK_CITY`, `GRID_OWNER`, `LATITUDE`, `LONGITUDE`, `SURCHARGE`, `GMAIL_USER`, `GMAIL_APP_PASSWORD`, `ALERT_TO`.
Apps Script-filerne konfigureres med script-egenskaber (se kommentarerne øverst i hver fil).

![Demo: husets afkøling](docs/demo-cooling.svg)

*Syntetisk demo: modellen af husets isoleringsevne, beregnet ud fra perioder hvor pumpen er slukket.*

## English summary

Hothouse heats a rental house so it is 22 °C when guests arrive and keeps a low standby temperature otherwise.
Bookings arrive by email, an Apps Script turns them into calendar events, and a Python job on GitHub Actions
drives the heat pump through the Sensibo API. A second layer ("CostCutter") uses spot prices, grid tariffs and
measured hourly consumption (Eloverblik) to pick the cheapest start time for pre-heating, and to switch the standby
heat off during price spikes when no booking is near. Design goals: alerts only when something is wrong, safe
fallbacks, no control during a stay, and pure, tested decision functions. All data in this repository is synthetic.
