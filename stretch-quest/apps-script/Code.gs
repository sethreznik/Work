/**
 * Lift log for Stretch quest. See ../README.md for setup.
 * Reads and writes the "Lifts" tab only, and only for requests with the right key.
 */
const KEY = ''; // make up a private key, 12+ characters. Never commit it.

const TAB = 'Lifts';
const HEADS = ['Date', 'Exercise', 'Set', 'Weight (lb)', 'Dumbbells', 'Reps', 'Total (lb)', 'ID'];

function json_(obj) {
  return ContentService.createTextOutput(JSON.stringify(obj)).setMimeType(ContentService.MimeType.JSON);
}

function doPost(e) {
  let b;
  try { b = JSON.parse(e.postData.contents); } catch (x) { return json_({ ok: false, error: 'request' }); }
  if (KEY.length < 12) return json_({ ok: false, error: 'setup' });
  if (!b || b.key !== KEY) return json_({ ok: false, error: 'key' });
  const sets = Array.isArray(b.sets) ? b.sets.filter(valid_).slice(0, 500) : [];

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
    return json_({ ok: true, rows: read_(ss, s), url: ss.getUrl() + '#gid=' + s.getSheetId() });
  } finally {
    lock.releaseLock();
  }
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
