# oldmac-imessage

Send and receive iMessages from Linux, using a Mac you already own as the
bridge. Text and notifications only, on purpose.

![The Messages panel open under the Omarchy bar, with names and message text covered](screenshot.png)

It comes in two parts:

- **`imsg`, a command for any Linux.** List conversations, read one, send, and
  check for new messages from a terminal or a script.
- **A bar widget for [Omarchy](https://omarchy.org).** A Messages icon, a
  keyboard-driven panel and desktop notifications, built on `imsg`.

Why this one:

- **Nothing to install on the Mac.** It uses the `ssh`, `sqlite3` and
  `osascript` that macOS ships with. No server app, no open port.
- **Works with old Macs.** macOS Big Sur 11 and newer. Tested on a 2015 MacBook.
- **Small.** One Python file with no dependencies, plus two QML files for the widget.
- **Keeps no messages on your Linux machine.** They are fetched, shown and forgotten.

If your Mac runs macOS 13 Ventura or newer and you want photos, tapbacks,
search and more, use [Blip](https://github.com/nixfred/blip). This project is
the minimal one for Macs that Blip can't use.

**Tested on:** Omarchy (Arch Linux) with a 2015 MacBook on Big Sur 11.7. The
`imsg` command uses only Python 3 and `ssh`, so it should work on other Linux
distributions, but nobody has confirmed that yet. Reports are welcome.

## What it does

- Lists your recent conversations and shows any one of them.
- Sends a message. iMessage or text message is chosen from how that person
  last wrote to you.
- Starts a conversation with a name from your Mac's Contacts, a phone number
  or an email address.
- Reports each new message you haven't already read on your phone. On Omarchy
  that is a desktop notification you can click to open the conversation.

What it doesn't do: pictures (they show as "Attachment"), tapbacks, creating
group chats, search, or marking messages read on the Mac.

## What you need

- Linux with `python3` (3.8 or newer) and `ssh`. For the widget, Omarchy with
  the Omarchy shell.
- A Mac on Big Sur 11 or newer that stays on, signed in to Messages with your
  Apple ID, with **Messages in iCloud** turned on.
- SSH from your Linux machine to the Mac with a key, either directly or through
  another machine of yours (a jump host).

## Set up the Mac

Do these once, at the Mac.

1. **Give Messages its own account (recommended).** Create a standard user,
   log in to it, sign in to Messages and leave it logged in. Step 3 gives
   remote logins the run of whichever account they land in, so a dedicated
   one keeps that away from anything else on the Mac.
2. **Turn on Remote Login.** System Preferences → Sharing → Remote Login, and
   allow only that user. Add your SSH public key to its `~/.ssh/authorized_keys`.
3. **Let remote logins read Messages.** System Preferences → Security & Privacy →
   Privacy → Full Disk Access → tick `sshd-keygen-wrapper` ("Allow full disk
   access for remote users" in the Remote Login pane does the same).
4. **Keep it awake.** `sudo pmset -c sleep 0`. A laptop with the lid closed
   still sleeps unless you also prevent that.
5. **For green-bubble texts,** turn on Text Message Forwarding for this Mac on
   your iPhone (Settings → Messages).

## Set up Linux

Pick one of the two installs, then do the settings step.

**Any Linux (command only)**

```bash
git clone https://github.com/jbouchey/oldmac-imessage.git
mkdir -p ~/.local/bin ~/.config/imsg
ln -s "$PWD/oldmac-imessage/imsg.py" ~/.local/bin/imsg
cp oldmac-imessage/config.example.json ~/.config/imsg/config.json
```

**Omarchy (command and widget)**

```bash
omarchy plugin add https://github.com/jbouchey/oldmac-imessage.git --enable
mkdir -p ~/.local/bin ~/.config/imsg
ln -s ~/.config/omarchy/plugins/jbouchey.imessage/imsg.py ~/.local/bin/imsg
cp ~/.config/omarchy/plugins/jbouchey.imessage/config.example.json ~/.config/imsg/config.json
```

**Settings**

Edit `~/.config/imsg/config.json`:

| Setting | Meaning |
|---|---|
| `mac` | `user@address` of the Mac |
| `jump` | Optional. `user@address` of a machine to go through |
| `key` | Optional. The SSH key to use |
| `key_on` | `local` if the key is on this machine, `jump` if it lives on the jump host |

Then run the check. It tests each link and says what to fix:

```bash
imsg doctor
```

The first time, "Permission to control Messages" fails and the Mac shows a
prompt on its own screen. Click OK there and run `doctor` again.

## The `imsg` command

| Command | Does |
|---|---|
| `imsg doctor` | Tests the connection to the Mac step by step |
| `imsg status` | One-line check that the bridge works |
| `imsg chats` | Recent conversations (`-n 30` for more) |
| `imsg read "Avery"` | Shows one conversation, by name, number or email |
| `imsg send "Avery" "On my way"` | Sends a message. Asks first unless you add `--yes` |
| `imsg poll` | New incoming messages since the last time you ran it |
| `imsg resolve "Avery"` | Shows who a name, number or email matches |
| `imsg contacts` | Reloads contact names from the Mac |
| `imsg people` | Lists everyone in Contacts; the panel uses it to suggest names |

Useful options for `send`:

| Option | Does |
|---|---|
| `--dry-run` | Checks the recipient on the Mac and sends nothing |
| `--stdin` | Reads the message text from standard input |
| `--sms` / `--imessage` | Forces a text message or an iMessage |

Try it without a Mac: `imsg --demo chats` uses made-up conversations.

## Building on it

Put `--json` before any command for output a program can read. That is how
the Omarchy widget works, and how a widget for another bar could.

```bash
imsg --json poll
```

```json
{"newest": 9014, "new": [{"rowid": 9014, "time": 1798055700, "id": "+15550100001",
  "group": false, "name": "Avery Example", "sender": "Avery Example", "text": "Running late"}]}
```

`poll` remembers the last message it reported, so calling it on a timer gives
you each message once. [`examples/notify.py`](examples/notify.py) is the whole
of a notifier for any Linux desktop: it runs `imsg --json poll` and passes
each new message to `notify-send`.

Widgets for Waybar, GNOME, KDE or anything else are welcome as contributions.

## The Omarchy widget

Click the Messages icon on the bar, or bind a key:

```lua
-- ~/.config/hypr/bindings.lua
o.bind("SUPER + ALT + M", "Messages", "omarchy-shell jbouchey.imessage toggle")
```

| Where | Key | Does |
|---|---|---|
| List | ↑ ↓ or j k | Move |
| List | Enter | Open the conversation |
| List | N, or the pencil button in the header | New conversation: type a name, number or email. Matching conversations and contacts are suggested as you type; ↑↓ and Enter pick one |
| List | R | Refresh |
| Conversation | Enter | Send |
| Conversation | PgUp PgDn | Scroll |
| Either | Esc | Back, then close |

Settings:

```bash
omarchy bar set jbouchey.imessage showText false --json   # notifications say "New message" only
omarchy bar set jbouchey.imessage checkMinutes 5 --json   # check less often; 0 turns checking off
```

## Privacy

- Message text is read from the Mac when you look at it and is not written to disk on Linux.
- Kept on Linux: contact names in the session's runtime folder (deleted at
  logout) and the number of the last message seen (`~/.local/state/imsg/seen`).
- The widget's notifications show the message text unless you set `showText` to false.
  Your notification history keeps what it was shown.
- The text you send travels over SSH on standard input, never as a command argument.

## Security

This gives your Linux machine access to your whole message history and the
ability to send as you. Know what you are trusting.

**What can go wrong**

- **Your Linux machine holds the access.** Anything that can run commands as
  you there, including malware, can read every message on the Mac and send as you.
- **A jump host is one more machine to trust.** If you reach the Mac through a
  server and keep the key there, breaking into that server gives the same access.
  Turn off password logins on it.
- **The Mac's permissions are wider than this tool.** Full Disk Access and
  control of Messages are granted to the Mac's SSH service, so every SSH login
  to that account gets them, not just `imsg`.
- **Sending is unofficial.** It scripts the Messages app, which Apple does not
  support. Don't use it for bulk or automated messaging.

**How to limit it**

- Give the bridge its own account on the Mac, used for nothing else.
- Use a key made only for this, and allow key logins only (no passwords) on the Mac.
- Keep the Mac off the public internet. Reach it over your home network or a
  private network such as Tailscale.
- Set `showText` to false if your screen is often shared or seen by others.

**What the code does**

- Message text never goes on a command line or through a shell. It is piped as
  data and escaped before it reaches the Mac's script, so a hostile incoming
  message cannot run anything.
- All text is shown as plain text, so a message cannot inject markup into the
  panel or a notification.
- The message database is opened read-only.
- It opens no network port and stores no password.

This has been reviewed by its author, not audited independently. If you find a
problem, please open an issue marked "security", or contact the author privately first.

## Things that go wrong

| What you see | Cause |
|---|---|
| Nothing works | The Mac is asleep or off the network |
| Reading works, sending doesn't | Nobody is logged in at the Mac (always the case after it restarts) |
| Sends hang, then fail | A permission prompt is waiting on the Mac's screen |
| "Couldn't go as an iMessage" | The person isn't on iMessage. Press Enter again to send as a text message |
| A text message shows an error but arrived | The Mac logs errors for texts the iPhone still delivers |
| No notifications for one conversation | That conversation is open in Messages on the Mac, which marks its messages read |
| An old group chat won't send | Messages only keeps recent chats loaded. Open the chat once on the Mac |

`imsg doctor` finds the first four.

## Tests

```bash
node tests/test_suggest.js
python3 -m unittest discover -s tests
```

They run against a small made-up Messages database, need no Mac and send nothing.

## Thanks

Several techniques here were learned from reading [Blip](https://github.com/nixfred/blip)
by Fred Nix: choosing iMessage or SMS up front, skipping notifications for
messages already read elsewhere, and its catalogue of Mac-side failure modes.

MIT licensed.
