// Text Back: iPhone widget + notifications for Scriptable (free app).
// Reads textback.json that textback.py on your Mac writes to
// iCloud Drive > Scriptable. Done / Snooze / Ignore taps are queued in
// textback-actions.json in the same folder; the Mac applies them on its next
// run (right away if it's awake, or when it wakes up). Nothing else is sent anywhere.
//
// Setup: in Scriptable tap +, paste this, name it "Text Back".
// Add a Scriptable widget (home screen or lock screen), long-press > Edit
// Widget > Script: Text Back. See README for the optional Shortcuts trigger.

// ---- settings ----
const NOTIFY = true;          // pop-up when someone new is waiting
const QUIET_START = 22;       // no pop-ups from 10 PM...
const QUIET_END = 9;          // ...until 9 AM (they wait, they aren't dropped)
const STALE_HOURS = 30;       // warn if the Mac hasn't updated in this long
const MAX_ROWS = { small: 4, medium: 3, large: 8 };
const KEEP_ACTION_DAYS = 14;  // the phone prunes its own queued actions after this

// ---- files ----
const icloud = FileManager.iCloud();
const local = FileManager.local();
const summaryPath = icloud.joinPath(icloud.documentsDirectory(), "textback.json");
const actionsPath = icloud.joinPath(icloud.documentsDirectory(), "textback-actions.json");
const hiddenPath = local.joinPath(local.documentsDirectory(), "textback-hidden.json");
const seenPath = local.joinPath(local.documentsDirectory(), "textback-notified.json");
const RUN_URL = "scriptable:///run/" + encodeURIComponent(Script.name());

function readJSON(fm, p, fallback) {
  try { return fm.fileExists(p) ? JSON.parse(fm.readString(p)) : fallback; } catch (e) { return fallback; }
}

let data = null;
try {
  if (icloud.fileExists(summaryPath)) {
    await icloud.downloadFileFromiCloud(summaryPath);
    data = JSON.parse(icloud.readString(summaryPath));
  }
} catch (e) {
  data = null;
}

const hoursOld = data ? (Date.now() - new Date(data.generated_at).getTime()) / 36e5 : null;
const stale = hoursOld !== null && hoursOld > STALE_HOURS;

// ---- local hiding: the phone hides people at once, before the Mac catches up ----
// key -> {action, rowid?, until?, at}. Same rules as the Mac: done hides while
// last_rowid <= rowid, snooze until the date, ignore for good.
let hidden = readJSON(local, hiddenPath, {});

function hides(entry, p) {
  if (!entry) return false;
  if (entry.action === "ignore") return true;
  if (entry.action === "snooze") return new Date(entry.until).getTime() > Date.now();
  if (entry.action === "done") return typeof p.last_rowid === "number" && p.last_rowid <= entry.rowid;
  return false;
}

function pruneHidden() {
  // Once the Mac's list no longer has the person, the Mac has it handled. If they're
  // back with a newer message, or a snooze ran out, the local entry has done its job.
  if (!data) return; // couldn't read the Mac's list: keep everything for now
  const people = data.people;
  const next = {};
  for (const key of Object.keys(hidden)) {
    const p = people.find(x => x.key === key);
    if (p && hides(hidden[key], p)) next[key] = hidden[key];
  }
  hidden = next;
  local.writeString(hiddenPath, JSON.stringify(hidden));
}

function visiblePeople() {
  return data ? data.people.filter(p => !hides(hidden[p.key], p)) : [];
}

function visibleCount() {
  if (!data) return null;
  return Math.max(0, data.count - (data.people.length - visiblePeople().length));
}

// ---- the action queue (this phone is its only writer; the Mac only reads it) ----
function snoozeUntil(choice) {
  const t = new Date();
  if (choice === "tonight") {
    if (t.getHours() >= 18) { t.setDate(t.getDate() + 1); t.setHours(9, 0, 0, 0); }
    else t.setHours(19, 0, 0, 0);
    return t;
  }
  return new Date(t.getTime() + Number(choice) * 864e5);
}
const tonightLabel = () => (new Date().getHours() >= 18 ? "Snooze until tomorrow" : "Snooze until tonight");

async function queueAction(p, action, choice) {
  if (action === "done" && typeof p.last_rowid !== "number") {
    const a = new Alert();
    a.title = "Update textback on your Mac";
    a.message = "This summary is from an older version that can't mark people done from the phone.";
    a.addCancelAction("OK");
    await a.presentAlert();
    return false;
  }
  const now = new Date();
  const entry = { id: UUID.string(), key: p.key, action: action, at: now.toISOString() };
  if (action === "done") entry.rowid = p.last_rowid;
  if (action === "snooze") entry.until = snoozeUntil(choice).toISOString();

  if (icloud.fileExists(actionsPath)) await icloud.downloadFileFromiCloud(actionsPath);
  const file = readJSON(icloud, actionsPath, { version: 1, actions: [] });
  const cutoff = now.getTime() - KEEP_ACTION_DAYS * 864e5;
  const actions = (Array.isArray(file.actions) ? file.actions : [])
    .filter(e => e && new Date(e.at).getTime() > cutoff);
  actions.push(entry);
  icloud.writeString(actionsPath, JSON.stringify({ version: 1, actions: actions }));

  hidden[p.key] = { action: action, rowid: entry.rowid, until: entry.until, at: entry.at };
  local.writeString(hiddenPath, JSON.stringify(hidden));
  return true;
}

