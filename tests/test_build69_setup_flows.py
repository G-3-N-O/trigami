"""Build 69 (package A8): setup flows. ntfy topic names and the app link, the link in the waiting-notice email, and the read-only
detection of "Launch when I sign in" (a script that keeps trigami.exe in a variable and starts it with cmd /c ... gui; `share` and
`worker` do not count; a localized Windows is read through the XML answer). Fakes and temp files only: nothing is launched, no
scheduled task, Run value or Startup item is created or changed, and no network is used."""

from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tests.test_build44_notify import NotifierCase
from tests.test_build67_autostart import FakeWinreg
from trigami import autostart
from trigami.autostart import WindowsRunKey
from trigami.notify import channels, notifier as nmod

ROOT = Path(__file__).resolve().parents[1]
NEEDS_LAB = unittest.skipUnless((ROOT / "packaging" / "lab" / "run-gui.ps1").exists(), "packaging/lab is not in the public export")
LOOKALIKES = set("0o1li")

HEADER = ('"HostName","TaskName","Next Run Time","Status","Logon Mode","Last Run Time","Last Result","Author","Task To Run",'
          '"Scheduled Task State","Schedule Type"\r\n')


def row(name: str, cmd: str, kind: str = "At logon time", state: str = "Enabled") -> str:
    return f'"QUANT","\\{name}","N/A","Ready","Interactive only","N/A","0","quant","{cmd}","{state}","{kind}"\r\n'


# ---- ntfy ------------------------------------------------------------------------------------------------
class NtfyTopic(NotifierCase):
    def test_new_topics_have_no_lookalike_characters_and_enough_strength(self):
        for _ in range(200):
            t = nmod.new_topic()
            self.assertTrue(t.startswith("trigami-"))
            self.assertTrue(channels.TOPIC_RE.fullmatch(t), t)
            rand = t[len("trigami-"):]
            self.assertEqual(len(rand), nmod.TOPIC_RANDOM_CHARS)
            self.assertFalse(LOOKALIKES & set(rand), t)
            self.assertEqual(rand, rand.lower())
        import math
        self.assertGreaterEqual(nmod.TOPIC_RANDOM_CHARS * math.log2(len(nmod.TOPIC_ALPHABET)), 128)
        self.assertEqual(len(set(nmod.new_topic() for _ in range(100))), 100)

    def test_turning_ntfy_on_makes_such_a_topic_and_regenerate_makes_another(self):
        v = self.n.update_settings({"ntfy": {"enabled": True}})["ntfy"]
        self.assertFalse(LOOKALIKES & set(v["topic"][len("trigami-"):]))
        v2 = self.n.update_settings({"ntfy": {"regenerate": True}})["ntfy"]
        self.assertNotEqual(v["topic"], v2["topic"])
        self.assertFalse(LOOKALIKES & set(v2["topic"][len("trigami-"):]))

    def test_an_existing_topic_is_left_unchanged(self):
        old = "trigami-Ab0O1lI_old-topic-kept-x9"
        self.app.config.update("notify", {"ntfy": {"enabled": True, "topic": old}})
        self.assertTrue(channels.TOPIC_RE.fullmatch(old))
        self.assertEqual(self.n.update_settings({"ntfy": {}})["ntfy"]["topic"], old)
        self.assertEqual(self.n.view()["ntfy"]["topic"], old)

    def test_the_code_carries_the_app_link_and_the_web_address_stays(self):
        seen = []
        with mock.patch("trigami.ui.console_link.qr_data_uri", side_effect=lambda text: seen.append(text) or "data:image/svg+xml;base64,AAAA"):
            v = self.n.update_settings({"ntfy": {"enabled": True}})["ntfy"]
        topic = v["topic"]
        self.assertEqual(v["app_link"], "ntfy://ntfy.sh/" + topic)
        self.assertEqual(seen, ["ntfy://ntfy.sh/" + topic])
        self.assertEqual(v["url"], "https://ntfy.sh/" + topic)
        self.assertTrue(v["qr"].startswith("data:image"))

    def test_off_gives_no_link(self):
        v = self.n.view()["ntfy"]
        self.assertEqual((v["topic"], v["app_link"], v["qr"]), ("", "", ""))

    def test_the_panel_has_the_five_steps_and_the_copy_buttons(self):
        js = (ROOT / "trigami" / "ui" / "static" / "notifyui.js").read_text(encoding="utf-8")
        for words in ("Install the ntfy app", "tap the + button", "Paste the topic name", "Use another server", "Press Test here",
                      "Copy topic name", "Copy address", "Topic name:", "Web address, if the code does not work"):
            self.assertIn(words, js)
        self.assertLess(js.index("Install the ntfy app"), js.index("tap the + button"))
        self.assertLess(js.index("tap the + button"), js.index("Paste the topic name"))
        self.assertLess(js.index("Paste the topic name"), js.index("Use another server"))
        self.assertLess(js.index("Use another server"), js.index("Press Test here"))
        self.assertNotIn("then scan this code or subscribe", js)


