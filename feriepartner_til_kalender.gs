/**
 * Hothouse - Feriepartner-mails → Google Kalender (version 2)
 *
 * Kører som Google Apps Script på en dedikeret Google-konto, hver time.
 * Læser kun mails, der kommer FRA Feriepartner, og håndterer:
 *
 *   "Ny booking"                    → heldagsbegivenhed "Udlejet <HUS>"
 *   "Info om ændring af kalender"   → heldagsbegivenhed "Ejerophold <HUS>" (spærring)
 *   "Udlejningsoversigt" (PDF)      → opretter manglende bookinger, og giver besked
 *                                     hvis en booking i kalenderen ikke længere står
 *                                     i oversigten (mulig afbestilling)
 *   Mails der ligner en annullering → besked på mail
 *
 * Bookinger der allerede er overstået springes over. Der oprettes aldrig en
 * begivenhed, hvis der allerede ligger en i perioden. Intet slettes automatisk.
 *
 * KRÆVER: Drive API slået til under "Tjenester" (+) i script-editoren
 * (bruges til at læse PDF-oversigten).
 */

// ---------------- INDSTILLINGER ----------------
// CALENDAR_ID ligger i filen config.gs (samme Apps Script-projekt), så denne fil
// kan erstattes uden at kalender-id'et skal sættes ind igen.
const HOUSE = PropertiesService.getScriptProperties().getProperty('HOUSE_ID') || 'HUS1';   // husets id i Feriepartner-mails
const LABEL_NAME = 'Hothouse-behandlet';
const NOTIFY_EMAIL = PropertiesService.getScriptProperties().getProperty('ALERT_TO');
const TITLE_RENTAL = 'Udlejet ' + HOUSE;
const TITLE_OWNER = 'Ejerophold ' + HOUSE;
// -----------------------------------------------

const RE_PERIOD_DASH = /(\d{2})-(\d{2})-(\d{4})\s*-\s*(\d{2})-(\d{2})-(\d{4})/;
const RE_PERIOD_TIL = /(\d{2})-(\d{2})-(\d{4})\s*til\s*(\d{2})-(\d{2})-(\d{4})/i;

/** Hovedfunktion - køres hver time. */
function behandlFeriepartnerMails() {
  koer_('from:feriepartner.dk ' + HOUSE + ' -label:' + LABEL_NAME + ' newer_than:60d');
  try {
    logVarmepumpe();            // log pumpens opvarmningsperioder i kalenderen (titel "Hothouse-log: ...")
  } catch (err) {
    Logger.log('Logning af varmepumpe fejlede: ' + err);
  }
}

/** Kør én gang manuelt for at genbehandle mails, der allerede har etiketten. */
function genbehandlAlle() {
  koer_('from:feriepartner.dk ' + HOUSE + ' newer_than:120d');
}

function koer_(query) {
  const calendar = CalendarApp.getCalendarById(CALENDAR_ID);
  if (!calendar) throw new Error('Kalenderen blev ikke fundet - tjek CALENDAR_ID og deling.');
  const label = GmailApp.getUserLabelByName(LABEL_NAME) || GmailApp.createLabel(LABEL_NAME);
  const threads = GmailApp.search(query, 0, 100);
  let newestOverview = null;

  threads.forEach(function (thread) {
    thread.getMessages().forEach(function (msg) {
      if (!/feriepartner\.dk/i.test(msg.getFrom())) return;      // kun mails FRA Feriepartner
      const subject = msg.getSubject();
      if (/^(re|sv|vs|fw|fwd)\s*:/i.test(subject)) return;        // ikke svar-tråde
      const body = msg.getPlainBody();

      if (/ny booking/i.test(subject + ' ' + body)) {
        const p = findPeriod_(body, RE_PERIOD_DASH);
        if (p) opretHvisLedig_(calendar, TITLE_RENTAL, p, 'Feriepartner-mail: ' + subject);
        else kunneIkkeLaese_(subject, body);

      } else if (/udlejningsoversigt/i.test(subject)) {
        if (!newestOverview || msg.getDate() > newestOverview.getDate()) newestOverview = msg;

      } else if (/spærret for udlejning/i.test(body)) {
        const p = findPeriod_(body, RE_PERIOD_TIL) || findPeriod_(body, RE_PERIOD_DASH);
        if (p) opretHvisLedig_(calendar, TITLE_OWNER, p, 'Ejerspærring: ' + subject);
        else kunneIkkeLaese_(subject, body);

      } else if (/annuller|afbestil|aflys|cancel|ophævet/i.test(subject + ' ' + body)) {
        giv_besked_('Hothouse: mulig annullering fra Feriepartner',
          'Der er kommet en mail fra Feriepartner, der ligner en annullering eller ophævelse:\n\n' +
          'Emne: ' + subject + '\n\n' + body.slice(0, 1500) +
          '\n\nSlet den tilsvarende begivenhed i Google Kalender, så huset ikke varmes op forgæves.');

      } else {
        Logger.log('Ignoreret: ' + subject);
      }
    });
    thread.addLabel(label);
  });

  if (newestOverview) afstemOversigt_(calendar, newestOverview);
}

