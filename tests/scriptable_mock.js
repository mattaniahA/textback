// Runs TextBack.scriptable.js in Node with the Scriptable APIs mocked.
//   node tests/scriptable_mock.js                  # self-tests
//   node tests/scriptable_mock.js --act <iCloudDir> <key> <done|snooze7|ignore>
//     taps that action in the in-app list, writing textback-actions.json into
//     <iCloudDir> (used by tests/test_textback.py for the Mac <-> phone contract)
"use strict";
const fs = require("fs");
const path = require("path");
const os = require("os");
const crypto = require("crypto");
const assert = require("assert");

const SRC = fs.readFileSync(path.join(__dirname, "..", "TextBack.scriptable.js"), "utf8");
const AsyncFunction = Object.getPrototypeOf(async function () {}).constructor;

function fileManager(dir) {
  fs.mkdirSync(dir, { recursive: true });
  return {
    documentsDirectory: () => dir,
    joinPath: (a, b) => path.join(a, b),
    fileExists: p => fs.existsSync(p),
    readString: p => fs.readFileSync(p, "utf8"),
    writeString: (p, s) => fs.writeFileSync(p, s),
    downloadFileFromiCloud: async () => {},
  };
}

async function run(opts) {
  const o = Object.assign({ config: { runsInApp: true }, query: {}, alertChoices: [], selectRows: [] }, opts);
  const out = { notifications: [], widget: null, tables: [], alerts: [], opened: [], shortcut: null };

  class Notification {
    constructor() { this.actions = []; out.notifications.push(this); }
    addAction(title, url) { this.actions.push([title, url]); }
    async schedule() { this.scheduled = true; }
  }
  class Alert {
    constructor() { this.actions = []; out.alerts.push(this); }
    addAction(t) { this.actions.push(t); }
    addDestructiveAction(t) { this.actions.push(t); }
    addCancelAction(t) { this.cancel = t; }
    async presentSheet() {
      const want = o.alertChoices.shift();
      const i = this.actions.indexOf(want);
      assert(want === undefined || i >= 0, `no alert action "${want}" in ${JSON.stringify(this.actions)}`);
      return i;
    }
    async presentAlert() { return -1; }
  }
  class UITableRow {
    constructor() { this.texts = []; }
    addText(t, s) { const x = { t, s, rightAligned() {} }; this.texts.push(x); return x; }
  }
  class UITable {
    constructor() { this.rows = []; out.tables.push(this); }
    addRow(r) { this.rows.push(r); }
    removeAllRows() { this.rows = []; }
    reload() {}
    async present() {
      for (const name of o.selectRows) {
        const r = this.rows.find(x => !x.isHeader && x.texts[0].t.startsWith(name));
        assert(r, "no list row for " + name);
        await r.onSelect();
      }
    }
  }
  class Stack {
    constructor(rec) { this.rec = rec; }
    addText(t) { this.rec.push(t); return { centerAlignText() {} }; }
    addSpacer() {}
    centerAlignContent() {}
    addStack() { return new Stack(this.rec); }
  }
  class ListWidget extends Stack {
    constructor() { const rec = []; super(rec); this.texts = rec; }
    setPadding() {}
  }
  function Color() {}
  Color.dynamic = () => ({});
  const Font = new Proxy({}, { get: () => () => ({}) });
  const Script = {
    name: () => "Text Back",
    setWidget: w => { out.widget = w; },
    complete() {},
    setShortcutOutput: s => { out.shortcut = s; },
  };
  const FileManager = { iCloud: () => fileManager(o.icloudDir), local: () => fileManager(o.localDir) };
  const UUID = { string: () => crypto.randomUUID().toUpperCase() };
  const Safari = { open: u => out.opened.push(u) };
  const args = { queryParameters: o.query };

  const names = ["FileManager", "Notification", "Alert", "UITable", "UITableRow", "ListWidget", "Color",
    "Font", "Script", "config", "args", "UUID", "Safari"];
  await new AsyncFunction(...names, SRC)(FileManager, Notification, Alert, UITable, UITableRow, ListWidget,
    Color, Font, Script, o.config, args, UUID, Safari);
  return out;
}