# ---- the email link (item 50) --------------------------------------------------------------------------------
class EmailLink(NotifierCase):
    def setUp(self):
        super().setUp()
        self.n.update_settings({"email": {"enabled": True, "host": "smtp.example.com", "port": 587, "starttls": True,
                                          "from": "a@example.com", "to": "b@example.com"}})

    def body(self):
        return self.smtp.sent[-1].get_content()

    def test_waiting_notice_has_a_link_when_the_address_is_known(self):
        with mock.patch.object(nmod, "known_address", return_value="https://pc.example.ts.net"):
            self.n._deliver(nmod.WAITING, "1 lesson waits for your OK", nmod.WAITING_LINK)
        self.assertIn("Open Trigami: https://pc.example.ts.net/#wisdom", self.body())
        self.assertEqual(self.smtp.sent[-1]["Subject"], "1 lesson waits for your OK")

    def test_without_an_address_it_says_where_to_look(self):
        with mock.patch.object(nmod, "known_address", return_value=""):
            self.n._deliver(nmod.WAITING, "1 lesson waits for your OK", nmod.WAITING_LINK)
        b = self.body()
        self.assertIn("choose Wisdom", b)
        self.assertNotIn("http", b)

    def test_other_notices_keep_their_words_and_link_to_the_chat(self):
        with mock.patch.object(nmod, "known_address", return_value=""):
            self.n._deliver("run_finished", "Proj: Finished", "/#chat=abc")
        self.assertIn("Open Trigami to see it.", self.body())
        with mock.patch.object(nmod, "known_address", return_value="http://10.0.0.5:8780"):
            self.n._deliver("run_finished", "Proj: Finished", "/#chat=abc")
        self.assertIn("http://10.0.0.5:8780/#chat=abc", self.body())

    def test_the_test_mail_works_and_a_bad_link_is_ignored(self):
        self.assertEqual(self.n.test("email")["message"], "Test email sent.")
        self.assertEqual(nmod.email_body("T", "x", "javascript:alert(1)", "https://h"), "T\n\nOpen Trigami: https://h/\n")

    def test_known_address_reads_without_side_effects(self):
        app = mock.Mock()
        app.config.load.return_value = {"phone_url": "https://my-pc.tail1234.ts.net/some/path?x=1"}
        self.assertEqual(nmod.known_address(app), "https://my-pc.tail1234.ts.net")
        app = mock.Mock(spec=["config", "bind_host", "port", "tls_info"])
        app.config.load.return_value = {}
        app.bind_host, app.port, app.tls_info = "127.0.0.1", 8780, None
        self.assertEqual(nmod.known_address(app), "")
        app.bind_host = "192.0.2.30"
        self.assertEqual(nmod.known_address(app), "http://192.0.2.30:8780")
        app.bind_host, app.tls_info = "0.0.0.0", object()
        self.assertEqual(nmod.known_address(app), "")


