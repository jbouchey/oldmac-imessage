#!/usr/bin/env python3
"""imsg: read and send iMessages from Linux through a Mac you already own.

Nothing is installed on the Mac. Every command reaches it over SSH (directly,
or through a jump host), reads the Messages database read-only with the
sqlite3 that ships with macOS, and sends by asking the Messages app
(osascript). Works with macOS Big Sur 11 and newer.

Messages are shown, never stored. The only things kept on this machine are a
contact-name cache in the login session's runtime folder (gone at logout) and
the number of the last message seen.

Settings: ~/.config/imsg/config.json (see config.example.json), or the
environment variables IMSG_MAC, IMSG_JUMP and IMSG_KEY.
"""
import argparse
import fcntl
import json
import os
import re
import shlex
import sqlite3
import subprocess
import sys
import time

CONFIG_PATH = os.path.join(os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config"),
                           "imsg", "config.json")
RUNTIME = os.path.join(os.environ.get("XDG_RUNTIME_DIR") or "/tmp", "imsg")
STATE = os.path.join(os.environ.get("XDG_STATE_HOME") or os.path.expanduser("~/.local/state"), "imsg")
APPLE_EPOCH = 978307200
US, RS = "\x1f", "\x1e"
CHAT_DB = "sqlite3 -readonly -ascii 'file:Library/Messages/chat.db?mode=ro'"
HANDLE_OK = re.compile(r"^(\+?[0-9]{3,15}|[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,})$")
GUID_OK = re.compile(r"^[A-Za-z0-9;+\-_.@]{3,120}$")
IDENT_OK = re.compile(r"^[A-Za-z0-9+_.@][A-Za-z0-9+\-_.@]{2,119}$")
HOST_OK = re.compile(r"^[A-Za-z0-9._@:\-\[\]]{1,200}$")
OBJECT_CHAR = "￼"
MAX_TEXT = 4000

# Set by --demo and by the tests: a local database standing in for the Mac.
LOCAL_DB = None
LOCAL_CONTACTS = None


class BridgeError(Exception):
    pass


# ----------------------------------------------------------------- settings

def load_config():
    """Where the Mac is. The file first, then the environment on top of it."""
    cfg = {"mac": "", "jump": "", "key": "", "key_on": "jump"}
    try:
        with open(CONFIG_PATH) as f:
            data = json.load(f)
        if isinstance(data, dict):
            cfg.update({k: str(v) for k, v in data.items() if k in cfg and v is not None})
    except FileNotFoundError:
        pass
    except (OSError, ValueError) as e:
        raise BridgeError(f"Can't read {CONFIG_PATH}: {e}")
    for key, env in (("mac", "IMSG_MAC"), ("jump", "IMSG_JUMP"), ("key", "IMSG_KEY")):
        if os.environ.get(env):
            cfg[key] = os.environ[env]
    if not cfg["mac"]:
        raise BridgeError(f"No Mac is set up yet. Put its address in {CONFIG_PATH} "
                          "(see config.example.json), then run: imsg doctor")
    for key in ("mac", "jump"):
        if cfg[key] and (not HOST_OK.match(cfg[key]) or cfg[key].startswith("-")):
            raise BridgeError(f"The “{key}” setting has characters that don't belong in an address.")
    return cfg


def ssh_command(cfg, cmd):
    """The ssh command line that runs `cmd` on the Mac."""
    os.makedirs(RUNTIME, mode=0o700, exist_ok=True)
    base = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", "-o", "ControlMaster=auto",
            "-o", f"ControlPath={RUNTIME}/cm-%C", "-o", "ControlPersist=300"]
    if cfg["jump"] and cfg["key_on"] == "jump":
        # The key that opens the Mac lives on the jump host, so hop by hand.
        key = f"-i {shlex.quote(cfg['key'])} " if cfg["key"] else ""
        inner = ("ssh -o BatchMode=yes -o ConnectTimeout=10 -o ControlMaster=auto "
                 "-o ControlPath=~/.ssh/cm-imsg-%C -o ControlPersist=300 "
                 f"{key}{cfg['mac']} {shlex.quote(cmd)}")
        return base + [cfg["jump"], inner]
    if cfg["jump"]:
        base += ["-J", cfg["jump"]]
    if cfg["key"]:
        base += ["-i", os.path.expanduser(cfg["key"])]
    return base + [cfg["mac"], cmd]


