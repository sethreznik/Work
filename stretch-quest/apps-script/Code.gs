/**
 * Lift and weight log for Stretch quest. See ../README.md for setup.
 * Works only for requests with the right key. It writes to two places: new rows in the "Lifts" tab,
 * and columns A to E of the weight tab for that date. It never deletes anything, and it replaces a weight only when asked.
 */
const KEY = ''; // updating? put your existing key back here. New? make up a private key, 12+ characters. Never commit it.

const VERSION = 2; // open the web app's address in a browser to see which version is live

const TAB = 'Lifts';
const HEADS = ['Date', 'Exercise', 'Set', 'Weight (lb)', 'Dumbbells', 'Reps', 'Total (lb)', 'ID'];
// the weight tabs, oldest first, by permanent id so they can be renamed; each takes dates from `from` on
const WEIGHT_TABS = [{ gid: 427317326, from: '0000-00-00' }, { gid: 20270101, from: '2027-01-01' }];
const WHEADS = ['Day', 'Date', 'Weight', 'Current loss', 'Rolling Average'];
const DAYS = ['Sunday', 'Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday'];

function json_(obj) {
  return ContentService.createTextOutput(JSON.stringify(obj)).setMimeType(ContentService.MimeType.JSON);
}

function doGet() { return json_({ version: VERSION }); }

function doPost(e) {
  let b;
  try { b = JSON.parse(e.postData.contents); } catch (x) { return json_({ ok: false, error: 'request' }); }
  if (KEY.length < 12) return json_({ ok: false, error: 'setup' });
  if (!b || b.key !== KEY) return json_({ ok: false, error: 'key' });
  const sets = Array.isArray(b.sets) ? b.sets.filter(valid_).slice(0, 500) : [];
  const weights = Array.isArray(b.weights) ? b.weights.filter(validW_).slice(0, 60) : [];

  const lock = LockService.getScriptLock();
  lock.waitLock(10000);
  try {
    const ss = SpreadsheetApp.getActive();
    let s = ss.getSheetByName(TAB);
    if (!s) s = ss.insertSheet(TAB, ss.getNumSheets());
    if (s.getLastRow() === 0) {
      s.getRange(1, 1, 1, HEADS.length).setValues([HEADS]).setFontWeight('bold');
      s.setFrozenRows(1);
    }
    if (s.getRange(1, 1, 1, HEADS.length).getValues()[0].join('|') !== HEADS.join('|')) {
      return json_({ ok: false, error: 'shape' });
    }
    const have = {};
    read_(ss, s).forEach(function (r) { have[r.id] = true; });
    const add = sets.filter(function (r) { const fresh = !have[r.id]; have[r.id] = true; return fresh; });
    if (add.length) {
      const at = s.getLastRow() + 1, need = at + add.length - 1 - s.getMaxRows();
      if (need > 0) s.insertRowsAfter(s.getMaxRows(), need);
      s.getRange(at, 1, add.length, HEADS.length).setValues(add.map(function (r) {
        return [serial_(r.date), r.exercise, r.set, r.weight, r.dumbbells, r.reps, r.weight * r.dumbbells * r.reps, r.id];
      }));
      s.getRange(at, 1, add.length, 1).setNumberFormat('m/d/yy');
      SpreadsheetApp.flush();
    }
    const w = weights_(ss, weights);
    return json_({ ok: true, version: VERSION, weights: w.rows, weightResults: w.results, weightError: w.error, rows: read_(ss, s), url: ss.getUrl() + '#gid=' + s.getSheetId() });
  } finally {
    lock.releaseLock();
  }
}

/* One row per day, laid out like the rows typed by hand:
   loss from the first weight, and the average of the 7 weigh-ins before this one. */
function weights_(ss, list) {
  const out = { rows: [], results: [] };
  WEIGHT_TABS.forEach(function (t, i) {
    const next = WEIGHT_TABS[i + 1];
    const mine = list.filter(function (x) { return x.date >= t.from && (!next || x.date < next.from); });
    const w = weightTab_(ss, t.gid, mine);
    if (w.error && (mine.length || !next)) out.error = w.error;
    out.rows = out.rows.concat(w.rows);
    out.results = out.results.concat(w.results);
  });
  return out;
}

