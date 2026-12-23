"""Tests for imsg. They read a small made-up Messages database, so they need
no Mac and send nothing. Run:  python3 -m unittest discover -s tests"""
import io
import json
import os
import sqlite3
import sys
import tempfile
import unittest
from contextlib import redirect_stdout

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import imsg  # noqa: E402

NOW = 1_800_000_000


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.db = imsg.build_demo_db(os.path.join(self.dir.name, "chat.db"), now=NOW)
        imsg.LOCAL_DB, imsg.LOCAL_CONTACTS = self.db, dict(imsg.DEMO_CONTACTS)
        self.addCleanup(lambda: (setattr(imsg, "LOCAL_DB", None), setattr(imsg, "LOCAL_CONTACTS", None)))
        self.calls = []
        self._remote = imsg.remote
        imsg.remote = lambda cmd, stdin="", timeout=45: self.calls.append((cmd, stdin)) or "ok\n"
        self.addCleanup(lambda: setattr(imsg, "remote", self._remote))

    def add(self, chat, text, me=0, handle=1, service="iMessage", error=0, read=0, sent=None, delivered=None):
        db = sqlite3.connect(self.db)
        rowid = db.execute("select max(ROWID) from message").fetchone()[0] + 1
        date = db.execute("select max(date) from message").fetchone()[0] + 10**9
        db.execute("insert into message (ROWID, guid, text, handle_id, service, date, is_from_me, is_read, "
                   "is_sent, is_delivered, error) values (?,?,?,?,?,?,?,?,?,?,?)",
                   (rowid, f"t-{rowid}", text, 0 if me else handle, service, date, me, read,
                    me if sent is None else sent, me if delivered is None else delivered, error))
        db.execute("insert into chat_message_join values (?,?,?)", (chat, rowid, date))
        db.commit()
        db.close()
        return rowid


class Reading(Base):
    def test_chats_are_newest_first_and_named_from_contacts(self):
        chats = imsg.list_chats(10)
        self.assertEqual([c["name"] for c in chats],
                         ["Avery Example", "Trail Crew", "Blake Sample", "Casey Placeholder"])
        self.assertEqual(chats, sorted(chats, key=lambda c: -c["time"]))

    def test_one_persons_text_and_imessage_threads_are_one_chat(self):
        ids = [c["id"] for c in imsg.list_chats(10)]
        self.assertEqual(ids.count("+15550100001"), 1)
        texts = [m["text"] for m in imsg.read_thread("+15550100001")]
        self.assertIn("Old text message from before iMessage.", texts)
        self.assertEqual(texts[-1], "Sounds good, see you at the trailhead at 7.")

    def test_group_lists_people_and_names_senders(self):
        group = next(c for c in imsg.list_chats(10) if c["group"])
        self.assertEqual(len(group["people"]), 3)
        senders = {m["sender"] for m in imsg.read_thread(group["id"])}
        self.assertEqual(senders, {"me", "Blake Sample", "Casey Placeholder"})

    def test_attachment_only_message_is_kept_and_labelled(self):
        blake = next(c for c in imsg.list_chats(10) if c["name"] == "Blake Sample")
        self.assertEqual(blake["text"], "Attachment")
        last = imsg.read_thread(blake["id"])[-1]
        self.assertEqual((last["text"], last["attachments"]), ("", ["IMG_0042.jpeg"]))

    def test_tapbacks_are_flagged(self):
        thread = imsg.read_thread("chat0000000001")
        self.assertEqual([m["reaction"] for m in thread], [False, False, True])

    def test_times_are_unix_seconds(self):
        self.assertEqual(imsg.list_chats(1)[0]["time"], NOW - 180)

    def test_a_chat_id_with_odd_characters_is_refused(self):
        for bad in ("x' or 1=1 --", "a b", "-rf", ""):
            with self.assertRaises(imsg.BridgeError):
                imsg.read_thread(bad)


