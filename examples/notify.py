#!/usr/bin/env python3
"""Desktop notifications for new iMessages on any Linux desktop.

Run it every minute from a systemd timer or cron. It needs `imsg` on your
path and `notify-send` (libnotify), which most desktops already have.
"""
import json
import subprocess

out = subprocess.run(["imsg", "--json", "poll"], capture_output=True, text=True, timeout=60)
if out.returncode == 0:
    for m in json.loads(out.stdout)["new"]:
        who = f"{m['sender']} in {m['name']}" if m["group"] else m["name"]
        # "--" stops a message that starts with a dash being read as an option.
        subprocess.run(["notify-send", "--app-name=Messages", "--", who or "Messages", m["text"] or "New message"])