// ---- notifications for people who weren't waiting last time ----
async function notifyNew() {
  if (!NOTIFY || !data) return;
  const firstRun = !local.fileExists(seenPath);
  let seen = [];
  try { if (!firstRun) seen = JSON.parse(local.readString(seenPath)); } catch (e) { seen = []; }

  const people = visiblePeople();
  const keys = people.map(p => p.key);
  const fresh = people.filter(p => !seen.includes(p.key));
  const hour = new Date().getHours();
  const quiet = QUIET_START > QUIET_END
    ? (hour >= QUIET_START || hour < QUIET_END)
    : (hour >= QUIET_START && hour < QUIET_END);

  if (fresh.length && !firstRun) {
    if (quiet) return; // keep them unseen so they notify after quiet hours
    const n = new Notification();
    n.title = fresh.length === 1 ? `Text ${fresh[0].name} back` : `${fresh.length} people to text back`;
    const names = fresh.slice(0, 3).map(p => p.name).join(", ");
    n.body = fresh.length === 1
      ? `Waiting ${fresh[0].waiting}${fresh[0].question ? ", asked you something" : ""}.`
      : `${names}${fresh.length > 3 ? ` and ${fresh.length - 3} more` : ""}.`;
    if (fresh.length === 1) {
      if (fresh[0].link) n.openURL = fresh[0].link;
      const k = encodeURIComponent(fresh[0].key);
      n.addAction("Done", `${RUN_URL}?action=done&key=${k}`);
      n.addAction("Snooze 3 days", `${RUN_URL}?action=snooze&choice=3&key=${k}`);
    } else {
      n.openURL = RUN_URL; // open the list
    }
    n.threadIdentifier = "textback";
    await n.schedule();
  }
  // Remember only who is waiting now, so someone answered and back again notifies again.
  local.writeString(seenPath, JSON.stringify(keys));
}

// ---- widget ----
const ink = Color.dynamic(new Color("#1c1c1e"), new Color("#f2f2f2"));
const mute = Color.dynamic(new Color("#6e6e73"), new Color("#9a9a9f"));
const accent = Color.dynamic(new Color("#b25e00"), new Color("#ffb04d"));
const bg = Color.dynamic(new Color("#f6f5f2"), new Color("#1c1c1e"));

// "3 weeks" -> "3w", "5 days" -> "5d", "2 hr" -> "2h", "10 min" -> "10m"
function shortAge(s) {
  const m = /^(\d+)\s*(\w)/.exec(s || "");
  return m ? m[1] + m[2] : s;
}

function buildWidget() {
  const family = config.widgetFamily || "medium";
  const w = new ListWidget();
  w.refreshAfterDate = new Date(Date.now() + 15 * 60 * 1000);
  const count = visibleCount();
  const people = visiblePeople();

  // Lock screen widgets
  if (family === "accessoryInline") {
    w.addText(count === null ? "Text Back: no data" : `${count} to text back`);
    return w;
  }
  if (family === "accessoryCircular") {
    w.addAccessoryWidgetBackground = true;
    const t = w.addText(count === null ? "?" : String(count));
    t.font = Font.boldSystemFont(22); t.centerAlignText();
    const s = w.addText("text back"); s.font = Font.systemFont(9); s.centerAlignText();
    return w;
  }
  if (family === "accessoryRectangular") {
    const t = w.addText(count === null ? "Text Back" : `${count} to text back`);
    t.font = Font.boldSystemFont(14);
    people.slice(0, 2).forEach(p => {
      const r = w.addText(`${p.name} · ${p.waiting}`);
      r.font = Font.systemFont(12); r.lineLimit = 1;
    });
    return w;
  }

  // Home screen widgets
  w.backgroundColor = bg;
  w.setPadding(14, 14, 12, 14);
  if (!data) {
    const t = w.addText("No data from your Mac yet");
    t.font = Font.semiboldSystemFont(14); t.textColor = ink;
    w.addSpacer(4);
    const s = w.addText("Run textback.py --phone on the Mac");
    s.font = Font.systemFont(11); s.textColor = mute;
    return w;
  }

  const head = w.addStack();
  head.centerAlignContent();
  const n = head.addText(String(count));
  n.font = Font.boldRoundedSystemFont(26); n.textColor = ink;
  head.addSpacer(6);
  const lbl = head.addText(count === 1 ? "person to\ntext back" : "people to\ntext back");
  lbl.font = Font.systemFont(11); lbl.textColor = mute; lbl.lineLimit = 2;
  const small = family === "small";
  w.addSpacer(small ? 6 : 8);

  if (count === 0) {
    const t = w.addText("Nobody waiting. Nice.");
    t.font = Font.systemFont(13); t.textColor = mute;
  }

  const rows = people.slice(0, MAX_ROWS[family] || 3);
  rows.forEach((p, i) => {
    const row = w.addStack();
    row.centerAlignContent();
    if (p.link && family !== "small") row.url = p.link; // tap a row to open that chat
    const name = row.addText(p.name);
    name.font = Font.semiboldSystemFont(small ? 12 : 13); name.textColor = ink; name.lineLimit = 1;
    if (p.question) {
      row.addSpacer(4);
      const q = row.addText("?"); q.font = Font.boldSystemFont(12); q.textColor = accent;
    }
    row.addSpacer();
    // Short ages ("3w") so names get the room on the small widget.
    const age = row.addText(small ? shortAge(p.waiting) : p.waiting);
    age.font = Font.systemFont(small ? 11 : 12); age.textColor = mute;
    if (p.preview && family === "large") {
      const pv = w.addText(p.preview);
      pv.font = Font.systemFont(11); pv.textColor = mute; pv.lineLimit = 1;
    }
    if (i < rows.length - 1) w.addSpacer(family === "large" ? 6 : small ? 3 : 4);
  });
  // Widgets can't run code on tap, so the small one opens the list, where Done/Snooze live.
  if (family === "small") w.url = RUN_URL;

  w.addSpacer();
  const foot = w.addText(stale ? `Mac last updated ${Math.round(hoursOld)} hr ago` : "");
  foot.font = Font.systemFont(9); foot.textColor = stale ? accent : mute;
  return w;
}