# ---- "Launch when I sign in" detection (items 64, 65) ---------------------------------------------------------
class Detection(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)

    def script(self, name: str, text: str) -> str:
        p = self.dir / name
        p.write_bytes(text.encode("utf-8"))
        return str(p)

    def task(self, path: str, name: str = "Trigami web UI") -> str:
        cmd = f"powershell.exe -NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File {path} -BindHost 192.0.2.30 -Port 8780"
        return HEADER + row(name, cmd)

    @NEEDS_LAB
    def test_the_repo_run_gui_script_is_detected_and_the_share_script_is_not(self):
        self.assertEqual(autostart.parse_schtasks_csv(self.task(str(ROOT / "packaging" / "lab" / "run-gui.ps1"))), ["Trigami web UI"])
        self.assertEqual(autostart.parse_schtasks_csv(self.task(str(ROOT / "packaging" / "lab" / "run-share.ps1"), "Trigami share")), [])

    def test_variant_with_the_path_in_a_variable_and_cmd_c(self):
        s = self.script("a.ps1", '$exe = Join-Path $env:LOCALAPPDATA "Programs\\Trigami\\trigami.exe"\r\n'
                                 '& cmd.exe /c "`"$exe`" gui --host $BindHost --port $Port --no-window >> `"$log`" 2>&1"\r\n')
        self.assertEqual(autostart.parse_schtasks_csv(self.task(s)), ["Trigami web UI"])

    def test_variant_on_separate_lines_and_utf16(self):
        s = self.dir / "b.ps1"
        s.write_bytes('$p = "C:\\Tools\\Trigami\\trigami.exe"\r\n$a = @("gui","--port","1")\r\nStart-Process $p -ArgumentList $a\r\n'.encode("utf-16"))
        self.assertEqual(autostart.parse_schtasks_csv(self.task(str(s))), ["Trigami web UI"])

    def test_share_and_worker_do_not_count_even_with_the_word_gui_elsewhere(self):
        for text in ('$exe = "C:\\x\\trigami.exe"\r\n& $exe share --bind 10.0.0.1 >> "$dir\\gui.log"\r\n',
                     '& "C:\\x\\trigami.exe" worker --run-gui-tests\r\n',
                     '$exe = "C:\\x\\trigami.exe"; Start-Process $exe -ArgumentList "worker" -RedirectStandardOutput C:\\logs\\gui.log\r\n'):
            self.assertEqual(autostart.parse_schtasks_csv(self.task(self.script("c.ps1", text))), [], text)

    def test_gui_must_stand_alone(self):
        for text in ('trigami.exe # see run-gui.ps1 and gui.log', 'trigami.exe C:\\logs\\gui\\out.txt', 'trigami.exe $gui'):
            self.assertEqual(autostart.parse_schtasks_csv(self.task(self.script("d.ps1", text))), [], text)

    def test_direct_commands(self):
        for cmd, want in ((r"C:\Program Files\Trigami\trigami.exe gui --port 8780", True), (r"conhost.exe --headless C:\x\trigami.exe", True),
                          (r"C:\x\trigami.exe share --bind 1.2.3.4", False), (r"C:\py\python.exe -m trigami worker", False),
                          (r"C:\py\python.exe -m trigami gui", True), (r"C:\other\app.exe gui", False)):
            self.assertEqual(autostart.runs_trigami(cmd), want, cmd)

    def test_quants_task_not_at_logon_is_not_matched_through_its_script(self):
        s = self.script("e.ps1", 'trigami.exe gui')
        text = HEADER + row("Web UI", f"powershell.exe -File {s}", kind="Daily")
        self.assertEqual(autostart.parse_schtasks_csv(text), [])

    def test_disabled_task_is_not_counted(self):
        s = self.script("f.ps1", 'trigami.exe gui')
        self.assertEqual(autostart.parse_schtasks_csv(HEADER + row("X", f"powershell.exe -File {s}", state="Disabled")), [])


XML_HEAD = '\r\n<Tasks>\r\n\r\n'
NS = 'xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task"'


def xml_task(name: str, command: str, arguments: str = "", logon: bool = True, enabled: bool = True) -> str:
    trig = "<LogonTrigger><Enabled>true</Enabled></LogonTrigger>" if logon else "<CalendarTrigger><ScheduleByDay/></CalendarTrigger>"
    args = f"<Arguments>{arguments}</Arguments>" if arguments else ""
    return (f'<!-- \\{name} -->\r\n\r\n<Task version="1.2" {NS}><Triggers>{trig}</Triggers>'
            f'<Settings><Enabled>{"true" if enabled else "false"}</Enabled></Settings>'
            f'<Actions Context="Author"><Exec><Command>{command}</Command>{args}</Exec></Actions></Task>\r\n\r\n')