class Polling(Base):
    def test_only_unread_incoming_messages_and_no_tapbacks(self):
        res = imsg.poll(9000)
        self.assertEqual([m["text"] for m in res["new"]], ["Sounds good, see you at the trailhead at 7."])
        self.assertEqual(res["newest"], 9013)

    def test_nothing_older_than_the_marker(self):
        self.assertEqual(imsg.poll(9013)["new"], [])

    def test_new_message_is_reported_once_it_arrives(self):
        self.add(2, "Running late", handle=2)
        res = imsg.poll(9013)
        self.assertEqual([(m["name"], m["sender"], m["group"]) for m in res["new"]],
                         [("Trail Crew", "Blake Sample", True)])

    def test_my_own_and_already_read_messages_are_not_reported(self):
        self.add(1, "from me", me=1)
        self.add(1, "read on the phone", read=1)
        self.assertEqual(imsg.poll(9013)["new"], [])

    def test_first_run_starts_from_now_and_the_marker_moves(self):
        state = os.path.join(self.dir.name, "state")
        old, imsg.STATE = imsg.STATE, state
        self.addCleanup(lambda: setattr(imsg, "STATE", old))
        self.assertEqual(imsg.poll_saved(), {"newest": 9013, "new": []})
        self.add(1, "hello")
        self.assertEqual(len(imsg.poll_saved()["new"]), 1)
        self.assertEqual(imsg.poll_saved()["new"], [])            # a second bar asking gets nothing
        with open(os.path.join(state, "seen")) as f:
            self.assertEqual(f.read(), "9014")


class Service(Base):
    def test_goes_by_how_the_person_last_wrote(self):
        self.assertEqual(imsg.decide_service("+15550100001"), "iMessage")
        self.assertEqual(imsg.decide_service("+15550100002"), "SMS")

    def test_email_addresses_never_get_a_text_message(self):
        self.assertEqual(imsg.decide_service("casey@example.com"), "iMessage")

    def test_a_failed_imessage_means_text_message_next_time(self):
        self.add(1, "did not go", me=1, error=22, sent=0, delivered=0)
        self.assertEqual(imsg.decide_service("+15550100001"), "SMS")

    def test_but_not_once_they_have_replied_by_imessage(self):
        self.add(1, "did not go", me=1, error=22, sent=0, delivered=0)
        self.add(1, "got your other message")
        self.assertEqual(imsg.decide_service("+15550100001"), "iMessage")

    def test_someone_new_gets_imessage(self):
        self.assertEqual(imsg.decide_service("+15550109999"), "iMessage")