function weightTab_(ss, gid, list) {
  const s = ss.getSheets().filter(function (x) { return x.getSheetId() === gid; })[0];
  if (!s || s.getRange(1, 1, 1, 5).getValues()[0].join('|') !== WHEADS.join('|')) return { rows: [], results: [], error: 'wshape' };
  const tz = ss.getSpreadsheetTimeZone(), rows = [];
  let last = 1;
  s.getRange(2, 1, Math.max(1, s.getLastRow() - 1), 6).getValues().forEach(function (r, i) {
    if (r.some(function (v) { return v !== ''; })) last = i + 2;
    if (r[1] instanceof Date) rows.push({ row: i + 2, date: Utilities.formatDate(r[1], tz, 'yyyy-MM-dd'), weight: typeof r[2] === 'number' ? r[2] : null });
  });
  const results = list.sort(function (a, b) { return a.date < b.date ? -1 : 1; }).map(function (x) {
    const hit = rows.filter(function (r) { return r.date === x.date; }).pop();
    if (hit) {
      if (hit.weight === x.weight) return { date: x.date, status: 'ok' };
      if (hit.weight !== null && x.replace !== true) return { date: x.date, status: 'conflict', weight: hit.weight };
      s.getRange(hit.row, 3).setValue(x.weight);
      hit.weight = x.weight;
      return { date: x.date, status: 'ok' };
    }
    if (rows.some(function (r) { return r.date > x.date; })) return { date: x.date, status: 'older' };
    const n = ++last;
    if (n > s.getMaxRows()) s.insertRowsAfter(s.getMaxRows(), 100);
    const p = x.date.split('-').map(Number);
    s.getRange(n, 1, 1, 3).setValues([[DAYS[new Date(Date.UTC(p[0], p[1] - 1, p[2])).getUTCDay()], serial_(x.date), x.weight]]);
    s.getRange(n, 2).setNumberFormat('m/d/yy');
    if (n > 2) s.getRange(n, 4).setFormula('=$C$2-C' + n);
    if (n > 8) s.getRange(n, 5).setFormula('=AVERAGE(C' + (n - 7) + ':C' + (n - 1) + ')').setNumberFormat('0.0');
    rows.push({ row: n, date: x.date, weight: x.weight });
    return { date: x.date, status: 'ok' };
  });
  return { results: results, rows: rows.filter(function (r) { return r.weight !== null; }).map(function (r) { return { date: r.date, weight: r.weight }; }) };
}

function validW_(r) {
  return r && /^\d{4}-\d\d-\d\d$/.test(r.date) && num_(r.weight, 50, 700);
}

function read_(ss, s) {
  const n = s.getLastRow() - 1, tz = ss.getSpreadsheetTimeZone();
  if (n < 1) return [];
  return s.getRange(2, 1, n, HEADS.length).getValues().filter(function (r) { return r[7]; }).map(function (r) {
    return {
      date: r[0] instanceof Date ? Utilities.formatDate(r[0], tz, 'yyyy-MM-dd') : String(r[0]),
      exercise: String(r[1]), set: Number(r[2]), weight: Number(r[3]), dumbbells: Number(r[4]), reps: Number(r[5]), id: String(r[7])
    };
  });
}

// Sheets day number, so a time zone difference can never shift the date
function serial_(d) {
  const p = d.split('-').map(Number);
  return Math.round((Date.UTC(p[0], p[1] - 1, p[2]) - Date.UTC(1899, 11, 30)) / 864e5);
}

function num_(v, lo, hi) { return typeof v === 'number' && v >= lo && v <= hi; }

function valid_(r) {
  return r && /^r[0-9a-z]{6,40}$/.test(r.id) && /^\d{4}-\d\d-\d\d$/.test(r.date) &&
    /^[A-Z][A-Za-z -]{2,40}$/.test(r.exercise) && num_(r.set, 1, 100) && num_(r.weight, 0.5, 1000) &&
    num_(r.dumbbells, 1, 2) && num_(r.reps, 1, 500);
}