class XmlFallback(unittest.TestCase):
    setUp, script, task = Detection.setUp, Detection.script, Detection.task

    def ps(self, path: str) -> tuple[str, str]:
        return "powershell.exe", f"-NoProfile -ExecutionPolicy Bypass -File {path} -Port 8780"

    @NEEDS_LAB
    def test_xml_finds_the_logon_task_by_its_script(self):
        s = str(ROOT / "packaging" / "lab" / "run-gui.ps1")
        text = XML_HEAD + xml_task("Trigami web UI", *self.ps(s)) + xml_task("Other", "C:\\Windows\\notepad.exe") + "</Tasks>"
        self.assertEqual(autostart.parse_schtasks_xml(text), ["Trigami web UI"])

    def test_xml_ignores_share_disabled_and_not_logon(self):
        share = str(ROOT / "packaging" / "lab" / "run-share.ps1")
        gui = str(ROOT / "packaging" / "lab" / "run-gui.ps1")
        text = (XML_HEAD + xml_task("Share", *self.ps(share)) + xml_task("Off", *self.ps(gui), enabled=False)
                + xml_task("Daily", *self.ps(gui), logon=False) + xml_task("Direct", "C:\\Trigami\\trigami.exe", "gui") + "</Tasks>")
        self.assertEqual(autostart.parse_schtasks_xml(text), ["Direct"])

    @NEEDS_LAB
    def test_xml_with_a_declaration_and_garbage(self):
        gui = str(ROOT / "packaging" / "lab" / "run-gui.ps1")
        text = '<?xml version="1.0" encoding="UTF-16"?>' + XML_HEAD + xml_task("T", *self.ps(gui)) + "</Tasks>"
        self.assertEqual(autostart.parse_schtasks_xml(text), ["T"])
        self.assertEqual(autostart.parse_schtasks_xml("<Tasks><Task"), [])
        self.assertEqual(autostart.parse_schtasks_xml(""), [])

    def backend(self, csv_text: str, xml_text: str | None):
        return WindowsRunKey(winreg_module=FakeWinreg(hkcu={}, hklm={}), schtasks=lambda: csv_text, startup_dirs=[],
                             schtasks_xml=(lambda: xml_text) if xml_text is not None else None)

    @NEEDS_LAB
    def test_a_localized_csv_falls_back_to_the_xml(self):
        gui = str(ROOT / "packaging" / "lab" / "run-gui.ps1")
        french = ('"NomHote","NomTache","Prochaine execution","Statut","Mode d ouverture"\r\n"PC","\\Trigami web UI","N/A","Pret","x"\r\n')
        xml = XML_HEAD + xml_task("Trigami web UI", *self.ps(gui)) + "</Tasks>"
        self.assertEqual(self.backend(french, xml).others(), ['the scheduled task "Trigami web UI"'])
        self.assertEqual(self.backend(french, None).others(), [])  # no XML source set with a csv fake: nothing real is run

    def test_an_english_csv_does_not_read_the_xml(self):
        called = []
        be = WindowsRunKey(winreg_module=FakeWinreg(hkcu={}, hklm={}), schtasks=lambda: HEADER, startup_dirs=[],
                           schtasks_xml=lambda: called.append(1) or "")
        self.assertEqual(be.others(), [])
        self.assertEqual(called, [])

    def test_a_nonzero_exit_still_uses_the_output(self):
        csv_out = (HEADER + row("Trigami web UI", r"C:\Trigami\trigami.exe gui")).encode("utf-8")
        done = subprocess.CompletedProcess(args=[], returncode=1, stdout=csv_out, stderr=b"ERROR: Access is denied.")
        with mock.patch("subprocess.run", return_value=done) as run:
            be = WindowsRunKey(winreg_module=FakeWinreg(hkcu={}, hklm={}), startup_dirs=[])
            self.assertEqual(be._tasks(), ["Trigami web UI"])
        # read-only: only a query, never a create, change, run or delete
        for call in run.call_args_list:
            args = call.args[0]
            self.assertEqual(args[1], "/query")
            self.assertFalse({"/create", "/change", "/run", "/delete", "/end"} & set(args))

    def test_schtasks_failing_to_start_gives_nothing(self):
        with mock.patch("subprocess.run", side_effect=OSError("nope")):
            be = WindowsRunKey(winreg_module=FakeWinreg(hkcu={}, hklm={}), startup_dirs=[])
            self.assertEqual(be._tasks(), [])


if __name__ == "__main__":
    unittest.main()