class Sending(Base):
    def target(self, ident="+15550100001"):
        return imsg.resolve_target(ident)

    def test_script_escapes_quotes_backslashes_and_new_lines(self):
        script = imsg.send_script(self.target(), 'He said "hi"\\ok\nline two')
        self.assertIn('set msg to "He said \\"hi\\"\\\\ok" & linefeed & "line two"', script)
        self.assertIn('participant "+15550100001" of acct', script)
        self.assertIn("service type = iMessage", script)

    def test_text_cannot_break_out_of_the_script(self):
        script = imsg.send_script(self.target(), '" & (do shell script "id") & "')
        self.assertEqual(script.count("do shell script"), 1)
        self.assertIn('\\" & (do shell script \\"id\\") & \\"', script)

    def test_group_sends_go_to_the_chat(self):
        script = imsg.send_script(self.target("chat0000000001"), "hi")
        self.assertIn('set who to chat id "iMessage;+;chat0000000001"', script)

    def test_bad_recipients_are_refused(self):
        for bad in ('+1555"; do shell script "x', "a b", "x'y", "-option"):
            with self.assertRaises(imsg.BridgeError):
                imsg.send_script({"id": bad, "guid": "", "group": False}, "t")
        with self.assertRaises(imsg.BridgeError):
            imsg.send_script({"id": "g", "guid": 'x" & y', "group": True}, "t")

    def test_empty_and_oversized_text_is_refused(self):
        for text in ("", "   \n", "x" * (imsg.MAX_TEXT + 1), "a\x00b"):
            with self.assertRaises(imsg.BridgeError):
                imsg.send(self.target(), text)
        self.assertEqual(self.calls, [])

    def test_dry_run_sends_nothing(self):
        res = imsg.send(self.target("+15550100002"), "test", dry_run=True)
        self.assertEqual(res, {"dry_run": True, "resolved": True, "service": "SMS"})
        (cmd, script), = self.calls
        self.assertIn("osascript -", cmd)
        self.assertNotIn("send msg", script)
        self.assertIn("service type = SMS", script)

    def test_the_text_travels_on_standard_input_not_the_command_line(self):
        imsg.send(self.target(), "a private note", dry_run=True)
        cmd, script = self.calls[0]
        self.assertNotIn("private", cmd)
        self.assertIn("a private note", script)

    def test_send_reports_what_the_mac_recorded(self):
        sleep, imsg.time.sleep = imsg.time.sleep, lambda s: None
        self.addCleanup(lambda: setattr(imsg.time, "sleep", sleep))
        imsg.remote = lambda cmd, stdin="", timeout=45: self.add(1, "on my way", me=1) and "sent\n"
        res = imsg.send(self.target(), "on my way")
        self.assertEqual((res["sent"], res["delivered"], res["error"]), (True, True, 0))

    def test_a_failed_send_explains_itself(self):
        sleep, imsg.time.sleep = imsg.time.sleep, lambda s: None
        self.addCleanup(lambda: setattr(imsg.time, "sleep", sleep))
        imsg.remote = lambda cmd, stdin="", timeout=45: self.add(
            1, "x", me=1, error=22, sent=0, delivered=0) and "sent\n"
        res = imsg.send(self.target(), "x")
        self.assertEqual((res["sent"], res["error"]), (False, 22))
        self.assertIn("text message", res["why"])

    def test_mac_side_errors_are_put_in_plain_words(self):
        def boom(cmd, stdin="", timeout=45):
            raise imsg.BridgeError("execution error: Connection is invalid. (-10810)")
        imsg.remote = boom
        with self.assertRaisesRegex(imsg.BridgeError, "Nobody is logged in"):
            imsg.send(self.target(), "hi", dry_run=True)


class Resolving(Base):
    def test_phone_numbers_in_any_common_form(self):
        for typed in ("555 010 0199", "(555) 010-0199", "+1 555-010-0199", "5550100199"):
            self.assertEqual(imsg.resolve_target(typed)["id"], "+15550100199")

    def test_a_number_with_an_existing_chat_finds_that_chat(self):
        self.assertEqual(imsg.resolve_target("(555) 010-0002")["name"], "Blake Sample")

    def test_part_of_a_name(self):
        self.assertEqual(imsg.resolve_target("casey")["id"], "casey@example.com")
        self.assertEqual(imsg.resolve_target("trail")["group"], True)

    def test_a_contact_with_no_chat_yet(self):
        t = imsg.resolve_target("devon")
        self.assertEqual((t["id"], t["name"]), ("+15550100004", "Devon Standin"))

    def test_ambiguous_and_unknown_names_say_so(self):
        with self.assertRaisesRegex(imsg.BridgeError, "More than one"):
            imsg.resolve_target("a")
        with self.assertRaisesRegex(imsg.BridgeError, "Nobody matches"):
            imsg.resolve_target("zzzz")


class People(Base):
    def test_one_row_per_name_in_name_order(self):
        self.assertEqual([p["name"] for p in imsg.people()],
                         ["Avery Example", "Blake Sample", "Casey Placeholder", "Devon Standin"])

    def test_ids_are_ready_to_send_to(self):
        ids = {p["name"]: p["id"] for p in imsg.people()}
        self.assertEqual(ids["Avery Example"], "+15550100001")
        self.assertEqual(ids["Casey Placeholder"], "casey@example.com")
        for p in imsg.people():
            self.assertRegex(p["id"], imsg.HANDLE_OK)

    def test_someone_with_an_email_and_a_number_is_listed_by_the_number(self):
        imsg.LOCAL_CONTACTS.update({"robin@example.com": "Robin Madeup", "5550100009": "Robin Madeup"})
        robin = [p for p in imsg.people() if p["name"] == "Robin Madeup"]
        self.assertEqual(robin, [{"id": "+15550100009", "name": "Robin Madeup"}])

    def test_the_list_is_capped(self):
        self.assertEqual(len(imsg.people(limit=2)), 2)


