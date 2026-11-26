# Text back

A small Mac tool that finds the iMessage and SMS chats where the last real message isn't yours, and shows them on a calm dashboard, oldest first. Optional: a live dashboard with one-click Done and Snooze, an hourly refresh, a Mac notification when someone new is waiting, and an iPhone widget with pop-up notifications.

It doesn't use the unread flag. A chat counts as waiting on you when its most recent real message came from the other person. Tapbacks, "Name changed" notices and unsent messages are skipped.

It only reads. It works from a temporary copy of your Messages database and never sends, edits or marks anything.

## What's in the folder

| File | What it is |
|---|---|
| `textback.py` | The scanner and dashboard builder (Python 3 standard library only) |
| `setup_schedule.sh` | Installs or removes the always-on background server |
| `local.textback.plist` | The launchd template that script fills in |
| `TextBack.scriptable.js` | The iPhone widget, list and notifications, for the free Scriptable app |
| `tests/` | Mock Messages/Contacts databases and tests (`python3 -m unittest discover tests`) |

## 1. First run (5 minutes)

1. Unzip `textback.zip` (or copy the files) to `~/textback`.
2. Give your terminal app Full Disk Access, since macOS protects the Messages database: **System Settings > Privacy & Security > Full Disk Access**, turn on Terminal (or iTerm, Ghostty, etc.), then quit and reopen it.
3. Run:
   ```
   python3 ~/textback/textback.py --open
   ```
   If macOS asks to install developer tools for `python3`, say yes. The first run may also ask for access to Contacts; allow it so you see names instead of numbers.

Handy alias for `~/.zshrc`:
```
alias textback="python3 ~/textback/textback.py"
```

## 2. Using the dashboard

Once the background server is installed (section 3), bookmark **http://127.0.0.1:8765/**. That page is live, and its buttons save with one click. Without the server, run `textback serve` yourself, or open the static copy at `~/.textback/dashboard.html`.

- **Been a while / This week / Today**: people waiting on you, longest wait first. The wait counts from their most recent message, so it restarts each time they text. "asked you something" marks chats with a question in them.
- **Probably wrapped up** (collapsed): their last message reads like a sign-off ("lol", "thanks", an emoji), or you reacted to it. Check now and then. It's a guess.
- **Group chats** and **Not in your contacts** are collapsed. Verification codes, short codes and businesses are left out.
- **Open** jumps to the chat in Messages. You do the typing.
- **Done** means you handled it some other way (a call, in person). It hides the chat until they text again.
- **Snooze** hides it until tonight, for 3 days or for a week. **Ignore** hides it for good.
- Each click shows a message at the bottom with **Undo** for a few seconds.

The page only listens on this Mac (127.0.0.1), and it rejects requests from other websites. On the static `dashboard.html` copy, the buttons can't save anything, so they copy a Terminal command instead. You can also type the commands yourself, and names match partially:
```
textback done "Alice"
textback snooze "Alice" 7
textback ignore "+19175550101"
textback unignore "Alice"
textback list          # the same list in the terminal
textback serve         # the live dashboard, if the background server isn't installed
```

Options: `--days 90` looks back further (default 30). `--out PATH` puts the page somewhere else. Your done, snooze and ignore lists are in `~/.textback/state.json`.

## 3. Always-on dashboard, hourly refresh and Mac notifications (recommended)

```
bash ~/textback/setup_schedule.sh install
```
This keeps `textback.py serve --notify --phone` running in the background. It serves the dashboard at http://127.0.0.1:8765/ and rebuilds every hour while the Mac is awake. After sleep, it catches up within about a minute of waking. You get a notification only when someone new starts waiting, not every hour. Use `install --notify` for Mac only, with nothing written to iCloud. Use `install --notify --phone --port 9000` to pick another port.

**Fiddly step:** a background job doesn't inherit Terminal's Full Disk Access. The installer prints the exact Python path to add under Full Disk Access (in the file picker, press Cmd-Shift-G and paste it). With Apple's Python that path is a `Python.app` inside the Command Line Tools, not `python3` itself: Python hands off to that app when it starts, and macOS checks access against the app. After adding it, restart the job with `launchctl kickstart -k gui/$(id -u)/local.textback`. Then check:
```
bash ~/textback/setup_schedule.sh status
```
If the log says macOS blocked access, the Full Disk Access entry is the problem.

