#!/usr/bin/env python3
"""
textback: find the iMessage/SMS conversations that are waiting on your reply.

Reads ~/Library/Messages/chat.db (a temporary copy, never the original),
works out which chats end with a message that isn't yours, and writes a
local HTML dashboard. Optionally writes a small summary to iCloud Drive for
an iPhone widget, and shows a Mac notification when someone new is waiting.

It never sends, edits or marks anything in Messages.
Python 3.9+ standard library only (works with macOS's /usr/bin/python3).

Usage:
  python3 textback.py                 # scan and write the dashboard
  python3 textback.py --open          # ...and open it in your browser
  python3 textback.py list            # print the list in the terminal
  python3 textback.py done "Alice"    # handled it elsewhere; hide until they text again
  python3 textback.py snooze "Alice" 3   # hide for 3 days
  python3 textback.py ignore "Alice"  # never show
  python3 textback.py unignore "Alice"
  python3 textback.py serve           # live dashboard at http://127.0.0.1:8765/ with
                                      # one-click Done/Snooze, rebuilds hourly
See README.md for setup.
"""

import argparse
import copy
import datetime as dt
import fcntl
import glob
import hashlib
import hmac
import html
import json
import os
import re
import secrets
import shlex
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HOME = os.path.expanduser("~")
DEFAULT_DB = os.path.join(HOME, "Library", "Messages", "chat.db")
DEFAULT_CONTACTS_DIR = os.path.join(HOME, "Library", "Application Support", "AddressBook")
DEFAULT_STATE_DIR = os.path.join(HOME, ".textback")
# Scriptable's own iCloud Drive folder; its widget can read files placed here.
SCRIPTABLE_ICLOUD = os.path.join(
    HOME, "Library", "Mobile Documents", "iCloud~dk~simonbs~Scriptable", "Documents"
)

APPLE_EPOCH = dt.datetime(2001, 1, 1, tzinfo=dt.timezone.utc)
COMMANDS = ("build", "list", "done", "snooze", "ignore", "unignore", "serve")
ACTIONS = ("done", "snooze", "ignore")
KEY_RE = re.compile(r"[cgh][0-9a-f]{12}")
PHONE_ACTIONS = "textback-actions.json"
MAX_SNOOZE_DAYS = 366
APPLIED_KEEP_DAYS = 30
BUILD_EVERY = dt.timedelta(minutes=60)
SCAN_CACHE_SECONDS = 120
UNDO_SECONDS = 600

# Last messages that usually close a conversation rather than open one.
ACK_PHRASES = {
    "ok", "okay", "k", "kk", "okk", "lol", "lmao", "lmfao", "haha", "hahaha", "hah",
    "thanks", "thank you", "thank u", "ty", "thx", "tysm", "cool", "bet", "sounds good",
    "np", "no worries", "no problem", "yep", "yup", "yes", "yeah", "ya", "nice", "word",
    "for sure", "fs", "love it", "love that", "perfect", "got it", "will do", "same",
    "night", "gn", "goodnight", "good night", "great", "awesome", "amazing", "dope",
    "see you", "see ya", "cya", "omw", "on my way", "here", "done",
}
CODE_WORDS = re.compile(
    r"(?i)\b(verification|verify|security code|login|log in|one[- ]time|passcode|otp|2fa|code)\b"
)
CODE_DIGITS = re.compile(r"\b\d{4,8}\b")
AUTOMATED = re.compile(r"(?i)\b(reply stop|text stop|msg&data rates|unsubscribe)\b")
REACTION_NAMES = {
    2000: "loved", 2001: "liked", 2002: "disliked", 2003: "laughed at",
    2004: "emphasized", 2005: "questioned", 2006: "reacted to",
}


# --------------------------------------------------------------------------- utils

def apple_time(value):
    """Messages stores nanoseconds since 2001-01-01 (seconds on old macOS)."""
    if not value:
        return None
    seconds = value / 1e9 if value > 1e11 else float(value)
    return APPLE_EPOCH + dt.timedelta(seconds=seconds)


def to_apple(when):
    return int((when - APPLE_EPOCH).total_seconds() * 1e9)


def copy_sqlite(path, tmpdir):
    """Copy a database with its -wal/-shm files so recent rows aren't missed."""
    base = os.path.basename(path)
    dest = os.path.join(tmpdir, base)
    shutil.copy2(path, dest)
    for suffix in ("-wal", "-shm"):
        if os.path.exists(path + suffix):
            shutil.copy2(path + suffix, dest + suffix)
    return dest


def open_copy(path, tmpdir):
    con = sqlite3.connect(copy_sqlite(path, tmpdir))
    con.row_factory = sqlite3.Row
    return con


def columns(con, table):
    try:
        return {r[1] for r in con.execute("PRAGMA table_info(%s)" % table)}
    except sqlite3.Error:
        return set()


def decode_attributed_body(blob):
    """Pull the plain string out of an NSAttributedString typedstream blob."""
    if not blob:
        return None
    blob = bytes(blob)
    idx = blob.find(b"NSString")
    if idx == -1:
        return None
    plus = blob.find(b"+", idx + len(b"NSString"), idx + len(b"NSString") + 12)
    if plus == -1:
        return None
    i = plus + 1
    if i >= len(blob):
        return None
    length = blob[i]
    i += 1
    if length == 0x81:
        length = int.from_bytes(blob[i:i + 2], "little")
        i += 2
    elif length == 0x82:
        length = int.from_bytes(blob[i:i + 3], "little")
        i += 3
    elif length == 0x83:
        length = int.from_bytes(blob[i:i + 4], "little")
        i += 4
    text = blob[i:i + length].decode("utf-8", errors="replace")
    return text or None


def digits(s):
    return re.sub(r"\D", "", s or "")


def phone_key(s):
    d = digits(s)
    return d[-10:] if len(d) >= 7 else None


def is_short_code(handle):
    if "@" in handle:
        return False
    d = digits(handle)
    return 0 < len(d) <= 6 and not handle.startswith("+")


def is_business(handle):
    h = handle.lower()
    return h.startswith("urn:biz:") or "noreply" in h or "no-reply" in h