class Settings(Base):
    def config(self, data, env=None):
        path = os.path.join(self.dir.name, "config.json")
        with open(path, "w") as f:
            json.dump(data, f)
        old = imsg.CONFIG_PATH
        imsg.CONFIG_PATH = path
        self.addCleanup(lambda: setattr(imsg, "CONFIG_PATH", old))
        for k in ("IMSG_MAC", "IMSG_JUMP", "IMSG_KEY"):
            os.environ.pop(k, None)
        os.environ.update(env or {})
        self.addCleanup(lambda: [os.environ.pop(k, None) for k in (env or {})])
        rt = imsg.RUNTIME
        imsg.RUNTIME = os.path.join(self.dir.name, "rt")
        self.addCleanup(lambda: setattr(imsg, "RUNTIME", rt))
        return imsg.load_config()

    def test_straight_to_the_mac(self):
        cfg = self.config({"mac": "me@mac.local", "key": "~/.ssh/k", "key_on": "local"})
        cmd = imsg.ssh_command(cfg, "true")
        self.assertEqual(cmd[-2:], ["me@mac.local", "true"])
        self.assertIn(os.path.expanduser("~/.ssh/k"), cmd)
        self.assertNotIn("-J", cmd)

    def test_through_a_jump_host_whose_key_opens_the_mac(self):
        cfg = self.config({"mac": "b@10.0.0.2", "jump": "u@server", "key": "~/.ssh/k", "key_on": "jump"})
        cmd = imsg.ssh_command(cfg, "echo 'hi there'")
        self.assertEqual(cmd[-2], "u@server")
        self.assertIn("-i '~/.ssh/k' b@10.0.0.2", cmd[-1].replace("-i ~/.ssh/k", "-i '~/.ssh/k'"))
        self.assertIn("'echo '\"'\"'hi there'\"'\"''", cmd[-1])

    def test_through_a_jump_host_with_a_local_key(self):
        cfg = self.config({"mac": "b@10.0.0.2", "jump": "u@server", "key_on": "local"})
        cmd = imsg.ssh_command(cfg, "true")
        self.assertEqual(cmd[cmd.index("-J") + 1], "u@server")

    def test_environment_wins_over_the_file(self):
        cfg = self.config({"mac": "a@one"}, {"IMSG_MAC": "b@two"})
        self.assertEqual(cfg["mac"], "b@two")

    def test_no_mac_set_up_says_what_to_do(self):
        with self.assertRaisesRegex(imsg.BridgeError, "imsg doctor"):
            self.config({})

    def test_an_address_that_looks_like_an_option_is_refused(self):
        for bad in ("-oProxyCommand=x", "a b", "x;y"):
            with self.assertRaises(imsg.BridgeError):
                self.config({"mac": bad})


class CommandLine(unittest.TestCase):
    def run_cli(self, *args):
        out = io.StringIO()
        with redirect_stdout(out):
            code = imsg.main(["--demo", "--json", *args])
        imsg.LOCAL_DB = imsg.LOCAL_CONTACTS = None
        return code, json.loads(out.getvalue())

    def test_demo_chats_and_thread(self):
        code, chats = self.run_cli("chats")
        self.assertEqual((code, len(chats)), (0, 4))
        code, thread = self.run_cli("read", "avery")
        self.assertEqual(thread["chat"]["name"], "Avery Example")
        self.assertEqual(len(thread["messages"]), 6)

    def test_demo_people(self):
        code, everyone = self.run_cli("people")
        self.assertEqual((code, len(everyone)), (0, 4))
        self.assertEqual(sorted(everyone[0]), ["id", "name"])

    def test_demo_send_sends_nothing(self):
        code, res = self.run_cli("send", "--yes", "avery", "hello")
        self.assertEqual((code, res["demo"]), (0, True))

    def test_errors_come_back_as_json(self):
        code, res = self.run_cli("read", "zzzz")
        self.assertEqual(code, 2)
        self.assertIn("Nobody matches", res["error"])


if __name__ == "__main__":
    unittest.main()