Be aware that this gives Full Disk Access to that Python, so any Python script it runs could read protected files. If that bothers you, skip the job and run `textback` by hand.

The first time a notification fires, macOS may ask you to allow notifications from Script Editor. That's what posts them.

Remove the job with `bash ~/textback/setup_schedule.sh uninstall`.

## 4. iPhone widget and pop-ups (optional)

The iPhone can't read your Messages history, so the Mac stays the source. With `--phone` (on by default in the background server), the Mac writes a small `textback.json` to iCloud Drive's Scriptable folder, and a Scriptable widget reads it.

**Privacy:** this file goes through iCloud, Apple's servers. By default it holds only names, how long each person has waited, whether they asked something, and the chat link. No message text. Add `--phone-previews` if you want one-line previews on the large widget. With Advanced Data Protection turned on, iCloud Drive is end-to-end encrypted. No other service is involved.

Setup:
1. Install **Scriptable** (free) on your iPhone and open it once. Make sure iCloud Drive is on for both devices. On the Mac, `~/Library/Mobile Documents/iCloud~dk~simonbs~Scriptable/Documents` should appear.
2. Run `textback --phone` on the Mac once.
3. In Scriptable, tap **+**, paste in `TextBack.scriptable.js` and name it **Text Back**. Run it: you get a tappable list.
4. Add a Scriptable widget to the home screen (small, medium or large) or lock screen. Long-press it, choose **Edit Widget**, and set Script to **Text Back**. On medium and large widgets, tapping a name opens that chat. Tapping the small widget opens the list.

**Done and Snooze from the phone:**
- In the list, tap a name for Open chat, Done, Snooze (tonight, 3 days or 1 week) or Ignore.
- A notification about one person has **Done** and **Snooze 3 days** buttons. Long-press it to see them. Scriptable opens for a moment to save the choice.
- The phone hides that person right away. It also adds the tap to `textback-actions.json` in the same iCloud folder. The Mac applies it on its next run, or when it wakes up if the lid is closed.
- Home screen widgets can't run code when tapped, so Done and Snooze aren't on the widget itself.

**Pop-ups:** the script sends a notification when someone new shows up, never for the same person twice in a row. It holds them during quiet hours (10 PM to 9 AM, editable at the top of the script). iOS decides when widgets refresh, often every 15 to 60 minutes. For a steadier rhythm, add a Shortcuts automation: **Automation > Time of Day** (say 12 PM and 6 PM) **> Run Script: Text Back**, set to run without asking.

If the Mac hasn't updated in over 30 hours, the widget says so, so you don't trust an old list.

## 5. When the MacBook is closed

A closed MacBook sleeps, and nothing runs while it sleeps. The server catches up within about a minute of the next wake. It also applies any Done or Snooze you tapped on the phone in the meantime. The phone already hides those people, so you won't see them come back. To make sure there's a fresh list each morning, schedule a daily wake (best when plugged in):
```
sudo pmset repeat wake MTWRFSU 08:55:00
```
Check with `pmset -g sched`, and undo with `sudo pmset repeat cancel`. macOS allows one repeating wake. On battery with the lid closed, the wake may be too short for iCloud to sync, so the phone could be a cycle behind.

The fully reliable option is an always-on Mac (an old Mac mini, say) signed in to the same Apple ID with Messages on, running the same job.

## Limits worth knowing

- It can't see replies you made elsewhere, like a call, WhatsApp or in person. That's what **Done** is for.
- "Asked you something" and "Probably wrapped up" are simple text guesses.
- Contacts are matched on the last 10 digits of a phone number, which suits US numbers. Some international numbers may not match.
- This was tested against a mock database built on the current macOS Messages schema, not on your real one. If the first run looks wrong (missing names, odd previews), send me the error or describe what you see.
- Apple changes the Messages database now and then. A future macOS update could break parts of this.

## Removing everything

```
bash ~/textback/setup_schedule.sh uninstall
sudo pmset repeat cancel           # if you set a wake
rm -rf ~/.textback ~/textback
```
Also remove the Full Disk Access entries you added, the Scriptable widget, and `textback.json` from iCloud Drive > Scriptable.
