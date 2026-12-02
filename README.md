# Text Back

A Mac dashboard and iPhone widget that show who you still need to text back.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/dashboard-dark.png">
  <img src="docs/dashboard-light.png" width="640" alt="The Text Back dashboard: a list of people waiting on a reply, longest wait first, each with Open, Done, Snooze and Ignore buttons">
</picture>

<sub>Everyone in this screenshot is made up.</sub>

Messages sorts chats by most recent, so texts you meant to answer get pushed down by spam, group chats and whatever else came in that day. The unread badge doesn't help once you've opened the chat.

Text Back sorts by who's waiting on you instead. It reads a copy of your Messages database, finds the chats where the other person sent the last message, and lists them with the longest wait first.

- **Dashboard** on your Mac, longest wait first, with Open, Done, Snooze and Ignore buttons
- **iPhone widget** for the home screen or lock screen
- **Notifications** on both when someone new is waiting
- **Read-only**: it never sends, edits or marks anything in Messages
- **No accounts and no packages to install**: one Python file, one JavaScript file

## What you need

- A Mac signed in to Messages. I built this on macOS 15.
- Python 3.9 or newer. The one that comes with Apple's Command Line Tools works.
- For the widget: an iPhone on the same Apple ID, iCloud Drive, and the free [Scriptable](https://scriptable.app) app.

The widget gets its data from the Mac, because iPhone apps can't read your Messages history. It won't work without a Mac.

## Try it with fake data

You can look around before giving it access to anything:

```bash
git clone https://github.com/mattaniahA/textback.git ~/textback
cd ~/textback
python3 tests/make_fake_db.py /tmp/textback-demo
python3 textback.py serve --port 8766 --db /tmp/textback-demo/Messages/chat.db --contacts-dir /tmp/textback-demo/AB --state /tmp/textback-demo/state.json --out /tmp/textback-demo/dashboard.html --phone-dir /tmp/textback-demo
```

Open http://127.0.0.1:8766/ and click around. Press Ctrl-C to stop.

## Set up the Mac

**1. Give your terminal Full Disk Access.** macOS protects the Messages database. Go to **System Settings > Privacy & Security > Full Disk Access**, turn on your terminal app, then quit and reopen it.

**2. Run it.**

```bash
python3 ~/textback/textback.py --open
```

If macOS offers to install developer tools, accept. If it asks about Contacts, allow it so you see names instead of numbers.

**3. Keep it running (recommended).** The buttons on that first page only copy commands. To get one-click buttons, hourly updates and notifications, install the background server:

```bash
bash ~/textback/setup_schedule.sh install
```

Then bookmark http://127.0.0.1:8765/.

This also writes the widget's file to iCloud Drive. If you don't want the widget, use `install --notify` instead and nothing goes to iCloud.

**4. Give the background server Full Disk Access too.** It doesn't inherit your terminal's. The installer prints the exact path to add. In the Full Disk Access list, click **+**, press Cmd-Shift-G and paste it. Then restart the server and check it:

```bash
launchctl kickstart -k gui/$(id -u)/local.textback
bash ~/textback/setup_schedule.sh status
```

> [!NOTE]
> This gives access to that copy of Python, so any script it runs could read protected files. If that bothers you, skip steps 3 and 4 and run `textback.py serve` from your terminal when you want it.

## Set up the iPhone widget

1. Install **Scriptable** and open it once. Check that iCloud Drive is on for both devices.
2. On the Mac, run `python3 ~/textback/textback.py --phone`. The background server does this by itself from then on.
3. On the iPhone, open [`TextBack.scriptable.js`](TextBack.scriptable.js) and copy all of it. In Scriptable, tap **+**, paste, and name the script **Text Back**.
4. Run it once. You should see your list.
5. Add a Scriptable widget to your home screen or lock screen. Long-press it, choose **Edit Widget**, and set Script to **Text Back**.

On the medium and large widgets, tapping a name opens that chat. The small one opens the list, where you can tap a name for Done, Snooze or Ignore. iOS doesn't let Scriptable widgets run code on a tap, so those buttons can't be on the widget itself.

Notifications about one person have Done and Snooze buttons: long-press to see them. Nothing pops up between 10 PM and 9 AM.

iOS decides when widgets refresh, often every 15 to 60 minutes. For a steadier rhythm, make a Shortcuts automation that runs the script at set times.

### Make it yours

The settings are at the top of `TextBack.scriptable.js`: quiet hours, notifications on or off, and how many names each size shows. The colors are just above `buildWidget()`, and the layout is inside it.

## Using it

| Button | What it does |
|---|---|
| **Open** | Opens the chat in Messages. You do the typing. |
| **Done** | You handled it some other way. Hidden until they text again. |
| **Snooze** | Hidden until tonight, for 3 days or for a week. |
| **Ignore** | Hidden for good. |

Chats that look finished ("lol", "thanks", or you reacted to their message) go in a collapsed **Probably wrapped up** section. Group chats and unknown numbers are collapsed too. Verification codes and businesses are left out.

It all works from the terminal as well. Partial names are fine:

```bash
alias textback="python3 ~/textback/textback.py"   # add this to ~/.zshrc

textback list
textback done "Alice"
textback snooze "Alice" 7
textback ignore "Alice"
textback unignore "Alice"
```

Use `--days 90` to look back further than the default 30 days, and `--help` for the rest.

## Privacy

- **Your messages stay on the Mac.** The script reads a temporary copy of the Messages database and makes no internet requests.
- **The dashboard is only reachable from your Mac.** It listens on 127.0.0.1 and rejects requests from other websites.
- **The widget's file goes through iCloud Drive.** It holds names, wait times, whether they asked a question, and a link to the chat, which contains their number or email. It has no message text unless you turn on `--phone-previews`.
- **The dashboard page is saved to `~/.textback`,** including message previews. Your Done, Snooze and Ignore choices are there too.

## How it works

```mermaid
flowchart LR
  DB[(Messages and<br>Contacts)] -->|temporary copy| PY[textback.py]
  PY --> WEB[Dashboard on<br>127.0.0.1]
  PY -->|textback.json| IC[iCloud Drive]
  IC --> W[Scriptable widget]
  W -->|textback-actions.json| IC
  IC -->|Done, Snooze, Ignore| PY
```

The phone and the Mac never write to the same file, so they can't overwrite each other. When you tap Done on the phone, it hides that person right away and adds the tap to its own file. The Mac applies it once iCloud delivers it.

| File | What it is |
|---|---|
| `textback.py` | Scanner, dashboard and local server |
| `TextBack.scriptable.js` | iPhone widget, list and notifications |
| `setup_schedule.sh` | Installs or removes the background server |
| `local.textback.plist` | Template the installer fills in |
| `tests/` | Fake Messages and Contacts databases, and the tests |

Run the tests with the commands below. They only use fake data. The second one needs Node.

```bash
python3 -m unittest discover tests
node tests/scriptable_mock.js
```

## Troubleshooting

- **"macOS blocked access to your Messages database":** Full Disk Access is missing for whatever is running the script. For the background server, that's the Python path from step 4, not your terminal.
- **Numbers instead of names:** allow access to Contacts. Phone numbers are matched on their last 10 digits, which suits US numbers, so some international ones may not match.
- **The widget says "No data from your Mac yet":** run `textback.py --phone` on the Mac and give iCloud a minute.
- **The widget shows an old update time:** the Mac is probably asleep. It catches up within about a minute of waking.
- **The server stopped after you moved the folder:** run `setup_schedule.sh install` again from the new place.

To refresh a sleeping MacBook each morning, schedule a wake with `sudo pmset repeat wake MTWRFSU 08:55:00`. It replaces any repeating wake you already have. Undo it with `sudo pmset repeat cancel`.

## Limits

- It can't see replies you made elsewhere, like a call or WhatsApp. That's what **Done** is for.
- "Asked you something" just looks for a question mark, and "Probably wrapped up" uses a short list of English sign-offs. Both get it wrong sometimes.
- Apple doesn't document the Messages database, so a macOS update could break this.

## Uninstall

```bash
bash ~/textback/setup_schedule.sh uninstall
rm -rf ~/.textback ~/textback
```

Then remove the Full Disk Access entries you added, the script in Scriptable, and `textback.json` and `textback-actions.json` from the Scriptable folder in iCloud Drive.

## License

[MIT](LICENSE)
