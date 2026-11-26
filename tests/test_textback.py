"""Tests for textback.py against the mock Messages/Contacts databases.

Run with macOS's Python:  /usr/bin/python3 -m unittest discover tests
"""
import contextlib
import datetime as dt
import http.client
import io
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import textback as tb  # noqa: E402

ALICE = "cf7d21cb38e8b"  # Alice Ng, waiting, asked a question; last real rowid 2
HANK = "c106b179627d6"   # Hank Moss, iMessage + SMS merged; last rowid 17
JAY = "cbe1f3e8c6f95"

BASELINE = {  # category of every item the mock DB produces today
    "Lena Ortiz": "main", "Mo Diaz": "main", "Eve Park": "main", "Hank Moss": "main",
    "Dana Cho": "wrapped", "Alice Ng": "main", "Gio Luna": "wrapped", "+17185550106": "unknown",
    "Jay Kim": "main", "72345": "noise", "+12125550199": "noise", "Brunch crew": "group",
    "Ivy Stone": "main",
}


def read(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def quiet(fn, *a, **kw):
    with contextlib.redirect_stdout(io.StringIO()):
        return fn(*a, **kw)


class Base(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="textback-test-")
        subprocess.run([sys.executable, "-I", os.path.join(HERE, "make_fake_db.py"), self.root],
                       check=True, stdout=subprocess.DEVNULL)
        self.phone = os.path.join(self.root, "phone")
        os.makedirs(self.phone)
        self.state_path = os.path.join(self.root, "state.json")

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def argv(self, *extra):
        r = self.root
        return list(extra) + ["--db", r + "/Messages/chat.db", "--contacts-dir", r + "/AB",
                              "--state", self.state_path, "--out", r + "/dash.html", "--phone-dir", self.phone]

    def cli(self, *extra):
        return quiet(tb.main, self.argv(*extra))

    def args(self, *extra):
        return tb.parse(self.argv(*extra))

    def state(self):
        return tb.load_state(self.state_path)

    def visible_names(self):
        items, _ = tb.scan_items(self.args())
        visible, _ = tb.visible_items(items, self.state(), tb.utcnow())
        return {i["name"] for i in visible}

    def add_incoming(self, handle, text):
        """Simulate them texting again (writes only to the mock DB)."""
        con = sqlite3.connect(self.root + "/Messages/chat.db")
        hid = con.execute("SELECT ROWID FROM handle WHERE id=?", (handle,)).fetchone()[0]
        cid = con.execute("SELECT chat_id FROM chat_handle_join WHERE handle_id=?", (hid,)).fetchone()[0]
        when = tb.to_apple(tb.utcnow())
        mid = con.execute("INSERT INTO message(guid,text,handle_id,date,is_from_me,service) VALUES(?,?,?,?,0,'iMessage')",
                          ("NEW-%s" % when, text, hid, when)).lastrowid
        con.execute("INSERT INTO chat_message_join VALUES(?,?,?)", (cid, mid, when))
        con.commit()
        con.close()
        return mid


class ScanAndCli(Base):
    def test_baseline_categories_unchanged(self):
        items, loaded = tb.scan_items(self.args())
        self.assertTrue(loaded)
        self.assertEqual({i["name"]: i["category"] for i in items}, BASELINE)

    def test_cli_matches_apply_action(self):
        self.cli("done", "Alice")
        self.cli("ignore", "Jay")
        expected = tb.load_state("/nonexistent")
        tb.apply_action(expected, ALICE, "done", rowid=2)
        tb.apply_action(expected, JAY, "ignore")
        s = self.state()
        self.assertEqual(s["done"], expected["done"])
        self.assertEqual(s["ignore"], expected["ignore"])
        self.cli("unignore", "Jay")
        self.assertEqual(self.state()["ignore"], [])

    def test_cli_snooze_days(self):
        self.cli("snooze", "Alice", "2")
        until = tb.parse_when(self.state()["snooze"][ALICE])
        self.assertAlmostEqual((until - tb.utcnow()).total_seconds(), 2 * 86400, delta=60)
        self.assertNotIn("Alice Ng", self.visible_names())

    def test_done_comes_back_after_a_newer_message(self):
        self.cli("done", "Alice")
        self.assertNotIn("Alice Ng", self.visible_names())
        self.add_incoming("+19175550101", "hello??")
        items, _ = tb.scan_items(self.args())
        vis, _ = tb.visible_items(items, self.state(), tb.utcnow())
        alice = [i for i in vis if i["key"] == ALICE]
        self.assertEqual(len(alice), 1)
        self.assertEqual(alice[0]["count"], 1)

    def test_wait_counts_from_their_latest_message(self):
        items, _ = tb.scan_items(self.args())
        by = {i["name"]: i for i in items}
        now = tb.utcnow()
        # Alice: "hey!" 4 days ago, the question 3 days ago -> 3 days, still 2 unanswered.
        self.assertAlmostEqual((now - by["Alice Ng"]["waiting_since"]).total_seconds(), 3 * 86400, delta=120)
        self.assertEqual(by["Alice Ng"]["count"], 2)
        # Lena: lease question 50 days ago, "bump" 20 days ago -> 20 days, not 50.
        self.assertAlmostEqual((now - by["Lena Ortiz"]["waiting_since"]).total_seconds(), 20 * 86400, delta=120)
        # Uche's case: they texted again after weeks of quiet -> the clock restarts.
        self.add_incoming("+19175550101", "new topic: are you free friday?")
        items, _ = tb.scan_items(self.args())
        alice = next(i for i in items if i["key"] == ALICE)
        self.assertLess((tb.utcnow() - alice["waiting_since"]).total_seconds(), 120)
        self.assertEqual(tb.human_age(tb.utcnow() - alice["waiting_since"]), "1 min")

    def test_visible_items_does_not_mutate_cached_scan(self):
        items, _ = tb.scan_items(self.args())
        alice = next(i for i in items if i["key"] == ALICE)
        before = dict(alice)
        state = tb.load_state("/nonexistent")
        state["done"][ALICE] = 1  # older than her latest message: still shown, count recomputed
        tb.visible_items(items, state, tb.utcnow())
        self.assertEqual(alice, before)

    def test_static_page_has_no_token_and_phone_summary_has_rowid(self):
        self.cli("--phone")
        page = read(self.root + "/dash.html")
        self.assertNotIn('<meta name="textback-token"', page)
        self.assertIn('data-key="%s"' % ALICE, page)
        summary = json.loads(read(os.path.join(self.phone, "textback.json")))
        alice = next(p for p in summary["people"] if p["key"] == ALICE)
        self.assertEqual(alice["last_rowid"], 2)


class StateLocking(Base):
    def test_concurrent_writers_lose_nothing(self):
        def writer(prefix):
            for n in range(40):
                tb.update_state(self.state_path, lambda s, n=n: s["done"].__setitem__("%s%d" % (prefix, n), n))
        threads = [threading.Thread(target=writer, args=(p,)) for p in "ab"]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(len(self.state()["done"]), 80)


class PhoneQueue(Base):
    def write_actions(self, actions):
        with open(os.path.join(self.phone, "textback-actions.json"), "w") as f:
            json.dump({"version": 1, "actions": actions}, f)

    def action(self, **kw):
        base = {"id": "ID-%s-%s" % (kw.get("key"), kw.get("action")), "at": tb.utcnow().isoformat()}
        base.update(kw)
        return base

    def test_applied_once(self):
        self.write_actions([self.action(key=ALICE, action="done", rowid=2)])
        self.cli()
        self.assertEqual(self.state()["done"][ALICE], 2)
        self.assertNotIn("Alice Ng", self.visible_names())
        # If you undo it on the Mac, the same phone entry must not re-apply.
        tb.update_state(self.state_path, lambda s: s["done"].pop(ALICE))
        self.cli()
        self.assertNotIn(ALICE, self.state()["done"])
        self.assertEqual(len(self.state()["applied"]), 1)

    def test_done_takes_the_max_rowid(self):
        tb.update_state(self.state_path, lambda s: s["done"].__setitem__(ALICE, 5))
        self.write_actions([self.action(key=ALICE, action="done", rowid=2)])
        self.cli()
        self.assertEqual(self.state()["done"][ALICE], 5)

    def test_snooze_and_ignore_and_rejects(self):
        future = (tb.utcnow() + dt.timedelta(days=3)).strftime("%Y-%m-%dT%H:%M:%S.000Z")  # JS style
        past = (tb.utcnow() - dt.timedelta(hours=1)).isoformat()
        self.write_actions([
            self.action(key=JAY, action="snooze", until=future),
            self.action(key=HANK, action="ignore"),
            self.action(id="bad1", key=ALICE, action="snooze", until=past),
            self.action(id="bad2", key="../etc", action="ignore"),
            self.action(id="bad3", key=ALICE, action="done"),  # no rowid
            "not an object",
        ])
        log = []
        tb.apply_phone_queue(self.state_path, self.phone, tb.utcnow(), log.append)
        s = self.state()
        self.assertIn(JAY, s["snooze"])
        self.assertEqual(s["ignore"], [HANK])
        self.assertNotIn(ALICE, s["snooze"])
        self.assertNotIn(ALICE, s["done"])
        self.assertEqual(sum("Skipped" in m for m in log), 3)

    def test_icloud_placeholder_is_skipped(self):
        open(os.path.join(self.phone, ".textback-actions.json.icloud"), "w").close()
        with mock.patch.object(tb.subprocess, "run") as run:
            n = tb.apply_phone_queue(self.state_path, self.phone, tb.utcnow(), lambda m: None)
        self.assertEqual(n, 0)
        self.assertEqual(run.call_args[0][0][:2], ["brctl", "download"])

    def test_old_applied_ids_are_pruned(self):
        old = (tb.utcnow() - dt.timedelta(days=31)).isoformat()
        tb.update_state(self.state_path, lambda s: s["applied"].__setitem__("old", old))
        self.write_actions([self.action(key=ALICE, action="done", rowid=2)])
        tb.apply_phone_queue(self.state_path, self.phone, tb.utcnow(), lambda m: None)
        self.assertEqual(list(self.state()["applied"]), ["ID-%s-done" % ALICE])

    @unittest.skipUnless(shutil.which("node"), "node not installed")
    def test_contract_with_the_scriptable_script(self):
        """The real phone script writes the queue; the Mac applies it."""
        self.cli("--phone")
        for key, which in ((ALICE, "done"), (JAY, "snooze7"), (HANK, "ignore")):
            subprocess.run(["node", os.path.join(HERE, "scriptable_mock.js"), "--act", self.phone, key, which],
                           check=True)
        self.cli("--phone")
        s = self.state()
        self.assertEqual(s["done"][ALICE], 2)
        self.assertIn(JAY, s["snooze"])
        self.assertIn(HANK, s["ignore"])
        names = {p["name"] for p in json.loads(read(os.path.join(self.phone, "textback.json")))["people"]}
        self.assertFalse(names & {"Alice Ng", "Jay Kim", "Hank Moss"})


class Server(Base):
    def setUp(self):
        super().setUp()
        self.httpd, self.app = tb.make_server(self.args("serve", "--port", "0", "--phone"), log=lambda m: None)
        self.port = self.app.port
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        status, page = self.get()
        self.assertEqual(status, 200)
        marker = 'name="textback-token" content="'
        self.token = page.split(marker, 1)[1].split('"', 1)[0]

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        super().tearDown()

    def request(self, method, path, body=None, headers=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        h = {"Host": "127.0.0.1:%d" % self.port}
        h.update(headers or {})
        c.request(method, path, body=body, headers=h)
        r = c.getresponse()
        data = r.read().decode()
        hdrs = dict(r.getheaders())
        c.close()
        return r.status, data, hdrs

    def get(self, host=None):
        s, d, _ = self.request("GET", "/", headers={"Host": host} if host else None)
        return s, d

    def post(self, payload, token=None, ctype="application/json", host=None):
        h = {"Content-Type": ctype, "X-Textback-Token": self.token if token is None else token}
        if host:
            h["Host"] = host
        s, d, _ = self.request("POST", "/action", json.dumps(payload), h)
        try:
            return s, json.loads(d)
        except ValueError:
            return s, d

    def test_done_sticks_and_undo_restores(self):
        s, r = self.post({"key": ALICE, "action": "done", "rowid": 2})
        self.assertEqual(s, 200)
        self.assertTrue(r["ok"])
        self.assertEqual(r["owed"], 6)
        self.assertNotIn("Alice Ng", self.get()[1])
        self.assertEqual(self.state()["done"][ALICE], 2)
        s, r2 = self.post({"action": "undo", "undo": r["undo_id"]})
        self.assertEqual((s, r2["owed"]), (200, 7))
        self.assertIn("Alice Ng", self.get()[1])
        self.assertNotIn(ALICE, self.state()["done"])
        s, _ = self.post({"action": "undo", "undo": r["undo_id"]})  # only once
        self.assertEqual(s, 410)

    def test_undo_restores_an_earlier_done_value(self):
        tb.update_state(self.state_path, lambda s: s["done"].__setitem__(HANK, 1))
        _, r = self.post({"key": HANK, "action": "done", "rowid": 17})
        self.post({"action": "undo", "undo": r["undo_id"]})
        self.assertEqual(self.state()["done"][HANK], 1)

    def test_snooze_and_ignore(self):
        until = (tb.utcnow() + dt.timedelta(hours=5)).strftime("%Y-%m-%dT%H:%M:%S.000Z")
        self.assertEqual(self.post({"key": JAY, "action": "snooze", "until": until})[0], 200)
        self.assertEqual(self.post({"key": HANK, "action": "ignore"})[0], 200)
        page = self.get()[1]
        self.assertNotIn("Jay Kim", page)
        self.assertNotIn("Hank Moss", page)

    def test_bad_snooze_times_rejected(self):
        past = (tb.utcnow() - dt.timedelta(minutes=1)).isoformat()
        far = (tb.utcnow() + dt.timedelta(days=400)).isoformat()
        for until in (past, far, "tomorrow", None):
            self.assertEqual(self.post({"key": JAY, "action": "snooze", "until": until})[0], 400, until)
        self.assertEqual(self.state()["snooze"], {})

    def test_rejects(self):
        good = {"key": ALICE, "action": "done", "rowid": 2}
        self.assertEqual(self.post(good, token="wrong")[0], 403)
        self.assertEqual(self.post(good, token="")[0], 403)
        self.assertEqual(self.post(good, ctype="text/plain")[0], 415)
        self.assertEqual(self.post(good, host="evil.com")[0], 403)
        self.assertEqual(self.post(good, host="127.0.0.1")[0], 403)  # port must match too
        self.assertEqual(self.get(host="evil.com")[0], 403)
        self.assertEqual(self.post({"key": "nope", "action": "done", "rowid": 2})[0], 400)
        self.assertEqual(self.post({"key": ALICE, "action": "delete"})[0], 400)
        self.assertEqual(self.post({"key": ALICE, "action": "done", "rowid": True})[0], 400)
        self.assertEqual(self.post({"key": ALICE, "action": "done", "rowid": "x" * 5000})[0], 413)
        self.assertEqual(self.state()["done"], {})

    def test_no_cors_and_safe_headers(self):
        s, _, h = self.request("OPTIONS", "/action", headers={"Origin": "https://evil.com"})
        self.assertEqual(s, 405)
        self.assertFalse(any(k.lower().startswith("access-control") for k in h))
        _, _, h = self.request("GET", "/")
        self.assertIn("frame-ancestors 'none'", h["Content-Security-Policy"])

    def test_action_refreshes_phone_summary(self):
        self.post({"key": ALICE, "action": "done", "rowid": 2})
        path = os.path.join(self.phone, "textback.json")
        for _ in range(50):
            if os.path.exists(path) and ALICE not in read(path):
                break
            threading.Event().wait(0.1)
        self.assertNotIn(ALICE, read(path))

    def test_phone_taps_apply_on_the_next_tick(self):
        path = os.path.join(self.phone, "textback-actions.json")
        self.assertEqual(self.app.check_phone_queue(), 0)  # no file yet
        with open(path, "w") as f:
            json.dump({"version": 1, "actions": [{"id": "TAP1", "key": ALICE, "action": "done", "rowid": 2,
                                                   "at": tb.utcnow().isoformat()}]}, f)
        self.assertEqual(self.app.check_phone_queue(), 1)
        self.assertEqual(self.state()["done"][ALICE], 2)
        self.assertNotIn(ALICE, read(os.path.join(self.phone, "textback.json")))
        self.assertEqual(self.app.check_phone_queue(), 0)  # unchanged file: nothing to do

    def test_phone_queue_retries_while_icloud_is_syncing(self):
        path = os.path.join(self.phone, "textback-actions.json")
        with open(path, "w") as f:
            json.dump({"actions": [{"id": "TAP2", "key": JAY, "action": "ignore", "at": tb.utcnow().isoformat()}]}, f)
        with mock.patch.object(tb, "read_phone_queue", return_value=None):  # iCloud mid-download
            self.assertEqual(self.app.check_phone_queue(), 0)
        self.assertEqual(self.app.check_phone_queue(), 1)  # same file, next tick: applied
        self.assertIn(JAY, self.state()["ignore"])

    def test_build_due_uses_wall_clock(self):
        tb.update_state(self.state_path, lambda s: s.__setitem__("last_build", tb.utcnow().isoformat()))
        self.assertFalse(self.app.build_due())
        old = (tb.utcnow() - dt.timedelta(minutes=61)).isoformat()
        tb.update_state(self.state_path, lambda s: s.__setitem__("last_build", old))
        self.assertTrue(self.app.build_due())


if __name__ == "__main__":
    unittest.main()