// ---------------------------------------------------------------- self-tests
function tmp() { return fs.mkdtempSync(path.join(os.tmpdir(), "tb-scriptable-")); }
function summary(people) {
  return { generated_at: new Date().toISOString(), count: people.length, people };
}
const alice = { key: "c000000000001", name: "Alice", last_rowid: 10, waiting: "2 days", question: true, link: "sms:+1" };
const bob = { key: "c000000000002", name: "Bob", last_rowid: 20, waiting: "1 day", question: false, link: "imessage:b@x" };

function writeSummary(dir, people) {
  fs.writeFileSync(path.join(dir, "textback.json"), JSON.stringify(summary(people)));
}
const readActions = dir => JSON.parse(fs.readFileSync(path.join(dir, "textback-actions.json"), "utf8")).actions;
const readHidden = dir => JSON.parse(fs.readFileSync(path.join(dir, "textback-hidden.json"), "utf8"));

const tests = {
  async "Done in the list queues an action and hides the row"() {
    const ic = tmp(), lo = tmp();
    writeSummary(ic, [alice, bob]);
    const out = await run({ icloudDir: ic, localDir: lo, selectRows: ["Alice"], alertChoices: ["Done (handled it)"] });
    const acts = readActions(ic);
    assert.strictEqual(acts.length, 1);
    assert.strictEqual(acts[0].key, alice.key);
    assert.strictEqual(acts[0].action, "done");
    assert.strictEqual(acts[0].rowid, 10);
    assert.match(acts[0].id, /^[0-9A-F-]{36}$/);
    assert.ok(readHidden(lo)[alice.key]);
    const rows = out.tables[0].rows.filter(r => !r.isHeader).map(r => r.texts[0].t);
    assert.deepStrictEqual(rows, ["Bob"]);
    assert.match(out.tables[0].rows[0].texts[0].t, /^1 to text back/);
  },

  async "widget hides locally done people and recounts"() {
    const ic = tmp(), lo = tmp();
    writeSummary(ic, [alice, bob]);
    await run({ icloudDir: ic, localDir: lo, selectRows: ["Alice"], alertChoices: ["Done (handled it)"] });
    const out = await run({ icloudDir: ic, localDir: lo, config: { runsInWidget: true, widgetFamily: "medium" } });
    assert.ok(out.widget.texts.includes("1"), JSON.stringify(out.widget.texts));
    assert.ok(!out.widget.texts.includes("Alice"));
    assert.ok(out.widget.texts.includes("Bob"));
  },

  async "a newer message from them brings the person back and clears the local hide"() {
    const ic = tmp(), lo = tmp();
    writeSummary(ic, [alice]);
    await run({ icloudDir: ic, localDir: lo, selectRows: ["Alice"], alertChoices: ["Done (handled it)"] });
    writeSummary(ic, [Object.assign({}, alice, { last_rowid: 11 })]);
    const out = await run({ icloudDir: ic, localDir: lo, config: { runsInWidget: true, widgetFamily: "medium" } });
    assert.ok(out.widget.texts.includes("Alice"));
    assert.deepStrictEqual(readHidden(lo), {});
  },

  async "the local hide is dropped once the Mac's list no longer has them"() {
    const ic = tmp(), lo = tmp();
    writeSummary(ic, [alice, bob]);
    await run({ icloudDir: ic, localDir: lo, selectRows: ["Alice"], alertChoices: ["Snooze 1 week"] });
    assert.strictEqual(readActions(ic)[0].action, "snooze");
    const until = new Date(readActions(ic)[0].until).getTime();
    assert.ok(Math.abs(until - (Date.now() + 7 * 864e5)) < 60e3);
    writeSummary(ic, [bob]);
    await run({ icloudDir: ic, localDir: lo, config: { runsInWidget: true } });
    assert.deepStrictEqual(readHidden(lo), {});
  },

  async "a missing summary keeps local hides"() {
    const ic = tmp(), lo = tmp();
    writeSummary(ic, [alice]);
    await run({ icloudDir: ic, localDir: lo, selectRows: ["Alice"], alertChoices: ["Ignore for good"] });
    fs.unlinkSync(path.join(ic, "textback.json"));
    await run({ icloudDir: ic, localDir: lo, config: { runsInWidget: true } });
    assert.ok(readHidden(lo)[alice.key]);
  },

  async "notification for one new person has Done and Snooze buttons"() {
    const ic = tmp(), lo = tmp();
    writeSummary(ic, [bob]);
    await run({ icloudDir: ic, localDir: lo, config: {} });  // first run only records who's waiting
    writeSummary(ic, [alice, bob]);
    const h = new Date().getHours();
    const out = await run({ icloudDir: ic, localDir: lo, config: {} });
    if (h >= 22 || h < 9) return; // quiet hours: nothing is shown, by design
    assert.strictEqual(out.notifications.length, 1);
    const acts = out.notifications[0].actions;
    assert.deepStrictEqual(acts.map(a => a[0]), ["Done", "Snooze 3 days"]);
    assert.strictEqual(acts[0][1], "scriptable:///run/Text%20Back?action=done&key=" + alice.key);
  },

  async "a notification button (URL action) queues it"() {
    const ic = tmp(), lo = tmp();
    writeSummary(ic, [alice, bob]);
    const out = await run({ icloudDir: ic, localDir: lo, query: { action: "snooze", choice: "3", key: bob.key } });
    const a = readActions(ic);
    assert.strictEqual(a.length, 1);
    assert.strictEqual(a[0].key, bob.key);
    assert.ok(Math.abs(new Date(a[0].until).getTime() - (Date.now() + 3 * 864e5)) < 60e3);
    assert.match(out.tables[0].rows[0].texts[0].s, /Snoozed Bob/);
    assert.strictEqual(out.notifications.length, 0);
  },

  async "the phone prunes its own actions older than 14 days"() {
    const ic = tmp(), lo = tmp();
    writeSummary(ic, [alice]);
    const old = { id: "OLD", key: alice.key, action: "ignore", at: new Date(Date.now() - 15 * 864e5).toISOString() };
    const recent = { id: "NEW", key: bob.key, action: "ignore", at: new Date(Date.now() - 864e5).toISOString() };
    fs.writeFileSync(path.join(ic, "textback-actions.json"), JSON.stringify({ version: 1, actions: [old, recent] }));
    await run({ icloudDir: ic, localDir: lo, selectRows: ["Alice"], alertChoices: ["Done (handled it)"] });
    assert.deepStrictEqual(readActions(ic).map(a => a.id).slice(0, 1), ["NEW"]);
    assert.strictEqual(readActions(ic).length, 2);
  },

  async "small widget opens the list"() {
    const ic = tmp(), lo = tmp();
    writeSummary(ic, [alice]);
    const out = await run({ icloudDir: ic, localDir: lo, config: { runsInWidget: true, widgetFamily: "small" } });
    assert.strictEqual(out.widget.url, "scriptable:///run/Text%20Back");
  },

  async "small widget lists up to four names with short ages"() {
    const ic = tmp(), lo = tmp();
    const people = ["A", "B", "C", "D", "E"].map((n, i) =>
      ({ key: "c00000000001" + i, name: n, last_rowid: i + 1, waiting: ["3 weeks", "5 days", "2 hr", "10 min", "1 day"][i] }));
    writeSummary(ic, people);
    const out = await run({ icloudDir: ic, localDir: lo, config: { runsInWidget: true, widgetFamily: "small" } });
    for (const n of ["A", "B", "C", "D"]) assert.ok(out.widget.texts.includes(n), n);
    assert.ok(!out.widget.texts.includes("E"));
    for (const a of ["3w", "5d", "2h", "10m"]) assert.ok(out.widget.texts.includes(a), a);
  },
};

async function selfTest() {
  let failed = 0;
  for (const [name, fn] of Object.entries(tests)) {
    try { await fn(); console.log("ok   " + name); }
    catch (e) { failed++; console.log("FAIL " + name + "\n     " + (e.stack || e)); }
  }
  console.log(failed ? `${failed} failed` : `all ${Object.keys(tests).length} passed`);
  process.exit(failed ? 1 : 0);
}

async function act(icloudDir, key, which) {
  const data = JSON.parse(fs.readFileSync(path.join(icloudDir, "textback.json"), "utf8"));
  const p = data.people.find(x => x.key === key);
  assert(p, "no person " + key);
  const choice = { done: "Done (handled it)", snooze7: "Snooze 1 week", ignore: "Ignore for good" }[which];
  await run({ icloudDir, localDir: tmp(), selectRows: [p.name], alertChoices: [choice] });
}

if (process.argv[2] === "--act") act(process.argv[3], process.argv[4], process.argv[5]).catch(e => { console.error(e); process.exit(1); });
else selfTest();
