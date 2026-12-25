/**
 * Hothouse - fast taktgiver og mail-postkasse (Google Apps Script).
 *
 *  1. startHothouse()  - hver time: starter GitHub Actions-workflowet "hothouse.yml"
 *                        (GitHubs egen tidsplan kommer ofte 1-3 timer for sent).
 *  2. sendOutbox()     - hver time: henter data/outbox.json fra repoet og mailer nye advarsler.
 *
 * OPSÆTNING (én gang):
 *  a) GitHub -> Settings -> Developer settings -> Fine-grained tokens -> Generate new token.
 *     Kun repository "Hothouse". Permissions: Actions = Read and write, Contents = Read-only.
 *  b) Apps Script -> Projektindstillinger -> Script Properties, tilføj:
 *       GITHUB_TOKEN = <tokenet>      (del det aldrig i chat eller kode)
 *       GITHUB_REPO  = <ejer>/<repo>
 *       ALERT_TO     = <din mailadresse>
 *  c) Kør funktionen installerTriggers() én gang og godkend adgangen.
 */

function prop_(name) {
  return PropertiesService.getScriptProperties().getProperty(name);
}

function gh_(path, options) {
  options = options || {};
  options.headers = Object.assign({
    Authorization: 'Bearer ' + prop_('GITHUB_TOKEN'),
    Accept: 'application/vnd.github+json',
    'X-GitHub-Api-Version': '2022-11-28'
  }, options.headers || {});
  options.muteHttpExceptions = true;
  return UrlFetchApp.fetch('https://api.github.com/repos/' + prop_('GITHUB_REPO') + path, options);
}

/** Mail højst én gang i døgnet pr. type, så en længere fejl ikke giver mailstorm. */
function fejlMail_(type, tekst) {
  var props = PropertiesService.getScriptProperties();
  var key = 'FEJL_' + type;
  var idag = Utilities.formatDate(new Date(), 'Europe/Copenhagen', 'yyyy-MM-dd');
  if (props.getProperty(key) === idag) return;
  props.setProperty(key, idag);
  GmailApp.sendEmail(prop_('ALERT_TO'), 'Hothouse: ' + type, tekst);
}

function startHothouse() {
  var res = gh_('/actions/workflows/hothouse.yml/dispatches', {
    method: 'post',
    contentType: 'application/json',
    payload: JSON.stringify({ ref: 'main', inputs: { dry_run: 'false' } })
  });
  var code = res.getResponseCode();
  if (code !== 204) {
    console.error('Dispatch fejlede: HTTP ' + code + ' ' + res.getContentText().slice(0, 200));
    fejlMail_('kunne ikke starte styringen',
      'Apps Script kunne ikke starte Hothouse på GitHub (HTTP ' + code + '). ' +
      'Tjek at tokenet i Script Properties (GITHUB_TOKEN) ikke er udløbet. ' +
      'GitHubs egen tidsplan kører som reserve ca. hver anden time.');
  }
}

function sendOutbox() {
  var res = gh_('/contents/data/outbox.json', { headers: { Accept: 'application/vnd.github.raw+json' } });
  if (res.getResponseCode() === 404) return;                       // ingen advarsler endnu
  if (res.getResponseCode() !== 200) {
    console.error('Outbox: HTTP ' + res.getResponseCode());
    return;
  }
  var props = PropertiesService.getScriptProperties();
  var sendt = JSON.parse(props.getProperty('OUTBOX_SENDT') || '[]');
  JSON.parse(res.getContentText()).forEach(function (m) {
    if (sendt.indexOf(m.id) !== -1) return;
    GmailApp.sendEmail(prop_('ALERT_TO'), m.emne, m.tekst +
      '\n\nTjek Sensibo-appen, og se loggen i GitHub Actions for detaljer.');
    sendt.push(m.id);
  });
  props.setProperty('OUTBOX_SENDT', JSON.stringify(sendt.slice(-200)));
}

function installerTriggers() {
  ['startHothouse', 'sendOutbox'].forEach(function (navn) {
    ScriptApp.getProjectTriggers().forEach(function (t) {
      if (t.getHandlerFunction() === navn) ScriptApp.deleteTrigger(t);
    });
    ScriptApp.newTrigger(navn).timeBased().everyHours(1).create();
  });
  console.log('Triggers oprettet: startHothouse og sendOutbox, hver time.');
}
