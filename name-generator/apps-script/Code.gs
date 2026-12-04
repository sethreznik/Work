/**
 * Vote store for the Program Name Generator.
 * Paste this into Extensions → Apps Script of a Google Sheet, then
 * Deploy → New deployment → Web app (Execute as: Me, Who has access: Anyone).
 * Each person's latest vote on a name is one row in the "Votes" tab;
 * the "Summary" tab lists liked names, most likes first.
 */
const VOTES = 'Votes';

function votesSheet_() {
  const ss = SpreadsheetApp.getActive();
  let s = ss.getSheetByName(VOTES);
  if (!s) {
    s = ss.insertSheet(VOTES);
    s.appendRow(['Updated', 'Voter', 'Slug', 'Name', 'Vote']);
    s.setFrozenRows(1);
    const sum = ss.getSheetByName('Summary') || ss.insertSheet('Summary');
    sum.getRange('A1').setFormula(
      '=QUERY(Votes!A2:E,"select D, count(E) where E = 1 group by D order by count(E) desc label D \'Liked name\', count(E) \'Likes\'",0)');
  }
  return s;
}

function json_(obj) {
  return ContentService.createTextOutput(JSON.stringify(obj)).setMimeType(ContentService.MimeType.JSON);
}

function tally_(voter) {
  const values = votesSheet_().getDataRange().getValues().slice(1);
  const rows = {}, mine = {};
  values.forEach(function (r) {
    const v = Number(r[4]), slug = String(r[2]), name = String(r[3]).replace(/^'/, '');
    if (!slug) return;
    if (!rows[slug]) rows[slug] = { slug: slug, name: name, up: 0, down: 0 };
    if (v === 1) rows[slug].up++;
    else if (v === -1) rows[slug].down++;
    if (voter && String(r[1]) === voter && v) mine[slug] = v;
  });
  return { rows: Object.keys(rows).map(function (k) { return rows[k]; }).filter(function (r) { return r.up || r.down; }), mine: mine };
}

function doGet(e) {
  const voter = String((e && e.parameter && e.parameter.voter) || '');
  return json_(tally_(voter));
}

function doPost(e) {
  let b;
  try { b = JSON.parse(e.postData.contents); } catch (x) { return json_({ ok: false, error: 'Bad request' }); }
  const voter = String(b.voter || ''), slug = String(b.slug || ''), vote = Number(b.vote);
  let name = String(b.name || '').replace(/\s+/g, ' ').trim().slice(0, 80);
  if (!/^[A-Za-z0-9-]{4,40}$/.test(voter) || !/^[a-z0-9-]{1,100}$/.test(slug) || [1, 0, -1].indexOf(vote) < 0 || !name) {
    return json_({ ok: false, error: 'Bad request' });
  }
  if (/^[=+\-@]/.test(name)) name = "'" + name; // never let a name run as a formula

  const lock = LockService.getScriptLock();
  lock.waitLock(10000);
  try {
    const s = votesSheet_();
    const data = s.getDataRange().getValues();
    let row = -1;
    for (let i = 1; i < data.length; i++) {
      if (String(data[i][1]) === voter && String(data[i][2]) === slug) { row = i + 1; break; }
    }
    const out = [new Date(), voter, slug, name, vote];
    if (row > 0) s.getRange(row, 1, 1, 5).setValues([out]);
    else if (vote !== 0) s.appendRow(out);
  } finally {
    lock.releaseLock();
  }
  const t = tally_(voter);
  t.ok = true;
  return json_(t);
}