def human_age(delta):
    s = delta.total_seconds()
    if s < 3600:
        m = max(1, int(s // 60))
        return "%d min" % m
    if s < 86400:
        h = int(s // 3600)
        return "%d hr" % h
    d = int(s // 86400)
    if d < 14:
        return "%d day%s" % (d, "" if d == 1 else "s")
    w = d // 7
    return "%d weeks" % w


def stable_id(*parts):
    return hashlib.sha1("|".join(parts).encode("utf-8")).hexdigest()[:12]


# ------------------------------------------------------------------------ contacts

class Contacts:
    """Map phone numbers and emails to names using the local AddressBook DBs."""

    def __init__(self, contacts_dir, tmpdir):
        self.by_phone = {}
        self.by_email = {}
        self.loaded = False
        paths = glob.glob(os.path.join(contacts_dir, "Sources", "*", "AddressBook-v22.abcddb"))
        top = os.path.join(contacts_dir, "AddressBook-v22.abcddb")
        if os.path.exists(top):
            paths.append(top)
        for n, path in enumerate(paths):
            try:
                sub = os.path.join(tmpdir, "ab%d" % n)
                os.makedirs(sub, exist_ok=True)
                self._load(open_copy(path, sub), path)
                self.loaded = True
            except (sqlite3.Error, OSError):
                continue

    def _load(self, con, source):
        names = {}
        for r in con.execute(
            "SELECT Z_PK, ZFIRSTNAME, ZLASTNAME, ZNICKNAME, ZORGANIZATION FROM ZABCDRECORD"
        ):
            first, last, nick, org = r[1], r[2], r[3], r[4]
            name = " ".join(x for x in (first, last) if x) or nick or org
            if name:
                names[r[0]] = (name.strip(), "c" + stable_id(name.strip().lower()))
        for r in con.execute("SELECT ZOWNER, ZFULLNUMBER FROM ZABCDPHONENUMBER"):
            key = phone_key(r[1])
            if key and r[0] in names:
                self.by_phone.setdefault(key, names[r[0]])
        email_cols = columns(con, "ZABCDEMAILADDRESS")
        col = "ZADDRESSNORMALIZED" if "ZADDRESSNORMALIZED" in email_cols else "ZADDRESS"
        for r in con.execute("SELECT ZOWNER, %s FROM ZABCDEMAILADDRESS" % col):
            if r[1] and r[0] in names:
                self.by_email.setdefault(r[1].strip().lower(), names[r[0]])
        con.close()

    def lookup(self, handle):
        """Returns (name, person_id) or None."""
        if "@" in handle:
            return self.by_email.get(handle.strip().lower())
        key = phone_key(handle)
        return self.by_phone.get(key) if key else None


# --------------------------------------------------------------------------- state

def load_state(path):
    try:
        with open(path) as f:
            state = json.load(f)
    except (OSError, ValueError):
        state = {}
    state.setdefault("ignore", [])
    state.setdefault("snooze", {})
    state.setdefault("done", {})
    state.setdefault("notified", [])
    state.setdefault("applied", {})   # phone action id -> when the Mac applied it
    state.setdefault("last_build", None)
    return state


def save_state(path, state):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(state, f, indent=2, sort_keys=True)
    os.replace(tmp, path)


def update_state(path, fn):
    """Read-modify-write state.json under a file lock, so the server, its background
    build and a CLI run in Terminal never overwrite each other. Returns fn's result."""
    path = os.path.abspath(path)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path + ".lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            state = load_state(path)
            result = fn(state)
            save_state(path, state)
            return result
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


def snapshot(state, key):
    return {"done": state["done"].get(key), "snooze": state["snooze"].get(key),
            "ignore": key in state["ignore"]}


def restore(state, key, snap):
    for field in ("done", "snooze"):
        if snap.get(field) is None:
            state[field].pop(key, None)
        else:
            state[field][key] = snap[field]
    if snap.get("ignore"):
        if key not in state["ignore"]:
            state["ignore"].append(key)
    else:
        state["ignore"] = [e for e in state["ignore"] if e != key]


def apply_action(state, key, action, rowid=None, until=None, snap=None):
    """The one place Done/Snooze/Ignore/Undo change state. Returns the previous
    entries for the key so the caller can offer Undo."""
    prev = snapshot(state, key)
    if action == "done":
        state["done"][key] = max(state["done"].get(key) or 0, int(rowid))
    elif action == "snooze":
        state["snooze"][key] = until
    elif action == "ignore":
        if key not in state["ignore"]:
            state["ignore"].append(key)
    elif action == "undo":
        restore(state, key, snap or {})
    else:
        raise ValueError("unknown action %r" % action)
    return prev


def parse_when(s):
    """ISO datetime from Python, a browser or Scriptable (toISOString ends in Z)."""
    if not isinstance(s, str) or len(s) > 40:
        raise ValueError("bad date")
    when = dt.datetime.fromisoformat(s.strip().replace("Z", "+00:00"))
    if when.tzinfo is None:
        when = when.astimezone()  # naive: treat as this Mac's local time
    return when


def clean_action(payload, now):
    """Validate an action from the dashboard or the phone. Returns kwargs for
    apply_action, or raises ValueError with a short reason."""
    if not isinstance(payload, dict):
        raise ValueError("expected an object")
    key, action = payload.get("key"), payload.get("action")
    if action not in ACTIONS:
        raise ValueError("unknown action")
    if not isinstance(key, str) or not KEY_RE.fullmatch(key):
        raise ValueError("bad key")
    out = {"key": key, "action": action}
    if action == "done":
        rowid = payload.get("rowid")
        if isinstance(rowid, bool) or not isinstance(rowid, int) or rowid <= 0:
            raise ValueError("done needs a rowid")
        out["rowid"] = rowid
    elif action == "snooze":
        until = parse_when(payload.get("until"))
        if until <= now:
            raise ValueError("snooze time has already passed")
        if until > now + dt.timedelta(days=MAX_SNOOZE_DAYS):
            raise ValueError("snooze is more than a year out")
        out["until"] = until.astimezone(dt.timezone.utc).isoformat()
    return out


def matches_entry(item, entry):
    e = entry.strip().lower()
    return (
        e == item["key"].lower()
        or e == item["name"].lower()
        or any(e == h.lower() or (phone_key(e) and phone_key(e) == phone_key(h)) for h in item["handles"])
    )


def hidden_reason(item, state, now):
    if any(matches_entry(item, e) for e in state["ignore"]):
        return "ignored"
    until = state["snooze"].get(item["key"])
    if until:
        try:
            if dt.datetime.fromisoformat(until) > now:
                return "snoozed"
        except ValueError:
            pass
    done_at = state["done"].get(item["key"])
    if done_at is not None:
        if item["last_rowid"] <= done_at:
            return "done"
        # They texted again after you marked it handled: count from there.
        newer = [(r, d) for r, d in item["unanswered"] if r > done_at]
        if newer:
            item["count"] = len(newer)
    return None


def visible_items(items, state, now):
    """Apply state to copies, so cached scan results are never altered."""
    visible, hidden = [], 0
    for it in items:
        it = dict(it)
        if hidden_reason(it, state, now):
            hidden += 1
        else:
            visible.append(it)
    visible.sort(key=lambda i: i["waiting_since"])
    return visible, hidden


# ---------------------------------------------------------------------- phone queue

def read_phone_queue(phone_dir, log=print):
    """Actions the iPhone queued in iCloud. The phone is the only writer; we only read."""
    path = os.path.join(phone_dir, PHONE_ACTIONS)
    if not os.path.exists(path):
        placeholder = os.path.join(phone_dir, "." + PHONE_ACTIONS + ".icloud")
        if os.path.exists(placeholder):
            # "Optimize Mac Storage" evicted it. Ask iCloud for it; pick it up next round.
            try:
                subprocess.run(["brctl", "download", path], check=False, timeout=20,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            except (OSError, subprocess.SubprocessError):
                pass
            log("Phone actions are still in iCloud; asked for a download.")
        return []
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError) as e:
        # EDEADLK ("Resource deadlock avoided") means iCloud is still downloading it.
        log("Couldn't read %s (%s); will retry." % (path, e))
        return None
    entries = data.get("actions") if isinstance(data, dict) else data
    return entries if isinstance(entries, list) else []


def apply_phone_queue(state_path, phone_dir, now, log=print):
    """Apply each phone action once (tracked by id). Returns how many were applied,
    or None if the file exists but couldn't be read yet."""
    if not phone_dir or not os.path.isdir(phone_dir):
        return 0
    entries = read_phone_queue(phone_dir, log)
    if entries is None:
        return None

    def fn(state):
        applied = 0
        for e in entries:
            if not isinstance(e, dict):
                continue
            aid = e.get("id")
            if not isinstance(aid, str) or not aid or len(aid) > 64 or aid in state["applied"]:
                continue
            state["applied"][aid] = now.isoformat()  # also for rejects, so they aren't retried
            try:
                kw = clean_action(e, now)
            except ValueError as err:
                log("Skipped phone action %s: %s" % (aid, err))
                continue
            apply_action(state, **kw)
            applied += 1
        cutoff = now - dt.timedelta(days=APPLIED_KEEP_DAYS)
        keep = {}
        for aid, at in state["applied"].items():
            try:
                if parse_when(at) >= cutoff:
                    keep[aid] = at
            except ValueError:
                pass
        state["applied"] = keep
        return applied

    if not entries and not load_state(state_path)["applied"]:
        return 0
    n = update_state(state_path, fn)
    if n:
        log("Applied %d action%s from the phone." % (n, "" if n == 1 else "s"))
    return n


# ---------------------------------------------------------------------------- scan

def scan(db_path, contacts_dir, days, tmpdir):
    con = open_copy(db_path, tmpdir)
    contacts = Contacts(contacts_dir, tmpdir)
    mcols = columns(con, "message")
    ccols = columns(con, "chat")

    now = dt.datetime.now(dt.timezone.utc)
    cutoff = to_apple(now - dt.timedelta(days=days))

    # Chats and their participants.
    chats = {}
    chat_sel = "ROWID, guid, chat_identifier, display_name"
    chat_sel += ", style" if "style" in ccols else ", NULL AS style"
    for r in con.execute("SELECT %s FROM chat" % chat_sel):
        chats[r["ROWID"]] = {
            "guid": r["guid"], "identifier": r["chat_identifier"] or "",
            "display_name": r["display_name"] or "", "style": r["style"], "handles": [],
        }
    for r in con.execute(
        "SELECT chj.chat_id, h.id FROM chat_handle_join chj JOIN handle h ON h.ROWID = chj.handle_id"
    ):
        if r[0] in chats:
            chats[r[0]]["handles"].append(r[1])

    # Attachment kinds for messages that have no text.
    attach = {}
    try:
        for r in con.execute(
            """SELECT maj.message_id, a.mime_type FROM message_attachment_join maj
               JOIN attachment a ON a.ROWID = maj.attachment_id
               JOIN message m ON m.ROWID = maj.message_id WHERE m.date >= ?""",
            (cutoff,),
        ):
            attach.setdefault(r[0], r[1] or "")
    except sqlite3.Error:
        pass

    opt = lambda c: ("m.%s" % c) if c in mcols else ("NULL AS %s" % c)
    rows = con.execute(
        """SELECT m.ROWID, m.guid, m.text, %s, m.date, m.is_from_me,
                  %s, %s, %s, %s, %s, %s, cmj.chat_id
           FROM message m JOIN chat_message_join cmj ON cmj.message_id = m.ROWID
           WHERE m.date >= ?
           ORDER BY m.date ASC"""
        % (opt("attributedBody"), opt("associated_message_type"), opt("associated_message_guid"),
           opt("item_type"), opt("is_read"), opt("cache_has_attachments"), opt("balloon_bundle_id")),
        (cutoff,),
    ).fetchall()

    # Last outgoing message per chat, all time (so "waiting since" is honest).
    last_out = {}
    for r in con.execute(
        """SELECT cmj.chat_id, MAX(m.date) FROM message m
           JOIN chat_message_join cmj ON cmj.message_id = m.ROWID
           WHERE m.is_from_me = 1 AND COALESCE(%s, 0) = 0 GROUP BY cmj.chat_id"""
        % ("m.associated_message_type" if "associated_message_type" in mcols else "0")
    ):
        last_out[r[0]] = r[1]

    my_reactions = {}  # target message guid -> reaction name
    per_chat = {}      # chat_id -> list of real messages, oldest first
    for r in rows:
        assoc = r["associated_message_type"] or 0
        if assoc:
            if r["is_from_me"] and 2000 <= assoc <= 2006 and r["associated_message_guid"]:
                target = r["associated_message_guid"].split("/")[-1]
                if target.startswith("bp:"):
                    target = target[3:]
                my_reactions[target] = REACTION_NAMES.get(assoc, "reacted to")
            elif r["is_from_me"] and 3000 <= assoc <= 3006 and r["associated_message_guid"]:
                target = r["associated_message_guid"].split("/")[-1]
                my_reactions.pop(target[3:] if target.startswith("bp:") else target, None)
            continue
        if (r["item_type"] or 0) != 0:
            continue  # renames, people added/left, etc.
        text = r["text"] or decode_attributed_body(r["attributedBody"])
        text = (text or "").replace("￼", "").strip()
        kind = None
        if not text:
            if r["ROWID"] in attach or r["cache_has_attachments"]:
                mime = attach.get(r["ROWID"], "")
                kind = ("Photo" if mime.startswith("image/") else "Video" if mime.startswith("video/")
                        else "Voice message" if mime.startswith("audio/") else "Attachment")
            elif r["balloon_bundle_id"]:
                kind = "iMessage app"
            else:
                continue  # unsent or empty
        per_chat.setdefault(r["chat_id"], []).append({
            "rowid": r["ROWID"], "guid": r["guid"], "text": text, "kind": kind,
            "date": r["date"], "from_me": bool(r["is_from_me"]), "is_read": r["is_read"],
        })

    # Merge chats that are the same person (iMessage + SMS, phone + email).
    people = {}
    for chat_id, msgs in per_chat.items():
        chat = chats.get(chat_id)
        if not chat:
            continue
        handles = chat["handles"] or [chat["identifier"]]
        is_group = chat["style"] == 43 or len(handles) > 1
        if is_group:
            names = []
            for h in handles:
                c = contacts.lookup(h)
                names.append(c[0].split()[0] if c else h)
            name = chat["display_name"] or ", ".join(names[:4]) + (" +%d" % (len(names) - 4) if len(names) > 4 else "")
            key = "g" + stable_id(chat["guid"])
            contact = True
        else:
            h = handles[0]
            c = contacts.lookup(h)
            if c:
                name, key, contact = c[0], c[1], True
            else:
                name, contact = h, False
                key = "h" + stable_id(phone_key(h) or h.lower())
        p = people.setdefault(key, {
            "key": key, "name": name, "handles": [], "is_group": is_group,
            "in_contacts": contact, "msgs": [], "last_out": 0, "chat_ids": [],
        })
        p["chat_ids"].append(chat_id)
        for h in handles:
            if h not in p["handles"]:
                p["handles"].append(h)
        p["msgs"].extend(msgs)
        p["last_out"] = max(p["last_out"], last_out.get(chat_id) or 0)

    items = []
    for p in people.values():
        msgs = sorted(p["msgs"], key=lambda m: (m["date"], m["rowid"]))
        last = msgs[-1]
        if last["from_me"]:
            continue
        unanswered = [m for m in msgs if not m["from_me"] and m["date"] > p["last_out"]]
        preview = last["text"] or "[%s]" % last["kind"]
        handle = next((h for h in p["handles"] if not h.startswith("chat")), p["handles"][0] if p["handles"] else "")

        category = "main"
        reason = None
        if p["is_group"]:
            category = "group"
        elif is_short_code(handle) or is_business(handle):
            category = "noise"
        elif not p["in_contacts"] and (
            (CODE_WORDS.search(preview) and CODE_DIGITS.search(preview)) or AUTOMATED.search(preview)
        ):
            category = "noise"
        elif not p["in_contacts"] and contacts.loaded:
            category = "unknown"

        reacted = my_reactions.get(last["guid"])
        if category == "main":
            norm = re.sub(r"[^\w\s']", "", preview.lower()).strip()
            if reacted:
                category, reason = "wrapped", "You %s it" % reacted
            elif "?" not in preview and (norm in ACK_PHRASES or (not re.search(r"\w", preview) and len(preview) <= 6)):
                category, reason = "wrapped", "Sounds like a sign-off"

        # The clock restarts whenever they text: wait = time since their latest message.
        waited_since = apple_time(last["date"])
        items.append({
            "key": p["key"], "name": p["name"], "handles": p["handles"], "handle": handle,
            "is_group": p["is_group"], "category": category, "reason": reason,
            "preview": preview[:280], "question": "?" in " ".join(m["text"] for m in unanswered[-3:]),
            "count": len(unanswered) or 1, "unread": last["is_read"] == 0,
            "last_at": apple_time(last["date"]), "waiting_since": waited_since,
            "unanswered": [(m["rowid"], m["date"]) for m in unanswered],
            "last_rowid": max(m["rowid"] for m in msgs),
        })
    con.close()
    items.sort(key=lambda i: i["waiting_since"])
    return items, contacts.loaded


# -------------------------------------------------------------------------- output

def open_link(item):
    if item["is_group"] or not item["handle"]:
        return None
    h = item["handle"]
    return ("imessage:%s" % h) if "@" in h else ("sms:%s" % h)


def section_of(item, now):
    if item["category"] != "main":
        return item["category"]
    age = now - item["waiting_since"]
    if age > dt.timedelta(days=7):
        return "older"
    if age > dt.timedelta(days=1):
        return "week"
    return "today"


SECTIONS = [
    ("older", "Been a while", "Their last message was more than a week ago.", True),
    ("week", "This week", "", True),
    ("today", "Today", "", True),
    ("wrapped", "Probably wrapped up", "Their last message reads like a sign-off, or you reacted to it.", False),
    ("group", "Group chats", "The last word isn't yours. Often fine to leave.", False),
    ("unknown", "Not in your contacts", "Could be a new friend, could be spam.", False),
]


OWED_SECTIONS = ("older", "week", "today")


def build_html(items, hidden_count, now, script_path, days, contacts_loaded, token=None):
    """token=None writes the static file:// page (buttons copy a command); with a token
    it's the page `serve` returns, whose buttons save with one click."""
    py = "python3 " + shlex.quote(script_path)
    groups = {}
    for it in items:
        groups.setdefault(section_of(it, now), []).append(it)
    owed = sum(len(groups.get(k, [])) for k in OWED_SECTIONS)

    def card(it, is_owed):
        link = open_link(it)
        age = human_age(now - it["waiting_since"])
        badges = []
        if it["question"]:
            badges.append('<span class="b q">asked you something</span>')
        if it["count"] > 1:
            badges.append('<span class="b">%d messages</span>' % it["count"])
        if it["unread"]:
            badges.append('<span class="b">unread</span>')
        if it["reason"]:
            badges.append('<span class="b soft">%s</span>' % html.escape(it["reason"]))
        cmd_done = "%s done %s" % (py, shlex.quote(it["key"]))
        cmd_snooze = "%s snooze %s" % (py, shlex.quote(it["key"]))  # the page adds the days
        cmd_ignore = "%s ignore %s" % (py, shlex.quote(it["key"]))
        initial = html.escape((it["name"].strip() or "?")[0].upper())
        open_btn = ('<a class="btn primary" href="%s">Open</a>' % html.escape(link)) if link else \
            '<span class="btn ghost" title="Open this group in Messages">Group</span>'
        return """
<article class="card" data-search="{search}" data-key="{key}" data-rowid="{rowid}" data-name="{name}" data-owed="{owed}">
  <div class="av">{initial}</div>
  <div class="body">
    <div class="top"><h3>{name}</h3><span class="age" title="Their last message: {since}">{age}</span></div>
    <p class="pv">{preview}</p>
    <div class="meta">{badges}</div>
  </div>
  <div class="acts">
    {open_btn}
    <button class="btn" data-act="done" data-cmd="{cmd_done}" title="Handled elsewhere. Hidden until they text again.">Done</button>
    <button class="btn" data-act="snooze-menu" aria-expanded="false" title="Hide for a while">Snooze</button>
    <div class="snz" hidden>
      <button class="btn" data-act="snooze" data-choice="tonight" data-cmd="{cmd_snooze}">Tonight</button>
      <button class="btn" data-act="snooze" data-choice="3" data-cmd="{cmd_snooze}">3 days</button>
      <button class="btn" data-act="snooze" data-choice="7" data-cmd="{cmd_snooze}">1 week</button>
    </div>
    <button class="btn ghost" data-act="ignore" data-cmd="{cmd_ignore}" title="Never show this chat">Ignore</button>
  </div>
</article>""".format(
            search=html.escape((it["name"] + " " + " ".join(it["handles"]) + " " + it["preview"]).lower()),
            key=html.escape(it["key"]), rowid=int(it["last_rowid"]), owed=1 if is_owed else 0,
            initial=initial, name=html.escape(it["name"]),
            since=it["waiting_since"].astimezone().strftime("%a %b %-d, %-I:%M %p"),
            age=age,
            preview=html.escape(it["preview"]), badges="".join(badges), open_btn=open_btn,
            cmd_done=html.escape(cmd_done), cmd_snooze=html.escape(cmd_snooze),
            cmd_ignore=html.escape(cmd_ignore),
        )

    parts = []
    for key, title, sub, open_ in SECTIONS:
        lst = groups.get(key, [])
        if not lst:
            continue
        parts.append(
            '<details class="sec" %s><summary><span class="st">%s</span><span class="n">%d</span>%s</summary>%s</details>'
            % ("open" if open_ else "", html.escape(title), len(lst),
               ('<span class="sub">%s</span>' % html.escape(sub)) if sub else "",
               "".join(card(i, key in OWED_SECTIONS) for i in lst))
        )
    if not owed:
        parts.insert(0, '<p class="empty">Nobody is waiting on you right now. Nice.</p>')

    headline = "%d %s to text back" % (owed, "person" if owed == 1 else "people")
    note = ""
    if not contacts_loaded:
        note = '<p class="warn">Couldn\'t read your Contacts, so names show as numbers. See README.</p>'
    hidden = ('%d hidden (done, snoozed or ignored).' % hidden_count) if hidden_count else ""
    if token:
        meta = '<meta name="textback-token" content="%s">' % html.escape(token)
        footer = "Done, Snooze and Ignore save right away. Undo is in the message at the bottom."
    else:
        meta = ""
        footer = ("Done, Snooze and Ignore copy a command. Paste it in Terminal to make it stick, then reload. "
                  "Or run <code>textback.py serve</code> and use http://127.0.0.1:8765/ for one-click buttons.")

    return TEMPLATE.replace("{{META}}", meta) \
        .replace("{{HEADLINE}}", html.escape(headline)).replace("{{OWED}}", str(owed)) \
        .replace("{{GENERATED}}", now.astimezone().strftime("%a %b %-d, %-I:%M %p")) \
        .replace("{{DAYS}}", str(days)).replace("{{HIDDEN}}", hidden) \
        .replace("{{NOTE}}", note).replace("{{FOOTER}}", footer) \
        .replace("{{SECTIONS}}", "".join(parts))


TEMPLATE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
{{META}}
<title>Text back</title>
<style>
:root{--bg:#f6f5f2;--card:#fff;--ink:#1c1c1e;--mute:#6e6e73;--line:#e5e3de;--acc:#0a7cff;--q:#b25e00;--qbg:#fff3e0;--chip:#f0efeb}
@media (prefers-color-scheme:dark){:root{--bg:#141414;--card:#1e1e1f;--ink:#f2f2f2;--mute:#9a9a9f;--line:#2c2c2e;--acc:#3b95ff;--q:#ffb04d;--qbg:#3a2a12;--chip:#2a2a2c}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:15px/1.45 -apple-system,BlinkMacSystemFont,"SF Pro Text",system-ui,sans-serif}
main{max-width:760px;margin:0 auto;padding:32px 16px 64px}
header h1{font-size:28px;margin:0 0 4px;letter-spacing:-.01em}header p{margin:0;color:var(--mute);font-size:13px}
.tools{margin:20px 0 8px}input{width:100%;padding:10px 12px;border:1px solid var(--line);border-radius:10px;background:var(--card);color:var(--ink);font:inherit}
.sec{margin-top:22px}.sec summary{list-style:none;cursor:pointer;display:flex;align-items:baseline;gap:8px;flex-wrap:wrap;padding:6px 0}
.sec summary::-webkit-details-marker{display:none}.st{font-weight:600;font-size:17px}.n{color:var(--mute);font-size:13px}.sub{color:var(--mute);font-size:13px;flex-basis:100%}
.card{display:flex;gap:12px;align-items:flex-start;background:var(--card);border:1px solid var(--line);border-radius:14px;padding:14px;margin-top:10px}
.card.dim{opacity:.4}.av{flex:0 0 36px;height:36px;border-radius:50%;background:var(--chip);display:grid;place-items:center;font-weight:600;color:var(--mute)}
.body{flex:1;min-width:0}.top{display:flex;justify-content:space-between;gap:8px}h3{margin:0;font-size:15px;font-weight:600;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.age{color:var(--mute);font-size:13px;white-space:nowrap}.pv{margin:2px 0 6px;color:var(--mute);display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden;word-break:break-word}
.meta{display:flex;gap:6px;flex-wrap:wrap}.b{font-size:12px;padding:2px 8px;border-radius:99px;background:var(--chip);color:var(--mute)}.b.q{background:var(--qbg);color:var(--q)}
.acts{display:flex;flex-direction:column;gap:6px}.btn{font:inherit;font-size:13px;padding:5px 10px;border-radius:8px;border:1px solid var(--line);background:transparent;color:var(--ink);cursor:pointer;text-decoration:none;text-align:center}
.btn.primary{background:var(--acc);border-color:var(--acc);color:#fff}.btn.ghost{color:var(--mute)}
.empty{margin-top:28px;font-size:17px}.warn{color:var(--q)}footer{margin-top:36px;color:var(--mute);font-size:12px}
#toast{position:fixed;left:50%;bottom:20px;transform:translateX(-50%);background:var(--ink);color:var(--bg);padding:10px 14px;border-radius:10px;font-size:13px;opacity:0;transition:opacity .2s;max-width:90vw}
#toast.on{opacity:1;pointer-events:auto}#toast{pointer-events:none;display:flex;gap:12px;align-items:center}
#toast button{font:inherit;font-weight:600;background:none;border:0;color:var(--acc);cursor:pointer;padding:0}
[hidden]{display:none!important}.card{transition:opacity .25s}.card.gone{opacity:0}
.snz{display:flex;flex-direction:column;gap:4px;padding:4px;border:1px solid var(--line);border-radius:10px}
code{font:12px ui-monospace,Menlo,monospace}
@media (max-width:560px){.card{flex-wrap:wrap}.acts{flex-direction:row;flex-wrap:wrap;flex-basis:100%;padding-left:48px}.snz{flex-direction:row}}
</style></head><body><main>
<header><h1 id="hl" data-owed="{{OWED}}">{{HEADLINE}}</h1><p>Updated {{GENERATED}} · last {{DAYS}} days · {{HIDDEN}}</p>{{NOTE}}</header>
<div class="tools"><input id="q" type="search" placeholder="Filter by name or text"></div>
{{SECTIONS}}
<footer>Read-only: built from a copy of your Messages database, nothing leaves this Mac and nothing is ever sent.<br>
{{FOOTER}}</footer>
</main><div id="toast" role="status" aria-live="polite"></div>
<script>
const TOKEN=(document.querySelector('meta[name="textback-token"]')||{}).content||'';
const LIVE=location.protocol.indexOf('http')===0&&!!TOKEN;
const hl=document.getElementById('hl');
function setOwed(n){hl.dataset.owed=n;hl.textContent=n+' '+(n===1?'person':'people')+' to text back'}
const q=document.getElementById('q');q.addEventListener('input',()=>{const v=q.value.toLowerCase();document.querySelectorAll('.card').forEach(c=>{c.style.display=c.dataset.search.includes(v)?'':'none'})});
const toastEl=document.getElementById('toast');
function toast(t,undo){toastEl.textContent='';const s=document.createElement('span');s.textContent=t;toastEl.appendChild(s);
 if(undo){const b=document.createElement('button');b.textContent='Undo';b.addEventListener('click',()=>{toastEl.classList.remove('on');undo()});toastEl.appendChild(b)}
 toastEl.classList.add('on');clearTimeout(window._t);window._t=setTimeout(()=>toastEl.classList.remove('on'),undo?6000:2600)}
function copy(t){if(navigator.clipboard&&window.isSecureContext){return navigator.clipboard.writeText(t)}const a=document.createElement('textarea');a.value=t;document.body.appendChild(a);a.select();document.execCommand('copy');a.remove();return Promise.resolve()}
const lateNow=()=>new Date().getHours()>=18;
function untilFor(choice){const t=new Date();
 if(choice==='tonight'){if(lateNow()){t.setDate(t.getDate()+1);t.setHours(9,0,0,0)}else{t.setHours(19,0,0,0)}return t}
 return new Date(t.getTime()+Number(choice)*864e5)}
function snoozeText(choice){return choice==='tonight'?(lateNow()?'until tomorrow morning':'until tonight'):choice==='7'?'for a week':'for '+choice+' days'}
document.querySelectorAll('[data-choice="tonight"]').forEach(b=>{if(lateNow())b.textContent='Tomorrow AM'});
async function post(body){
 const r=await fetch('/action',{method:'POST',headers:{'Content-Type':'application/json','X-Textback-Token':TOKEN},body:JSON.stringify(body)});
 const j=await r.json().catch(()=>({}));if(!r.ok||!j.ok)throw new Error(j.error||('HTTP '+r.status));return j}
function hideCard(c){c.classList.add('gone');setTimeout(()=>{c.hidden=true},250)}
function showCard(c){c.hidden=false;c.classList.remove('gone','dim')}
async function act(card,action,choice,btn){
 const name=card.dataset.name;
 if(!LIVE){let cmd=btn.dataset.cmd;
  if(action==='snooze'){const days=Math.max(0.01,(untilFor(choice)-Date.now())/864e5);cmd+=' '+(Math.round(days*100)/100)}
  copy(cmd).then(()=>{card.classList.add('dim');toast('Copied. Paste in Terminal to make it stick.')}).catch(()=>toast(cmd));return}
 const body={key:card.dataset.key,action:action};
 if(action==='done')body.rowid=Number(card.dataset.rowid);
 if(action==='snooze')body.until=untilFor(choice).toISOString();
 let j;try{j=await post(body)}catch(e){toast("Didn't save ("+e.message+"). Is textback serve still running?");return}
 hideCard(card);setOwed(j.owed);
 const msg=action==='done'?'Done: '+name:action==='snooze'?'Snoozed '+name+' '+snoozeText(choice):'Ignoring '+name;
 toast(msg,async()=>{try{const u=await post({action:'undo',undo:j.undo_id});showCard(card);setOwed(u.owed);toast('Undone. '+name+' is back.')}
  catch(e){toast("Couldn't undo ("+e.message+").")}})}
document.addEventListener('click',e=>{const b=e.target.closest('button[data-act]');if(!b)return;const card=b.closest('.card');if(!card)return;
 const a=b.dataset.act;
 if(a==='snooze-menu'){const m=card.querySelector('.snz');m.hidden=!m.hidden;b.setAttribute('aria-expanded',String(!m.hidden));return}
 if(a==='snooze'){card.querySelector('.snz').hidden=true}
 act(card,a,b.dataset.choice,b)});
</script></body></html>"""


def build_phone_summary(items, now, previews):
    owed = [i for i in items if i["category"] == "main"]
    return {
        "generated_at": now.isoformat(),
        "count": len(owed),
        "people": [
            {
                "key": i["key"], "name": i["name"],
                "last_rowid": i["last_rowid"],  # lets the phone queue Done the way the Mac does
                "waiting": human_age(now - i["waiting_since"]),
                "waiting_since": i["waiting_since"].isoformat(),
                "question": i["question"],
                "link": open_link(i),
                **({"preview": i["preview"][:120]} if previews else {}),
            }
            for i in owed[:25]
        ],
    }


def mac_notify(new_people, total):
    names = ", ".join(p["name"] for p in new_people[:3])
    more = " and %d more" % (len(new_people) - 3) if len(new_people) > 3 else ""
    body = "%s%s %s waiting on a reply." % (names, more, "is" if len(new_people) == 1 else "are")
    title = "Text back: %d waiting" % total
    script = 'display notification %s with title %s' % (json.dumps(body), json.dumps(title))
    try:
        subprocess.run(["osascript", "-e", script], check=False, timeout=10)
    except (OSError, subprocess.SubprocessError):
        pass


# ---------------------------------------------------------------------------- main

def parse(argv):
    if not argv or argv[0] not in COMMANDS:
        argv = ["build"] + list(argv)
    ap = argparse.ArgumentParser(prog="textback", description="Find chats waiting on your reply.")
    ap.add_argument("command", choices=COMMANDS)
    ap.add_argument("target", nargs="?", help="name, number or key (for done/snooze/ignore)")
    ap.add_argument("snooze_days", nargs="?", type=float, default=3)
    ap.add_argument("--days", type=int, default=30, help="look back this many days (default 30)")
    ap.add_argument("--out", default=os.path.join(DEFAULT_STATE_DIR, "dashboard.html"))
    ap.add_argument("--state", default=os.path.join(DEFAULT_STATE_DIR, "state.json"))
    ap.add_argument("--db", default=DEFAULT_DB)
    ap.add_argument("--contacts-dir", default=DEFAULT_CONTACTS_DIR)
    ap.add_argument("--open", action="store_true", help="open the dashboard after building")
    ap.add_argument("--notify", action="store_true", help="Mac notification when someone new is waiting")
    ap.add_argument("--phone", action="store_true", help="write a summary for the iPhone widget to iCloud Drive")
    ap.add_argument("--phone-previews", action="store_true", help="include message previews in the phone summary")
    ap.add_argument("--phone-dir", default=SCRIPTABLE_ICLOUD)
    ap.add_argument("--port", type=int, default=8765, help="port for `serve` (default 8765, 127.0.0.1 only)")
    return ap.parse_args(argv)


FDA_HELP = (
    "macOS blocked access to your Messages database.\n"
    "Give Full Disk Access to the app running this (Terminal, iTerm, or python3 for the\n"
    "background job): System Settings > Privacy & Security > Full Disk Access. See README."
)


def scan_items(args):
    """Scan a temporary copy of chat.db. Raises PermissionError without Full Disk Access."""
    tmpdir = tempfile.mkdtemp(prefix="textback-")
    try:
        return scan(args.db, args.contacts_dir, args.days, tmpdir)
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


def utcnow():
    return dt.datetime.now(dt.timezone.utc)


def run_build(args, items, contacts_loaded, log=print):
    """Phone queue -> hide -> dashboard file, phone summary, notification, state."""
    now = utcnow()
    apply_phone_queue(args.state, args.phone_dir, now, log)
    state = load_state(args.state)
    visible, hidden = visible_items(items, state, now)

    if args.command == "list":
        for it in visible:
            if it["category"] == "main":
                print("%-8s %-26s %s" % (human_age(now - it["waiting_since"]), it["name"][:26],
                                         it["preview"][:60].replace("\n", " ")))
        return visible

    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    page = build_html(visible, hidden, now, os.path.abspath(__file__), args.days, contacts_loaded)
    with open(args.out + ".tmp", "w", encoding="utf-8") as f:
        f.write(page)
    os.replace(args.out + ".tmp", args.out)
    owed = [i for i in visible if i["category"] == "main"]
    log("%d waiting on you. Dashboard: %s" % (len(owed), args.out))

    if args.phone:
        if not os.path.isdir(args.phone_dir):
            log("No Scriptable folder in iCloud Drive yet (%s). Install Scriptable on your iPhone "
                "and open it once; see README." % args.phone_dir)
        else:
            path = os.path.join(args.phone_dir, "textback.json")
            with open(path + ".tmp", "w", encoding="utf-8") as f:
                json.dump(build_phone_summary(visible, now, args.phone_previews), f, ensure_ascii=False)
            os.replace(path + ".tmp", path)
            log("Phone summary: %s" % path)

    keys = sorted({i["key"] for i in owed})
    new_people = [i for i in owed if i["key"] not in set(state["notified"])]
    if args.notify and new_people:
        mac_notify(new_people, len(owed))

    def finish(s):
        if args.notify or args.phone:
            s["notified"] = keys  # forget people once they're answered
        s["last_build"] = now.isoformat()
    update_state(args.state, finish)
    return visible


def run_cli_action(args, items):
    if not args.target:
        sys.exit("Say who, e.g.: textback %s \"Alice\"" % args.command)
    t = args.target.lower()
    exact = [i for i in items if matches_entry(i, args.target)]
    found = exact or [i for i in items if t in i["name"].lower()
                      or any(t in h.lower() for h in i["handles"])]
    if args.command == "unignore":
        def unignore(state):
            before = len(state["ignore"])
            state["ignore"] = [e for e in state["ignore"] if e.lower() != t
                               and not any(matches_entry(i, e) for i in found)]
            return before - len(state["ignore"])
        print("Removed %d ignore rule(s)." % update_state(args.state, unignore))
        return
    if not found:
        sys.exit("No waiting chat matches %r." % args.target)
    if len(found) > 1:
        print("More than one match, be more specific:")
        for i in found:
            print("  %-28s %s" % (i["name"], i["key"]))
        sys.exit(1)
    it = found[0]
    if args.command == "done":
        update_state(args.state, lambda s: apply_action(s, it["key"], "done", rowid=it["last_rowid"]))
        msg = "Marked %s as handled. They'll come back if they text again." % it["name"]
    elif args.command == "snooze":
        until = utcnow() + dt.timedelta(days=args.snooze_days)
        update_state(args.state, lambda s: apply_action(s, it["key"], "snooze", until=until.isoformat()))
        msg = "Snoozed %s until %s." % (it["name"], until.astimezone().strftime("%a %b %-d, %-I:%M %p"))
    else:
        update_state(args.state, lambda s: apply_action(s, it["key"], "ignore"))
        msg = "Ignoring %s. Undo with: textback unignore %s" % (it["name"], it["key"])
    print(msg)


def main(argv=None):
    args = parse(sys.argv[1:] if argv is None else argv)
    if not os.path.exists(args.db):
        sys.exit("Can't find %s. Is this a Mac signed in to Messages?" % args.db)
    if args.command == "serve":
        return serve(args)
    try:
        items, contacts_loaded = scan_items(args)
    except PermissionError:
        sys.exit(FDA_HELP)

    if args.command in ("done", "snooze", "ignore", "unignore"):
        run_cli_action(args, items)
        args.command = "build"
        args.notify = False

    run_build(args, items, contacts_loaded)
    if args.open and args.command != "list":
        subprocess.run(["open", args.out], check=False)


# --------------------------------------------------------------------------- serve

class App:
    """State shared by the HTTP handlers and the background build thread."""

    def __init__(self, args, log=print):
        self.args = args
        self.log = log
        self.port = args.port
        self.token = secrets.token_urlsafe(24)
        self.scan_lock = threading.Lock()
        self.build_lock = threading.Lock()
        self.undo_lock = threading.Lock()
        self.cache = None  # (items, contacts_loaded, wall-clock time)
        self.undo = {}     # undo id -> (key, snapshot, expires)
        self.stop = threading.Event()
        self.queue_mtime = None  # last-seen change time of the phone's action file

    def allowed_hosts(self):
        return {"127.0.0.1:%d" % self.port, "localhost:%d" % self.port}

    def items(self, force=False):
        with self.scan_lock:
            if force or self.cache is None or time.time() - self.cache[2] > SCAN_CACHE_SECONDS:
                items, loaded = scan_items(self.args)
                self.cache = (items, loaded, time.time())
            return self.cache[0], self.cache[1]

    def visible(self):
        items, loaded = self.items()
        now = utcnow()
        apply_phone_queue(self.args.state, self.args.phone_dir, now, self.log)
        visible, hidden = visible_items(items, load_state(self.args.state), now)
        return visible, hidden, loaded, now

    def owed(self):
        visible, _, _, now = self.visible()
        return sum(1 for i in visible if section_of(i, now) in OWED_SECTIONS)

    def page(self):
        visible, hidden, loaded, now = self.visible()
        return build_html(visible, hidden, now, os.path.abspath(__file__), self.args.days, loaded,
                          token=self.token)

    def build(self, notify=True, force_scan=True):
        a = copy.copy(self.args)
        a.command = "build"
        a.notify = a.notify and notify
        items, loaded = self.items(force=force_scan)
        with self.build_lock:
            run_build(a, items, loaded, log=self.log)

    def build_due(self):
        last = load_state(self.args.state).get("last_build")
        try:
            # Wall-clock on purpose: a monotonic clock may not advance while the Mac sleeps.
            return last is None or utcnow() - parse_when(last) >= BUILD_EVERY
        except ValueError:
            return True

    def background(self):
        while True:
            try:
                if self.build_due():
                    self.build()
                else:
                    self.check_phone_queue()
            except PermissionError:
                self.log(FDA_HELP)
            except Exception as e:  # keep the server alive; the next tick retries
                self.log("Build failed: %r" % (e,))
            if self.stop.wait(60):
                return

    def check_phone_queue(self):
        """Apply phone taps within a minute of iCloud delivering them, not just hourly.
        Returns how many were applied."""
        path = os.path.join(self.args.phone_dir, PHONE_ACTIONS)
        try:
            mtime = os.stat(path).st_mtime
        except OSError:
            return 0
        if mtime == self.queue_mtime:
            return 0
        n = apply_phone_queue(self.args.state, self.args.phone_dir, utcnow(), self.log)
        if n is None:
            return 0  # iCloud still syncing it: leave it unseen so the next tick retries
        self.queue_mtime = mtime
        if n:
            # Rewrite the dashboard file and phone summary so everything agrees.
            self.build(notify=False, force_scan=False)
        return n

    def refresh_outputs(self):
        """After a click, rewrite the phone summary and file dashboard so they agree."""
        def run():
            try:
                self.build(notify=False, force_scan=False)
            except Exception as e:
                self.log("Refresh after action failed: %r" % (e,))
        threading.Thread(target=run, daemon=True).start()

    def handle_action(self, payload):
        """Returns (http status, response dict)."""
        now = utcnow()
        if isinstance(payload, dict) and payload.get("action") == "undo":
            uid = payload.get("undo")
            with self.undo_lock:
                entry = self.undo.pop(uid, None) if isinstance(uid, str) else None
            if not entry or entry[2] < time.time():
                return 410, {"ok": False, "error": "too late to undo"}
            key, snap, _ = entry
            update_state(self.args.state, lambda s: apply_action(s, key, "undo", snap=snap))
            self.refresh_outputs()
            return 200, {"ok": True, "owed": self.owed()}
        try:
            kw = clean_action(payload, now)
        except ValueError as e:
            return 400, {"ok": False, "error": str(e)}
        prev = update_state(self.args.state, lambda s: apply_action(s, **kw))
        uid = secrets.token_urlsafe(12)
        with self.undo_lock:
            t = time.time()
            self.undo = {k: v for k, v in self.undo.items() if v[2] > t}
            self.undo[uid] = (kw["key"], prev, t + UNDO_SECONDS)
        self.refresh_outputs()
        return 200, {"ok": True, "undo_id": uid, "owed": self.owed()}


class Handler(BaseHTTPRequestHandler):
    server_version = "textback"
    sys_version = ""

    def log_message(self, fmt, *a):
        pass  # don't fill the log with every page load

    def _send(self, code, body, ctype="text/plain; charset=utf-8"):
        data = body if isinstance(body, bytes) else body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy",
                         "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; "
                         "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
        self.end_headers()
        self.wfile.write(data)

    def _json(self, code, obj):
        self._send(code, json.dumps(obj), "application/json")

    def _host_ok(self):
        # Exact Host match defeats DNS rebinding: evil.example resolving to 127.0.0.1
        # still sends Host: evil.example.
        return self.headers.get("Host", "") in self.server.app.allowed_hosts()

    def do_GET(self):
        if not self._host_ok():
            return self._send(403, "Forbidden")
        path = self.path.split("?", 1)[0]
        if path == "/favicon.ico":
            return self._send(204, b"")
        if path != "/":
            return self._send(404, "Not found")
        try:
            page = self.server.app.page()
        except PermissionError:
            return self._send(500, FDA_HELP)
        except Exception as e:
            self.server.app.log("Page failed: %r" % (e,))
            return self._send(500, "Couldn't build the dashboard. See ~/.textback/textback.log.")
        self._send(200, page, "text/html; charset=utf-8")

    def do_POST(self):
        app = self.server.app
        if not self._host_ok():
            return self._send(403, "Forbidden")
        if self.path != "/action":
            return self._send(404, "Not found")
        ctype = self.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
        if ctype != "application/json":
            return self._json(415, {"ok": False, "error": "send JSON"})
        if not hmac.compare_digest(self.headers.get("X-Textback-Token", ""), app.token):
            return self._json(403, {"ok": False, "error": "reload the page"})
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            length = -1
        if length < 0 or length > 4096:
            return self._json(413, {"ok": False, "error": "too large"})
        try:
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return self._json(400, {"ok": False, "error": "bad JSON"})
        try:
            code, body = app.handle_action(payload)
        except PermissionError:
            return self._json(500, {"ok": False, "error": "no Full Disk Access"})
        except Exception as e:
            app.log("Action failed: %r" % (e,))
            return self._json(500, {"ok": False, "error": "server error"})
        self._json(code, body)

    def do_OPTIONS(self):
        # No CORS: other sites' preflights get nothing they can use.
        self._send(405, "Method not allowed")


def make_server(args, log=print):
    """Bind to 127.0.0.1 only. Port 0 picks a free port (tests)."""
    httpd = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    httpd.daemon_threads = True
    app = App(args, log=log)
    app.port = httpd.server_address[1]
    httpd.app = app
    return httpd, app


def serve(args):
    def log(msg):
        print("%s  %s" % (dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"), msg), flush=True)
    try:
        httpd, app = make_server(args, log=log)
    except OSError as e:
        sys.exit("Couldn't listen on 127.0.0.1:%d (%s). Is textback serve already running?"
                 % (args.port, e))
    threading.Thread(target=app.background, daemon=True).start()
    log("Dashboard: http://127.0.0.1:%d/  (Ctrl-C to stop)" % app.port)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        app.stop.set()
        httpd.server_close()
    return 0


if __name__ == "__main__":
    main()