def remote(cmd, stdin="", timeout=45):
    """Run one command on the Mac and return what it printed."""
    try:
        p = subprocess.run(ssh_command(load_config(), cmd), input=stdin.encode(),
                           capture_output=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise BridgeError("The Mac did not answer in time. It may be asleep.")
    err = p.stderr.decode(errors="replace").strip()
    if p.returncode == 255:
        last = err.splitlines()[-1] if err else ""
        raise BridgeError(("Can't reach the Mac. " + last).strip())
    if p.returncode != 0:
        raise BridgeError(err or f"The command on the Mac failed (exit {p.returncode}).")
    return p.stdout.decode(errors="replace")


def query(sql):
    """Run SQL against the Messages database; return a list of rows of strings."""
    if LOCAL_DB:
        db = sqlite3.connect(f"file:{LOCAL_DB}?mode=ro", uri=True)
        try:
            rows = []
            for statement in sql.split(";"):
                if statement.strip():
                    rows += [["" if v is None else str(v) for v in r] for r in db.execute(statement)]
            return rows
        finally:
            db.close()
    out = remote(CHAT_DB, sql)
    return [r.split(US) for r in out.split(RS) if r.strip("\n")]


def unhex(s):
    return bytes.fromhex(s).decode("utf-8", errors="replace")


def lit(s):
    return "'" + s.replace("'", "''") + "'"


def unix(apple_ns):
    return int(apple_ns) // 1_000_000_000 + APPLE_EPOCH if apple_ns else 0


# ----------------------------------------------------------------- contacts

def handle_key(h):
    h = h.strip()
    if "@" in h:
        return h.lower()
    d = re.sub(r"\D", "", h)
    return d[-10:] if len(d) >= 10 else d


CONTACT_SQL = (
    "select r.ZFIRSTNAME, r.ZLASTNAME, r.ZORGANIZATION, r.ZNICKNAME, p.ZFULLNUMBER "
    "from ZABCDPHONENUMBER p join ZABCDRECORD r on r.Z_PK=p.ZOWNER; "
    "select r.ZFIRSTNAME, r.ZLASTNAME, r.ZORGANIZATION, r.ZNICKNAME, e.ZADDRESS "
    "from ZABCDEMAILADDRESS e join ZABCDRECORD r on r.Z_PK=e.ZOWNER;")


def contacts(refresh=False):
    """Map of handle key -> name, from the Mac's Contacts. Cached for the login session."""
    if LOCAL_CONTACTS is not None:
        return LOCAL_CONTACTS
    path = os.path.join(RUNTIME, "contacts.json")
    if not refresh:
        try:
            if time.time() - os.path.getmtime(path) < 6 * 3600:
                with open(path) as f:
                    return json.load(f)
        except (OSError, ValueError):
            pass
    cmd = ("for f in Library/Application\\ Support/AddressBook/Sources/*/AddressBook-v22.abcddb "
           "Library/Application\\ Support/AddressBook/AddressBook-v22.abcddb; do "
           f"[ -f \"$f\" ] && sqlite3 -readonly -ascii \"$f\" {shlex.quote(CONTACT_SQL)}; done; true")
    names = {}
    for row in (r.split(US) for r in remote(cmd).split(RS) if r.strip("\n")):
        if len(row) != 5 or not row[4]:
            continue
        first, last, org, nick, handle = (x.strip() for x in row)
        name = " ".join(x for x in (first, last) if x) or nick or org
        if name:
            names.setdefault(handle_key(handle), name)
    os.makedirs(RUNTIME, mode=0o700, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(names, f)
    return names


def handle_for(key):
    """A contact key (see handle_key) as something Messages can be sent to."""
    return key if "@" in key else "+1" + key if len(key) == 10 else "+" + key


def people(limit=5000):
    """Everyone in Contacts, one row per name, for suggesting who to write to.
    A person with several numbers or addresses is listed by a phone number."""
    found = {}
    for key, name in contacts().items():
        found.setdefault(name, []).append(key)
    out = []
    for name in sorted(found, key=str.lower)[:limit]:
        keys = found[name]
        out.append({"id": handle_for(next((k for k in keys if "@" not in k), keys[0])), "name": name})
    return out


def name_for(handle, names):
    return names.get(handle_key(handle)) or handle


# -------------------------------------------------------------------- reads

def snippet(text, has_attachment):
    t = re.sub(r"\s+", " ", text.replace(OBJECT_CHAR, "")).strip()
    return t or ("Attachment" if has_attachment else "")


def new_target(handle, name=""):
    return {"id": handle, "guid": "", "name": name or handle, "group": False, "service": "iMessage",
            "people": [], "time": 0, "last_rowid": 0, "from_me": False, "text": ""}


def list_chats(limit=25):
    k = max(limit * 3, 30)
    rows = query(
        f"with l as (select chat_id, max(message_date) md from chat_message_join "
        f"group by chat_id order by md desc limit {int(k)}) "
        "select c.ROWID, c.guid, c.chat_identifier, coalesce(c.display_name,''), c.style, "
        "coalesce(c.service_name,''), l.md, m.ROWID, m.is_from_me, "
        "hex(substr(coalesce(m.text,''),1,200)), m.cache_has_attachments, m.associated_message_type, "
        "coalesce((select group_concat(h.id, char(9)) from chat_handle_join ch join handle h "
        "on h.ROWID=ch.handle_id where ch.chat_id=c.ROWID),'') "
        "from l join chat c on c.ROWID=l.chat_id "
        "join chat_message_join j on j.chat_id=l.chat_id and j.message_date=l.md "
        "join message m on m.ROWID=j.message_id order by l.md desc;")
    names = contacts()
    seen, chats = set(), []
    for r in rows:
        if len(r) != 13 or not IDENT_OK.match(r[2]):
            continue
        ident, group = r[2], r[4] == "43"
        if ident in seen:          # one person's text-message and iMessage threads are one chat here
            continue
        seen.add(ident)
        people = [p for p in r[12].split("\t") if p]
        if group:
            title = r[3] or ", ".join(name_for(p, names).split(" ")[0] for p in people[:4]) or "Group"
        else:
            title = name_for(ident, names)
        chats.append({
            "id": ident, "guid": r[1], "name": title, "group": group, "service": r[5],
            "people": [name_for(p, names) for p in people] if group else [],
            "time": unix(r[6]), "last_rowid": int(r[7]), "from_me": r[8] == "1",
            "text": snippet(unhex(r[9]), r[10] == "1"),
        })
        if len(chats) >= limit:
            break
    return chats


def read_thread(ident, limit=40):
    if not IDENT_OK.match(ident):
        raise BridgeError("That doesn't look like a chat id.")
    rows = query(
        "select m.ROWID, m.date, m.is_from_me, hex(coalesce(m.text,'')), coalesce(h.id,''), "
        "m.cache_has_attachments, m.associated_message_type, coalesce(m.service,''), "
        "m.is_delivered, m.error, "
        "coalesce((select group_concat(coalesce(a.transfer_name,'file'), char(9)) "
        "from message_attachment_join maj join attachment a on a.ROWID=maj.attachment_id "
        "where maj.message_id=m.ROWID),'') "
        "from message m join chat_message_join j on j.message_id=m.ROWID "
        "join chat c on c.ROWID=j.chat_id left join handle h on h.ROWID=m.handle_id "
        f"where c.chat_identifier={lit(ident)} and m.item_type=0 "
        f"group by m.ROWID order by m.date desc limit {int(limit)};")
    names = contacts()
    out = []
    for r in reversed(rows):
        if len(r) != 11:
            continue
        out.append({
            "rowid": int(r[0]), "time": unix(r[1]), "from_me": r[2] == "1",
            "text": unhex(r[3]).replace(OBJECT_CHAR, "").strip(),
            "sender": "me" if r[2] == "1" else name_for(r[4], names) if r[4] else "",
            "attachments": [a for a in r[10].split("\t") if a] if r[5] == "1" else [],
            "reaction": r[6] != "0", "service": r[7],
            "delivered": r[8] == "1", "error": int(r[9] or 0),
        })
    return out


def poll(since):
    """Incoming messages newer than a message number that haven't been read on
    another device, plus the newest message number."""
    rows = query(
        "select 'max', coalesce(max(ROWID),0) from message; "
        "select 'new', m.ROWID, m.date, c.chat_identifier, c.style, coalesce(c.display_name,''), "
        "coalesce(h.id,''), hex(substr(coalesce(m.text,''),1,200)), m.cache_has_attachments "
        "from message m join chat_message_join j on j.message_id=m.ROWID "
        "join chat c on c.ROWID=j.chat_id left join handle h on h.ROWID=m.handle_id "
        f"where m.ROWID > {int(since)} and m.is_from_me=0 and m.item_type=0 and m.is_read=0 "
        "and m.associated_message_type=0 group by m.ROWID order by m.ROWID limit 50;")
    names = contacts() if any(r[0] == "new" for r in rows) else {}
    newest, new = int(since), []
    for r in rows:
        if r[0] == "max":
            newest = int(r[1])
        elif r[0] == "new" and len(r) == 9:
            sender = name_for(r[6], names) if r[6] else ""
            new.append({"rowid": int(r[1]), "time": unix(r[2]), "id": r[3], "group": r[4] == "43",
                        "name": r[5] or (sender if r[4] != "43" else "Group"), "sender": sender,
                        "text": snippet(unhex(r[7]), r[8] == "1")})
    return {"newest": newest, "new": new}


def newest_rowid():
    return int(query("select coalesce(max(ROWID),0) from message;")[0][0])


# --------------------------------------------------------------------- send

SEND_ERRORS = (
    ("exit 142", "Messages on the Mac did not answer. It may be showing a permission prompt on its own screen."),
    ("-1712", "Messages on the Mac did not answer. It may be showing a permission prompt on its own screen."),
    ("-10810", "Nobody is logged in at the Mac. Someone has to log in to its Messages account there."),
    ("-1728", "Messages on the Mac doesn't have that conversation loaded. Open it once on the Mac, or send to "
              "the person's number."),
    ("-1743", "The Mac hasn't allowed remote login to control Messages. Run: imsg doctor"),
)
MESSAGE_ERRORS = {22: "It couldn't go as an iMessage. Send again to try it as a text message.",
                  4: "The Mac logged a text-message error. The iPhone may still have delivered it."}


def explain_send_error(text):
    for marker, meaning in SEND_ERRORS:
        if marker in text:
            return meaning
    return text


def as_literal(text):
    """An AppleScript expression for the text, safe to place in a script."""
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    return " & linefeed & ".join('"' + l.replace("\\", "\\\\").replace('"', '\\"') + '"' for l in lines)


def decide_service(ident):
    """iMessage or SMS for a one-to-one chat. A scripted send never falls back
    to a text message the way the Messages app does, so choose up front: a
    failed iMessage to a phone number means text message next time; otherwise
    go by how the person last wrote."""
    if "@" in ident:
        return "iMessage"
    rows = query(
        "select m.is_from_me, coalesce(m.service,''), m.error from message m "
        "join chat_message_join j on j.message_id=m.ROWID join chat c on c.ROWID=j.chat_id "
        f"where c.chat_identifier={lit(ident)} and m.item_type=0 and m.associated_message_type=0 "
        "group by m.ROWID order by m.date desc limit 30;")
    own = next((r for r in rows if r[0] == "1"), None)
    if own and own[1] == "iMessage" and own[2] not in ("", "0") and rows[0] is own:
        return "SMS"
    theirs = next((r for r in rows if r[0] == "0"), None)
    if theirs:
        return "iMessage" if theirs[1] == "iMessage" else "SMS"
    if own and own[2] in ("", "0"):
        return "iMessage" if own[1] == "iMessage" else "SMS"
    return "iMessage"


def send_script(target, text, service="iMessage", dry_run=False):
    """The AppleScript that sends `text`. target: {'id','guid','group'}."""
    if target["group"]:
        if not GUID_OK.match(target["guid"]):
            raise BridgeError("That group chat's id has characters I won't pass on.")
        resolve = f'set who to chat id "{target["guid"]}"'
    else:
        if not HANDLE_OK.match(target["id"]):
            raise BridgeError("That doesn't look like a phone number or email address.")
        svc = "SMS" if service == "SMS" else "iMessage"
        resolve = (f"set acct to 1st account whose service type = {svc}\n"
                   f'\tset who to participant "{target["id"]}" of acct')
    action = "return (id of who) as text" if dry_run else 'send msg to who\n\treturn "sent"'
    return (f"set msg to {as_literal(text)}\n"
            f'tell application "Messages"\n\t{resolve}\n\t{action}\nend tell\n')


def send(target, text, service=None, dry_run=False):
    if not text.strip():
        raise BridgeError("There's no message text.")
    if len(text) > MAX_TEXT or "\x00" in text:
        raise BridgeError(f"That message is too long (the limit is {MAX_TEXT} characters).")
    if not target["group"] and service is None:
        service = decide_service(target["id"])
    script = send_script(target, text, service or "iMessage", dry_run)
    before = 0 if dry_run else newest_rowid()
    try:
        # The script goes in on standard input, so the text never appears in a process list.
        out = remote("perl -e 'alarm 40; exec @ARGV' osascript -", script, timeout=60).strip()
    except BridgeError as e:
        raise BridgeError(explain_send_error(str(e)))
    if dry_run:
        return {"dry_run": True, "resolved": bool(out), "service": service or ""}
    result = {"sent": False, "delivered": False, "error": 0, "service": service or ""}
    for _ in range(6):                         # wait up to ~12 s for the Mac to record it
        time.sleep(2)
        rows = query(
            "select m.is_sent, m.is_delivered, m.error, coalesce(m.service,'') from message m "
            "join chat_message_join j on j.message_id=m.ROWID join chat c on c.ROWID=j.chat_id "
            f"where m.ROWID > {before} and m.is_from_me=1 and c.chat_identifier={lit(target['id'])} "
            "order by m.ROWID desc limit 1;")
        if rows and len(rows[0]) == 4:
            r = rows[0]
            result = {"sent": r[0] == "1", "delivered": r[1] == "1", "error": int(r[2] or 0), "service": r[3]}
            if result["delivered"] or result["error"] or (result["sent"] and r[3] != "iMessage"):
                break
    if result["error"]:
        result["why"] = MESSAGE_ERRORS.get(result["error"], "")
    return result


def resolve_target(who, chats=None):
    """Turn what was typed (chat id, number, email or part of a name) into a target."""
    who = who.strip()
    if re.match(r"^[+()\d\s.\-]{7,}$", who):          # a phone number typed with spaces or dashes
        who = ("+" if who.startswith("+") else "") + re.sub(r"\D", "", who)
    chats = chats if chats is not None else list_chats(60)
    for c in chats:
        if c["id"] == who:
            return c
    if HANDLE_OK.match(who):
        key = handle_key(who)
        for c in chats:
            if not c["group"] and handle_key(c["id"]) == key:
                return c
        digits = re.sub(r"\D", "", who)
        if "@" not in who:
            who = "+" + digits if who.startswith("+") else "+1" + digits if len(digits) == 10 else "+" + digits
        return new_target(who, name_for(who, contacts()))
    hits = [c for c in chats if who.lower() in c["name"].lower()]
    exact = [c for c in hits if c["name"].lower() == who.lower()]
    if len(exact) == 1 or len(hits) == 1:
        return (exact or hits)[0]
    if hits:
        raise BridgeError("More than one chat matches: " + "; ".join(f"{c['name']} ({c['id']})" for c in hits[:6]))
    found = {}
    for key, name in contacts().items():
        if who.lower() in name.lower():
            found.setdefault(name, []).append(key)
    names = [n for n in found if n.lower() == who.lower()] or list(found)
    if len(names) == 1:
        keys = found[names[0]]
        return new_target(handle_for(next((k for k in keys if "@" not in k), keys[0])), names[0])
    if names:
        raise BridgeError("More than one contact matches: " + "; ".join(sorted(names)[:6]))
    raise BridgeError(f"Nobody matches “{who}”. Use a phone number or email for someone new.")


# ------------------------------------------------------------------- doctor

def doctor():
    """Test each link between this machine and Messages on the Mac. Returns
    a list of (state, what, advice); state is ok, warn or fail."""
    checks = []

    def add(state, what, advice=""):
        checks.append({"state": state, "check": what, "advice": advice})

    try:
        cfg = load_config()
    except BridgeError as e:
        add("fail", "Settings", str(e))
        return checks
    add("ok", "Settings", "through a jump host" if cfg["jump"] else "straight to the Mac")
    try:
        remote("true", timeout=30)
        add("ok", "SSH to the Mac")
    except BridgeError as e:
        add("fail", "SSH to the Mac", f"{e} Check the address, that Remote Login is on (System Preferences → "
            "Sharing), that your key is in the Mac's authorized_keys, and that the Mac is awake.")
        return checks
    try:
        n = int(query("select count(*) from message;")[0][0])
        add("ok", "Reading messages", f"{n:,} messages")
    except (BridgeError, ValueError, IndexError) as e:
        add("fail", "Reading messages", "On the Mac: System Preferences → Security & Privacy → Privacy → Full "
            f"Disk Access, tick sshd-keygen-wrapper (“Allow full disk access for remote users”). [{str(e)[:120]}]")
    probe = remote(
        "launchctl print gui/$(id -u) >/dev/null 2>&1 && echo gui=yes || echo gui=no; "
        "pgrep -x Messages >/dev/null && echo app=yes || echo app=no; "
        "echo sleep=$(pmset -g 2>/dev/null | awk '$1==\"sleep\"{print $2}'); "
        "echo ver=$(sw_vers -productVersion)", timeout=30)
    facts = dict(l.split("=", 1) for l in probe.split() if "=" in l)
    add("ok" if facts.get("gui") == "yes" else "fail", "Someone logged in at the Mac",
        "" if facts.get("gui") == "yes" else "Log in to the account that has Messages, at the Mac itself. "
        "Sending needs its desktop session; this is also needed after every restart of the Mac.")
    add("ok" if facts.get("app") == "yes" else "warn", "Messages app running",
        "" if facts.get("app") == "yes" else "It will be started by the first send. Open it once and sign in.")
    try:
        out = remote("perl -e 'alarm 20; exec @ARGV' osascript -",
                     'tell application "Messages"\n\tset a to (count of (accounts whose service type = iMessage '
                     'and enabled is true))\n\tset b to (count of (accounts whose service type = SMS))\n'
                     '\treturn (a as text) & " " & (b as text)\nend tell\n', timeout=40).split()
        add("ok" if out[:1] != ["0"] else "fail", "Permission to control Messages",
            "" if out[:1] != ["0"] else "Messages isn't signed in to iMessage on the Mac.")
        add("ok" if out[1:2] not in ([], ["0"]) else "warn", "Text messages (green bubbles)",
            "The Mac has a text-message account. Sending also needs Text Message Forwarding switched on "
            "for this Mac on the iPhone (Settings → Messages)." if out[1:2] not in ([], ["0"]) else
            "No text-message account on the Mac. Turn on Text Message Forwarding for this Mac on the "
            "iPhone (Settings → Messages) to send to people without iMessage.")
    except (BridgeError, IndexError) as e:
        add("fail", "Permission to control Messages", explain_send_error(str(e)) +
            " The first attempt shows a prompt on the Mac's own screen: click OK there, then run this again.")
    add("ok" if facts.get("sleep") == "0" else "warn", "Mac stays awake",
        "" if facts.get("sleep") == "0" else "The Mac is set to sleep, and nothing works while it sleeps. "
        "On the Mac: sudo pmset -c sleep 0 (a closed lid still sleeps unless you also prevent that).")
    try:
        add("ok", "Contact names", f"{len(contacts(refresh=True)):,} found")
    except BridgeError:
        add("warn", "Contact names", "Couldn't read Contacts on the Mac; numbers will show without names.")
    add("ok", "macOS version", facts.get("ver", "unknown"))
    return checks


# --------------------------------------------------------------------- demo

DEMO_SCHEMA = """
create table message (ROWID integer primary key, guid text, text text, handle_id integer default 0,
  service text, date integer, is_from_me integer default 0, is_read integer default 0,
  is_sent integer default 0, is_delivered integer default 0, error integer default 0,
  item_type integer default 0, associated_message_type integer default 0,
  cache_has_attachments integer default 0);
create table chat (ROWID integer primary key, guid text, chat_identifier text, display_name text,
  style integer, service_name text, group_id text);
create table handle (ROWID integer primary key, id text, service text);
create table chat_message_join (chat_id integer, message_id integer, message_date integer);
create table chat_handle_join (chat_id integer, handle_id integer);
create table attachment (ROWID integer primary key, transfer_name text, filename text);
create table message_attachment_join (message_id integer, attachment_id integer);
"""
DEMO_CONTACTS = {"5550100001": "Avery Example", "5550100002": "Blake Sample",
                 "casey@example.com": "Casey Placeholder", "5550100004": "Devon Standin"}


def build_demo_db(path, now=None):
    """A small made-up Messages database: what --demo and the tests read."""
    now = int(now or time.time())
    if os.path.exists(path):
        os.remove(path)
    db = sqlite3.connect(path)
    db.executescript(DEMO_SCHEMA)
    handles = {"+15550100001": 1, "+15550100002": 2, "casey@example.com": 3}
    for h, i in handles.items():
        db.execute("insert into handle values (?,?,?)", (i, h, "iMessage"))
    chats = [  # rowid, guid, identifier, display name, style, service, members
        (1, "iMessage;-;+15550100001", "+15550100001", None, 45, "iMessage", [1]),
        (2, "iMessage;+;chat0000000001", "chat0000000001", "Trail Crew", 43, "iMessage", [1, 2, 3]),
        (3, "SMS;-;+15550100002", "+15550100002", None, 45, "SMS", [2]),
        (4, "iMessage;-;casey@example.com", "casey@example.com", None, 45, "iMessage", [3]),
        (5, "SMS;-;+15550100001", "+15550100001", None, 45, "SMS", [1]),
    ]
    for rowid, guid, ident, name, style, service, members in chats:
        db.execute("insert into chat values (?,?,?,?,?,?,?)", (rowid, guid, ident, name, style, service, guid))
        db.executemany("insert into chat_handle_join values (?,?)", [(rowid, m) for m in members])
    messages = [  # chat, seconds ago, from me, handle, service, text, read, tapback, attachment
        (5, 900000, 0, 1, "SMS", "Old text message from before iMessage.", 1, 0, None),
        (4, 262000, 0, 3, "iMessage", "Here are the notes from Tuesday.", 1, 0, None),
        (4, 259200, 1, 0, "iMessage", "Thanks for the notes, I'll read them tonight.", 1, 0, None),
        (3, 90000, 1, 0, "SMS", "Did the photo come through?", 1, 0, None),
        (3, 86400, 0, 2, "SMS", "￼", 1, 0, "IMG_0042.jpeg"),
        (2, 7200, 0, 2, "iMessage", "Who has the course markers?", 1, 0, None),
        (2, 3600, 1, 0, "iMessage", "I'll bring the course markers.", 1, 0, None),
        (2, 3500, 0, 3, "iMessage", "Liked “I'll bring the course markers.”", 0, 2001, None),
        (1, 3000, 0, 1, "iMessage", "Are we still on for Saturday?", 1, 0, None),
        (1, 2400, 1, 0, "iMessage", "Yes. 7 am at the trailhead?", 1, 0, None),
        (1, 1800, 0, 1, "iMessage", "Perfect. I'll bring coffee.", 1, 0, None),
        (1, 1200, 1, 0, "iMessage", "Great, I've got the maps.", 1, 0, None),
        (1, 180, 0, 1, "iMessage", "Sounds good, see you at the trailhead at 7.", 0, 0, None),
    ]
    for i, (chat, ago, me, handle, service, text, read, tapback, attachment) in enumerate(messages, start=9001):
        date = (now - ago - APPLE_EPOCH) * 1_000_000_000
        db.execute("insert into message (ROWID, guid, text, handle_id, service, date, is_from_me, is_read, "
                   "is_sent, is_delivered, associated_message_type, cache_has_attachments) "
                   "values (?,?,?,?,?,?,?,?,?,?,?,?)",
                   (i, f"demo-{i}", text, handle, service, date, me, read, me, me, tapback, 1 if attachment else 0))
        db.execute("insert into chat_message_join values (?,?,?)", (chat, i, date))
        if attachment:
            db.execute("insert into attachment values (?,?,?)", (i, attachment, "~/Library/Messages/x"))
            db.execute("insert into message_attachment_join values (?,?)", (i, i))
    db.commit()
    db.close()
    return path


def use_demo():
    global LOCAL_DB, LOCAL_CONTACTS
    os.makedirs(RUNTIME, mode=0o700, exist_ok=True)
    LOCAL_DB = build_demo_db(os.path.join(RUNTIME, f"demo-{os.getpid()}.sqlite"))
    LOCAL_CONTACTS = dict(DEMO_CONTACTS)


# ---------------------------------------------------------------------- cli

def when(ts):
    lt, now = time.localtime(ts), time.localtime()
    if lt[:3] == now[:3]:
        return time.strftime("%-I:%M %p", lt)
    if time.time() - ts < 6 * 86400:
        return time.strftime("%a %-I:%M %p", lt)
    return time.strftime("%b %-d, %Y" if lt.tm_year != now.tm_year else "%b %-d", lt)


def poll_saved(since=None, keep=False):
    """poll() from the saved marker. One caller at a time, so two bars on two
    monitors asking at once never both announce the same message."""
    os.makedirs(STATE, mode=0o700, exist_ok=True)
    with open(os.path.join(STATE, "seen"), "a+") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        f.seek(0)
        try:
            saved = int(f.read().strip() or 0)
        except ValueError:
            saved = 0
        start = saved if since is None else since
        # First run: start from now rather than announcing the whole history.
        res = {"newest": newest_rowid(), "new": []} if start == 0 else poll(start)
        if not keep:
            f.seek(0)
            f.truncate()
            f.write(str(res["newest"]))
    return res


def main(argv=None):
    ap = argparse.ArgumentParser(prog="imsg", description="iMessage from Linux through a Mac you own.")
    ap.add_argument("--json", action="store_true", help="machine-readable output")
    ap.add_argument("--demo", action="store_true", help="made-up conversations, no Mac needed")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("doctor", help="test the connection to the Mac step by step")
    sub.add_parser("status", help="one-line check of the bridge")
    p = sub.add_parser("chats", help="recent conversations")
    p.add_argument("-n", type=int, default=20)
    p = sub.add_parser("read", help="show one conversation")
    p.add_argument("who")
    p.add_argument("-n", type=int, default=30)
    p = sub.add_parser("send", help="send a message")
    p.add_argument("who")
    p.add_argument("text", nargs="*")
    p.add_argument("--stdin", action="store_true", help="read the message text from standard input")
    p.add_argument("--yes", action="store_true", help="don't ask before sending")
    p.add_argument("--sms", action="store_true", help="send as a text message")
    p.add_argument("--imessage", action="store_true", help="send as an iMessage")
    p.add_argument("--dry-run", action="store_true", help="check the recipient with Messages, send nothing")
    p = sub.add_parser("poll", help="unread incoming messages since the last one seen")
    p.add_argument("--since", type=int, help="message number (default: the saved one)")
    p.add_argument("--keep", action="store_true", help="don't move the saved marker")
    sub.add_parser("contacts", help="reload contact names from the Mac")
    sub.add_parser("people", help="everyone in Contacts, for suggesting who to write to")
    p = sub.add_parser("resolve", help="find who a name, number or email is")
    p.add_argument("who")
    a = ap.parse_args(argv)
    demo = a.demo or os.environ.get("IMSG_DEMO") == "1"
    if demo:
        use_demo()

    def emit(obj, text):
        print(json.dumps(obj) if a.json else text)

    try:
        if a.cmd == "doctor":
            checks = [{"state": "ok", "check": "Demo", "advice": "made-up data, no Mac"}] if demo else doctor()
            mark = {"ok": " ok ", "warn": "WARN", "fail": "FAIL"}
            emit(checks, "\n".join(f"[{mark[c['state']]}] {c['check']}" + (f": {c['advice']}" if c["advice"] else "")
                                   for c in checks))
            return 1 if any(c["state"] == "fail" for c in checks) else 0

        if a.cmd == "status":
            r = query("select count(*), max(date) from message;")[0]
            st = {"ok": True, "messages": int(r[0]), "newest": unix(r[1])}
            emit(st, f"Bridge is working. {st['messages']:,} messages, newest {when(st['newest'])}.")
            return 0

        if a.cmd == "chats":
            chats = list_chats(a.n)
            emit(chats, "\n".join(
                f"{when(c['time']):>14}  {c['name'][:28]:<28}  {'me: ' if c['from_me'] else ''}{c['text'][:60]}"
                for c in chats) or "No conversations.")
            return 0

        if a.cmd == "read":
            target = resolve_target(a.who)
            msgs = read_thread(target["id"], a.n)
            lines = [f"— {target['name']} —"]
            for m in msgs:
                body = m["text"] or ""
                if m["attachments"]:
                    body = (body + " " if body else "") + "[" + ", ".join(m["attachments"]) + "]"
                lines.append(f"{when(m['time']):>14}  {m['sender'] or '?'}: {body}")
            emit({"chat": target, "messages": msgs}, "\n".join(lines))
            return 0

        if a.cmd == "send":
            text = sys.stdin.read().rstrip("\n") if a.stdin else " ".join(a.text)
            if not text.strip() and not a.dry_run:
                raise BridgeError("There's no message text.")
            target = resolve_target(a.who)
            service = "SMS" if a.sms else "iMessage" if a.imessage else None
            if demo and not a.dry_run:
                emit({"sent": True, "delivered": True, "error": 0, "service": "iMessage", "demo": True},
                     "Demo: nothing was sent.")
                return 0
            if a.dry_run:
                if demo:
                    res = {"dry_run": True, "resolved": True, "service": service or decide_service(target["id"])}
                else:
                    res = send(target, text or "test", service, dry_run=True)
                emit(res, f"Messages knows {target['name']} ({target['id']}). Nothing was sent.")
                return 0
            if not a.yes:
                if not sys.stdin.isatty() or a.stdin:
                    raise BridgeError("Add --yes to send without being asked.")
                print(f"To: {target['name']} ({target['id']})\n\n{text}\n")
                if input("Send this? [y/N] ").strip().lower() not in ("y", "yes"):
                    print("Not sent.")
                    return 1
            res = send(target, text, service)
            ok = res["sent"] and not res["error"]
            kind = "text message" if res["service"] not in ("", "iMessage") else "iMessage"
            emit(res, (f"Delivered ({kind})." if res["delivered"] else f"Sent as a {kind}." if ok
                       else res.get("why") or f"The Mac reports it did not go out (error {res['error']})."))
            return 0 if ok else 1

        if a.cmd == "poll":
            res = {"newest": newest_rowid(), "new": []} if demo else poll_saved(a.since, a.keep)
            emit(res, "\n".join(f"{when(m['time']):>14}  {m['name']}: {m['text']}" for m in res["new"])
                 or "Nothing new.")
            return 0

        if a.cmd == "resolve":
            t = resolve_target(a.who)
            emit(t, f"{t['name']} ({t['id']})")
            return 0

        if a.cmd == "people":
            everyone = people()
            emit(everyone, "\n".join(f"{p['name']} ({p['id']})" for p in everyone) or "No contacts.")
            return 0

        if a.cmd == "contacts":
            n = len(contacts(refresh=True))
            emit({"contacts": n}, f"Loaded {n} contact names from the Mac.")
            return 0
    except BridgeError as e:
        if a.json:
            print(json.dumps({"error": str(e)}))
        else:
            print(f"imsg: {e}", file=sys.stderr)
        return 2
    finally:
        if demo and LOCAL_DB and os.path.exists(LOCAL_DB):
            os.remove(LOCAL_DB)
    return 0


if __name__ == "__main__":
    sys.exit(main())