// ---------------- Hjælpefunktioner ----------------

function findPeriod_(text, re) {
  const m = text.match(re);
  if (!m) return null;
  return {
    start: new Date(+m[3], +m[2] - 1, +m[1]),
    lastDay: new Date(+m[6], +m[5] - 1, +m[4]),
    text: m[0]
  };
}

function endExclusive_(p) {
  return new Date(p.lastDay.getFullYear(), p.lastDay.getMonth(), p.lastDay.getDate() + 1);
}

function iDag_() {
  const n = new Date();
  return new Date(n.getFullYear(), n.getMonth(), n.getDate());
}

function opretHvisLedig_(calendar, title, p, description) {
  if (p.lastDay < iDag_()) {
    Logger.log('Springer over - overstået: ' + p.text);
    return false;
  }
  // Findes der allerede en heldagsbegivenhed, der starter samme dag? (fx oprettet manuelt)
  const same = calendar.getEventsForDay(p.start).filter(function (ev) {
    return ev.isAllDayEvent() && ev.getAllDayStartDate().getTime() === p.start.getTime();
  });
  if (same.length > 0) {
    Logger.log('Springer over - findes allerede ("' + same[0].getTitle() + '"): ' + p.text);
    return false;
  }
  calendar.createAllDayEvent(title, p.start, endExclusive_(p),
    { description: 'Oprettet automatisk af Hothouse. ' + description });
  Logger.log('Oprettet "' + title + '": ' + p.text);
  return true;
}

function kunneIkkeLaese_(subject, body) {
  giv_besked_('Hothouse: kunne ikke læse mail fra Feriepartner',
    'Mailen "' + subject + '" kunne ikke læses automatisk. Opret perioden manuelt i kalenderen.\n\n' +
    body.slice(0, 1500));
}

function giv_besked_(subject, text) {
  MailApp.sendEmail(NOTIFY_EMAIL, subject, text);
  Logger.log('Besked sendt: ' + subject);
}

/** Læs tekst fra en PDF ved at lade Google Drive konvertere den til et Google Doc. */
function pdfTilTekst_(blob) {
  const file = Drive.Files.create(
    { name: 'hothouse-tmp-' + Date.now(), mimeType: 'application/vnd.google-apps.document' },
    blob);
  try {
    return DocumentApp.openById(file.id).getBody().getText();
  } finally {
    Drive.Files.remove(file.id);
  }
}

/** Find alle perioder med status i oversigtens tekst. */
function laesOversigt_(text) {
  const re = /(\d{2})-(\d{2})-(\d{4})\s*-\s*(\d{2})-(\d{2})-(\d{4})\s*([A-Za-zÆØÅæøå]+)?/g;
  const rows = [];
  let m;
  while ((m = re.exec(text)) !== null) {
    rows.push({
      start: new Date(+m[3], +m[2] - 1, +m[1]),
      lastDay: new Date(+m[6], +m[5] - 1, +m[4]),
      status: m[7] || '',
      text: m[0]
    });
  }
  return rows;
}

function afstemOversigt_(calendar, msg) {
  const pdf = msg.getAttachments().filter(function (a) {
    return /pdf/i.test(a.getContentType()) || /\.pdf$/i.test(a.getName());
  })[0];
  if (!pdf) { Logger.log('Oversigt uden PDF: ' + msg.getSubject()); return; }

  const rows = laesOversigt_(pdfTilTekst_(pdf.copyBlob()));
  Logger.log('Oversigt fra ' + msg.getDate() + ': ' + rows.length + ' perioder fundet');
  const today = iDag_();
  const notes = [];
  const listedStarts = {};

  rows.forEach(function (r) {
    listedStarts[r.start.toDateString()] = true;
    if (/^booking$/i.test(r.status)) {
      if (opretHvisLedig_(calendar, TITLE_RENTAL, r, 'Fra udlejningsoversigt')) {
        notes.push('Oprettet manglende booking: ' + r.text);
      }
    } else if (r.lastDay >= today) {
      notes.push('Periode med anden status end "Booking" - tjek den: ' + r.text);
    }
  });

  // Bookinger i kalenderen, der fandtes da oversigten blev lavet, men ikke står i den
  const future = calendar.getEvents(today, new Date(today.getFullYear() + 2, 0, 1));
  future.forEach(function (ev) {
    if (ev.getTitle() !== TITLE_RENTAL) return;
    if (ev.getDateCreated() > msg.getDate()) return;   // oprettet efter oversigten
    if (!listedStarts[ev.getAllDayStartDate().toDateString()]) {
      notes.push('Står i kalenderen, men IKKE i oversigten (mulig afbestilling): ' +
        ev.getAllDayStartDate().toLocaleDateString('da-DK'));
    }
  });

  if (notes.length) {
    giv_besked_('Hothouse: afstemning med udlejningsoversigt',
      'Udlejningsoversigten fra ' + msg.getDate().toLocaleDateString('da-DK') +
      ' er sammenlignet med kalenderen:\n\n- ' + notes.join('\n- ') +
      '\n\nIntet er slettet automatisk.');
  }
}

