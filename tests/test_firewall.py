"""Build 60, item 7: the firewall rule for the installed trigami.exe. Rule data is untrusted (a Query User rule is named after an
exe's file description), so it is never put into code; the elevated script holds only our own checked exe path and port."""

import base64
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from trigami import firewall

EXE = r"C:\Users\alex\AppData\Local\Programs\Trigami\trigami.exe"
OLD = r"C:\Users\alex\AppData\Local\Trigami\old\trigami.exe"
EVIL_NAME = "x'; Remove-Item C:\\ -Recurse; '\u2019\u201b\""


def rule(name, program, action="Block", enabled="True", profile="Private"):
    return {"Name": name, "Direction": "Inbound", "Action": action, "Enabled": enabled, "Profile": profile, "Program": program}


RULES = [
    rule("{guid-1}", EXE, profile="Public"),
    rule("{guid-2}", EXE),
    rule(EVIL_NAME, OLD, profile="Domain, Private, Public"),
    rule("{guid-4}", "D:/Other/other.exe"),
    rule("{guid-5}", "C:/Tools/trigami.exe"),
]


class PlanTests(unittest.TestCase):
    def test_stale_blocks_for_trigami_paths_only(self):
        p = firewall.plan(RULES, EXE)
        self.assertEqual(sorted(p["delete"]), sorted(["{guid-1}", "{guid-2}", EVIL_NAME]))  # the other program and a loose trigami.exe stay
        self.assertTrue(p["add"])

    def test_nothing_to_do_when_allowed_and_clean(self):
        ok = [rule("{a}", EXE, action="Allow", profile="Private, Public")]
        self.assertEqual(firewall.plan(ok, EXE), {"delete": [], "add": False})

    def test_a_disabled_or_public_only_allow_does_not_count(self):
        self.assertTrue(firewall.plan([rule("{a}", EXE, action="Allow", enabled="False")], EXE)["add"])
        self.assertTrue(firewall.plan([rule("{a}", EXE, action="Allow", profile="Public")], EXE)["add"])


class ScriptTests(unittest.TestCase):
    def test_no_parsed_string_reaches_the_script(self):
        s = firewall.script_for(EXE, 8080)
        self.assertNotIn("Remove-Item", s)
        self.assertNotIn("guid", s)
        self.assertIn(f"$exe = '{EXE}'", s)
        self.assertIn("-Protocol TCP -LocalPort 8080", s)
        self.assertIn("-Profile Private", s)
        self.assertIn("Remove-NetFirewallRule -Name $r.Name", s)  # removal by the unique rule name, found inside the elevated code

    def test_the_path_is_checked(self):
        for bad in (EXE.replace("trigami", 'tri"gami'), EXE.replace("trigami", "tri\u2018gami"), EXE.replace("trigami", "tri\u201bgami"),
                    EXE.replace("trigami", "tri\ngami"), "relative/trigami.exe", EXE[:-4], EXE.replace("trigami", "tri\x00gami")):
            with self.assertRaises(firewall.FirewallError, msg=repr(bad)):
                firewall.script_for(bad)
        self.assertIn("it''s", firewall.script_for(EXE.replace("trigami.exe", "it's trigami.exe")))  # an apostrophe is doubled
        for port in (0, 70000, True, "80"):
            with self.assertRaises(firewall.FirewallError):
                firewall.script_for(EXE, port)

    def test_encoded_command_round_trips_and_is_short(self):
        s = firewall.script_for(EXE, 8080)
        enc = firewall.encoded_command(s)
        self.assertEqual(base64.b64decode(enc).decode("utf-16-le"), s)
        self.assertLess(len(enc), firewall.MAX_ENCODED_CHARS)


class EnsureTests(unittest.TestCase):
    def run_ensure(self, home, read, elevate=None, port=8080):
        with mock.patch.object(firewall.sys, "platform", "win32"):
            return firewall.ensure(Path(home), EXE, "1.9.9", port=port, read=read, elevate=elevate)

    def test_fixed_only_when_the_second_read_is_clean(self):
        clean = [rule("{a}", EXE, action="Allow")]
        reads = [RULES, clean]
        calls = []

        def elevate(exe, args):
            calls.append(args)
            return True, 0, ""

        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(self.run_ensure(d, lambda: reads.pop(0), elevate), "fixed")
            self.assertEqual(len(calls), 1)
            self.assertEqual(calls[0][-2], "-EncodedCommand")
            self.assertEqual(self.run_ensure(d, lambda: RULES, elevate), "skipped")  # remembered
            self.assertFalse(list(Path(d).glob("*.ps1")))  # no script file exists

    def test_a_run_that_changed_nothing_is_failed_not_fixed(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(self.run_ensure(d, lambda: RULES, lambda e, a: (True, 0, "")), "failed")
            self.assertEqual(self.run_ensure(d, lambda: RULES, lambda e, a: (True, 3, "")), "failed")  # second and last try
            self.assertEqual(self.run_ensure(d, lambda: RULES, lambda e, a: (True, 0, "")), "skipped")  # capped

    def test_declined_versus_timeout(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(self.run_ensure(d, lambda: RULES, lambda e, a: (False, -1, "You declined the Windows prompt.")), "declined")
            self.assertEqual(self.run_ensure(d, lambda: RULES, lambda e, a: (True, 0, "")), "skipped")  # not asked again
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(self.run_ensure(d, lambda: RULES, lambda e, a: (False, -1, "The administrator step did not finish in time.")), "failed")

    def test_a_clean_machine_needs_no_prompt_and_a_new_port_asks_again(self):
        clean = [rule("{a}", EXE, action="Allow")]
        boom = mock.Mock()
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(self.run_ensure(d, lambda: clean, boom), "ok")
            boom.assert_not_called()
            self.assertEqual(self.run_ensure(d, lambda: clean, boom, port=9090), "ok")  # a different port is a different key


if __name__ == "__main__":
    unittest.main()
