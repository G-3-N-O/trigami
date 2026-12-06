"""Build 68: the read-only detection of an existing sign-in start entry also counts a logon task, Run value or Startup item
that runs a script mentioning Trigami (the test agent's hand-made "Trigami web UI" task). Fakes and temp files only: no registry
write, no real scheduled task, nothing is launched."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from tests.test_build67_autostart import FakeWinreg
from trigami import autostart
from trigami.autostart import WindowsRunKey

ROOT = Path(__file__).resolve().parents[1]

HEADER = ('"HostName","TaskName","Next Run Time","Status","Logon Mode","Last Run Time","Last Result","Author","Task To Run",'
          '"Scheduled Task State","Schedule Type"\r\n')


def row(name: str, cmd: str, kind: str = "At logon time", state: str = "Enabled") -> str:
    # schtasks does not escape quotes inside the command; it leaves them in (and sometimes doubles the last one)
    return f'"QUANT","\\{name}","N/A","Ready","Interactive only","N/A","0","quant","{cmd}","{state}","{kind}"\r\n'


class ScriptCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)

    def script(self, name: str, text: str, encoding: str = "utf-8") -> str:
        p = self.dir / name
        p.write_bytes(text.encode(encoding))
        return str(p)

    def ps_cmd(self, path: str) -> str:
        return f'powershell.exe -NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File {path} -BindHost 192.0.2.30 -Port 8780'


class ParseTasks(ScriptCase):
    def test_quants_task_shape_is_detected(self) -> None:
        s = self.script("run-gui.ps1", r"& $env:LOCALAPPDATA\Programs\Trigami\trigami.exe gui --host $BindHost")
        text = HEADER + row("Trigami web UI", self.ps_cmd(s))
        self.assertEqual(autostart.parse_schtasks_csv(text), ["Trigami web UI"])

    def test_stray_quotes_and_spaces_in_the_path(self) -> None:
        d = self.dir / "my lab"
        d.mkdir()
        s = d / "start gui.ps1"
        s.write_text("trigami.exe gui", encoding="utf-8")
        cmd = f'powershell.exe -NoProfile -File {s}"" -Port 1'
        text = HEADER + row("Hand made", cmd)
        self.assertEqual(autostart.parse_schtasks_csv(text), ["Hand made"])

    def test_script_via_cmd_c_and_utf16_script(self) -> None:
        s = self.script("go.cmd", "start Trigami.exe gui\r\n", "utf-16-le")
        text = HEADER + row("Boot", f"cmd.exe /c {s}")
        self.assertEqual(autostart.parse_schtasks_csv(text), ["Boot"])

    def test_non_logon_trigger_and_neutral_name_is_not_detected(self) -> None:
        s = self.script("run-gui.ps1", "trigami.exe gui")
        text = HEADER + row("Nightly job", self.ps_cmd(s), kind="Daily")
        self.assertEqual(autostart.parse_schtasks_csv(text), [])

    def test_logon_task_with_unrelated_script_is_not_detected(self) -> None:
        s = self.script("other.ps1", "Write-Host hello")
        text = HEADER + row("Backup", self.ps_cmd(s))
        self.assertEqual(autostart.parse_schtasks_csv(text), [])

    def test_missing_script_is_not_detected_and_does_not_crash(self) -> None:
        text = HEADER + row("Backup", self.ps_cmd(str(self.dir / "gone.ps1")))
        self.assertEqual(autostart.parse_schtasks_csv(text), [])

    def test_unreadable_script_is_not_detected(self) -> None:
        d = self.dir / "folder.ps1"  # a directory where a file is expected: opening it fails
        d.mkdir()
        text = HEADER + row("Backup", self.ps_cmd(str(d)))
        self.assertEqual(autostart.parse_schtasks_csv(text), [])

    def test_only_the_first_64_kb_are_read(self) -> None:
        s = self.script("big.ps1", "x" * (70 * 1024) + "trigami.exe")
        self.assertFalse(autostart.script_mentions_trigami(s))

    def test_non_script_file_is_not_read(self) -> None:
        s = self.script("notes.txt", "trigami.exe")
        self.assertFalse(autostart.script_mentions_trigami(s))

    def test_task_name_alone_never_counts(self) -> None:
        text = HEADER + row("Trigami helper", r"C:\Tools\thing.exe")
        self.assertEqual(autostart.parse_schtasks_csv(text), [])

    def test_devbox_trigami_share_task_is_not_detected(self) -> None:
        s = self.script("run-share.ps1", "Start-Process python -ArgumentList '-m','trigami','share','--bind','192.0.2.20'\r\n"
                        "$dir = \"$env:USERPROFILE\\.trigami\\share\"")
        self.assertEqual(autostart.parse_schtasks_csv(HEADER + row("Trigami share", self.ps_cmd(s))), [])
        real = ROOT / "packaging" / "lab" / "run-share.ps1"
        if real.exists():
            self.assertEqual(autostart.parse_schtasks_csv(HEADER + row("Trigami share", self.ps_cmd(str(real)))), [])

    def test_devbox_trigami_gemma_task_is_not_detected(self) -> None:
        s = self.script("start-gemma.ps1", "# Starts the Gemma proxy and the tunnel\r\n& python proxy.py\r\n")
        self.assertEqual(autostart.parse_schtasks_csv(HEADER + row("Trigami Gemma", self.ps_cmd(s))), [])

    def test_worker_form_is_not_detected(self) -> None:
        s = self.script("w.ps1", "python -m trigami worker")
        self.assertEqual(autostart.parse_schtasks_csv(HEADER + row("Job", self.ps_cmd(s))), [])

    def test_real_run_gui_script_is_detected(self) -> None:
        real = ROOT / "packaging" / "lab" / "run-gui.ps1"
        if not real.exists():
            self.skipTest("packaging/lab is not in the public export")
        text = HEADER + row("Trigami web UI", self.ps_cmd(str(real)))
        self.assertEqual(autostart.parse_schtasks_csv(text), ["Trigami web UI"])

    def test_argument_list_gui_form_is_detected(self) -> None:
        s = self.script("g.ps1", "Start-Process python -ArgumentList '-m','trigami','gui','--no-window'")
        self.assertEqual(autostart.parse_schtasks_csv(HEADER + row("Job", self.ps_cmd(s))), ["Job"])
        self.assertTrue(autostart.script_mentions_trigami(self.script("h.cmd", "python -m trigami gui")))

    def test_one_row_per_trigger_is_merged(self) -> None:
        s = self.script("run-gui.ps1", "trigami.exe gui")
        text = HEADER + row("Trigami web UI", self.ps_cmd(s), kind="One Time Only, Minute ") + row("Trigami web UI", self.ps_cmd(s))
        self.assertEqual(autostart.parse_schtasks_csv(text), ["Trigami web UI"])

    def test_disabled_task_is_not_detected(self) -> None:
        s = self.script("run-gui.ps1", "trigami.exe gui")
        text = HEADER + row("Trigami web UI", self.ps_cmd(s), state="Disabled")
        self.assertEqual(autostart.parse_schtasks_csv(text), [])

    def test_exe_task_still_detected_without_a_logon_trigger(self) -> None:
        text = HEADER + row("Run it", r"C:\x\trigami.exe gui", kind="Daily")
        self.assertEqual(autostart.parse_schtasks_csv(text), ["Run it"])


class OtherEntries(ScriptCase):
    def backend(self, hkcu=None, hklm=None, tasks="", startup=()) -> WindowsRunKey:
        return WindowsRunKey(winreg_module=FakeWinreg(hkcu=hkcu, hklm=hklm), schtasks=lambda: tasks, startup_dirs=list(startup))

    def test_run_value_running_a_cmd_that_starts_trigami(self) -> None:
        s = self.script("start.cmd", 'start "" "%LOCALAPPDATA%\\Programs\\Trigami\\trigami.exe" gui')
        found = self.backend(hkcu={"Lab": f'"{s}"'}).others()
        self.assertEqual(found, ['a start entry "Lab"'])

    def test_run_value_running_an_unrelated_script_is_ignored(self) -> None:
        s = self.script("other.cmd", "echo hi")
        self.assertEqual(self.backend(hkcu={"Lab": f'cmd /c {s}'}).others(), [])

    def test_computer_wide_run_value(self) -> None:
        s = self.script("start.bat", "trigami.exe gui")
        self.assertEqual(self.backend(hklm={"Lab": s}).others(), ['a computer-wide start entry "Lab"'])

    def test_startup_folder_script_mentioning_trigami(self) -> None:
        d = self.dir / "Startup"
        d.mkdir()
        (d / "lab.cmd").write_text("start trigami.exe gui", encoding="utf-8")
        (d / "share.cmd").write_text("python -m trigami share", encoding="utf-8")
        (d / "other.cmd").write_text("echo hi", encoding="utf-8")
        self.assertEqual(self.backend(startup=[d]).others(), ['a Startup folder item "lab"'])

    def test_startup_folder_shortcut_to_such_a_script(self) -> None:
        s = self.script("run.ps1", "trigami.exe gui")
        d = self.dir / "Startup"
        d.mkdir()
        (d / "link.lnk").write_bytes(b"\x4c\x00\x00\x00" + s.encode("utf-16-le") + b"\x00\x00")
        self.assertEqual(self.backend(startup=[d]).others(), ['a Startup folder item "link"'])

    def test_task_is_reported_through_others_and_status(self) -> None:
        s = self.script("run-gui.ps1", "trigami.exe gui")
        be = self.backend(tasks=HEADER + row("Trigami web UI", self.ps_cmd(s)))
        self.assertEqual(be.others(), ['the scheduled task "Trigami web UI"'])
        st = autostart.status(self.dir, be)
        self.assertTrue(st["enabled"])
        self.assertFalse(st["ours"])
        self.assertIn("Trigami web UI", st["existing"])
        with self.assertRaises(autostart.AutostartError):
            autostart.set(self.dir, True, be)

    def test_nothing_found_means_off(self) -> None:
        st = autostart.status(self.dir, self.backend())
        self.assertFalse(st["enabled"])
        self.assertEqual(st["existing"], "")


if __name__ == "__main__":
    unittest.main()