// ---- in the app: a tappable list ----
async function chooseAction(p) {
  const a = new Alert();
  a.title = p.name;
  a.message = `Waiting ${p.waiting}${p.question ? " · asked you something" : ""}`;
  const choices = [];
  if (p.link) { a.addAction("Open chat"); choices.push(["open"]); }
  a.addAction("Done (handled it)"); choices.push(["done"]);
  a.addAction(tonightLabel()); choices.push(["snooze", "tonight"]);
  a.addAction("Snooze 3 days"); choices.push(["snooze", "3"]);
  a.addAction("Snooze 1 week"); choices.push(["snooze", "7"]);
  a.addDestructiveAction("Ignore for good"); choices.push(["ignore"]);
  a.addCancelAction("Cancel");
  const i = await a.presentSheet();
  return i >= 0 && i < choices.length ? choices[i] : null;
}

function fillTable(table, note) {
  table.removeAllRows();
  const header = new UITableRow();
  header.isHeader = true;
  const count = visibleCount();
  header.addText(data ? `${count} to text back` : "No data from your Mac yet",
    note || (data ? `Updated ${Math.round(hoursOld * 10) / 10} hr ago · tap a name for Done or Snooze`
      : "Run textback.py --phone on the Mac"));
  table.addRow(header);
  visiblePeople().forEach(p => {
    const r = new UITableRow();
    r.height = 60;
    r.addText(p.name + (p.question ? "  ?" : ""), p.preview || `Waiting ${p.waiting}`);
    const a = r.addText(p.waiting); a.rightAligned(); a.widthWeight = 30;
    r.cellSpacing = 8;
    r.dismissOnSelect = false;
    r.onSelect = async () => {
      const choice = await chooseAction(p);
      if (!choice) return;
      if (choice[0] === "open") { Safari.open(p.link); return; }
      if (await queueAction(p, choice[0], choice[1])) {
        const verb = choice[0] === "done" ? "Done" : choice[0] === "ignore" ? "Ignoring" : "Snoozed";
        fillTable(table, `${verb}: ${p.name}. Your Mac picks this up next time it runs.`);
        table.reload();
      }
    };
    table.addRow(r);
  });
}

async function showList(note) {
  const table = new UITable();
  table.showSeparators = true;
  fillTable(table, note);
  await table.present();
}

// ---- a notification button ran us: scriptable:///run/Text%20Back?action=…&key=… ----
async function runUrlAction(qp) {
  const p = data ? data.people.find(x => x.key === qp.key) : null;
  if (!p) return "Already cleared on your Mac.";
  if (qp.action !== "done" && qp.action !== "snooze") return null;
  const ok = await queueAction(p, qp.action, qp.choice || "3");
  if (!ok) return null;
  return qp.action === "done" ? `Done: ${p.name}.` : `Snoozed ${p.name} for 3 days.`;
}

pruneHidden();
const qp = (typeof args !== "undefined" && args.queryParameters) || {};
if (qp.action && qp.key) {
  const note = await runUrlAction(qp);
  if (config.runsInApp) await showList(note);
} else {
  await notifyNew();
  if (config.runsInWidget || config.runsInAccessoryWidget) {
    Script.setWidget(buildWidget());
  } else if (config.runsInApp) {
    await showList();
  } else {
    // Run from a Shortcuts automation or Siri: notifications above are the point.
    const c = visibleCount();
    Script.setShortcutOutput(data ? `${c} to text back` : "No data from your Mac yet");
  }
}
Script.complete();