// ---------------- Log af varmepumpen i kalenderen ----------------
//
// Opretter en begivenhed i booking-kalenderen for hver periode, hvor varmepumpen
// er sat til andet end grundvarme (fx boost 25 °C eller 22 °C), eller er slukket.
// Titlen starter ALTID med LOG_PREFIX ("Hothouse-log:"). Det er sådan hothouse.py
// kan se, at det er en log og ikke en booking - ændr ikke præfikset det ene sted
// uden at ændre det i hothouse.py også.
//
// Kræver Sensibo API-nøglen som script-egenskab: Projektindstillinger (tandhjul)
// → Script-egenskaber → Tilføj: SENSIBO_API_KEY = <nøglen>

const DEVICE_ID = PropertiesService.getScriptProperties().getProperty('SENSIBO_DEVICE_ID');
const BASE_TEMP = 18;
const LOG_PREFIX = 'Hothouse-log: ';

function logVarmepumpe() {
  const props = PropertiesService.getScriptProperties();
  const key = props.getProperty('SENSIBO_API_KEY');
  if (!key) { Logger.log('SENSIBO_API_KEY mangler i script-egenskaber - springer logning over.'); return; }

  const cal = CalendarApp.getCalendarById(CALENDAR_ID);

  const url = 'https://home.sensibo.com/api/v2/pods/' + DEVICE_ID + '/acStates?limit=40&apiKey=' + key;
  const result = JSON.parse(UrlFetchApp.fetch(url).getContentText()).result || [];
  const changes = result
    .filter(function (e) { return (e.status || 'Success') === 'Success' && e.acState && e.time; })
    .map(function (e) { return { t: new Date(e.time.time || e.time), ac: e.acState }; })
    .sort(function (a, b) { return a.t - b.t; });

  let last = Number(props.getProperty('LAST_CHANGE_MS') || 0);
  let openId = props.getProperty('OPEN_EVENT_ID') || '';
  let openTitle = props.getProperty('OPEN_TITLE') || '';

  changes.forEach(function (c) {
    if (c.t.getTime() <= last) return;
    last = c.t.getTime();
    const title = logTitel_(c.ac);
    if (title === openTitle) return;                       // samme tilstand - ingen ny periode

    if (openId) {                                          // afslut forrige periode
      const prev = cal.getEventById(openId);
      if (prev) prev.setTime(prev.getStartTime(), c.t);
    }
    openId = ''; openTitle = title;
    if (title) {                                           // start ny periode (ikke for grundvarme)
      const ev = cal.createEvent(title, c.t, new Date(Math.max(Date.now(), c.t.getTime() + 60000)),
        { description: 'Logget af Hothouse. Indstilling: ' + JSON.stringify(c.ac) });
      openId = ev.getId();
      Logger.log('Log: ' + title + ' fra ' + c.t);
    } else {
      Logger.log('Log: grundvarme fra ' + c.t);
    }
  });

  if (openId) {                                            // forlæng igangværende periode til nu
    const ev = cal.getEventById(openId);
    if (ev && ev.getEndTime() < new Date()) ev.setTime(ev.getStartTime(), new Date());
  }
  props.setProperties({ LAST_CHANGE_MS: String(last), OPEN_EVENT_ID: openId, OPEN_TITLE: openTitle });
}

/** Titel for en pumpe-indstilling. Tom streng = grundvarme (logges ikke). */
function logTitel_(ac) {
  if (!ac.on) return LOG_PREFIX + 'Varmepumpe slukket';
  const t = ac.targetTemperature;
  if (ac.mode === 'heat' && t === BASE_TEMP) return '';
  if (ac.mode === 'heat' && t > 22) return LOG_PREFIX + 'Boost ' + t + ' °C';
  if (ac.mode === 'heat') return LOG_PREFIX + 'Varme ' + t + ' °C';
  return LOG_PREFIX + ac.mode + ' ' + t + ' °C';
}

// ---------------- Opsætning ----------------

/** Kør ÉN gang: starter den automatiske kørsel hver time. */
function opsaetTimeligKoersel() {
  ScriptApp.getProjectTriggers().forEach(function (t) {
    if (t.getHandlerFunction() === 'behandlFeriepartnerMails') ScriptApp.deleteTrigger(t);
  });
  ScriptApp.newTrigger('behandlFeriepartnerMails').timeBased().everyHours(1).create();
  Logger.log('Timelig kørsel oprettet.');
}

// ---------------- Engangs-påmindelse (kan slettes bagefter) ----------------
