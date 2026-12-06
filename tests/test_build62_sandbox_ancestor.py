"""Build 62: the list-only entry on a project's ancestor folders is written without Windows walking every file below."""
import os
import sys
import unittest
from pathlib import Path

from trigami import sandbox

SID = "S-1-5-5-111111-222222"
BASE = "D:PAI(A;;FA;;;SY)(A;;FA;;;BA)(A;OICIID;FA;;;S-1-5-21-1-2-3-1001)(A;OICIID;FRFX;;;AU)"


class EditTests(unittest.TestCase):
    def test_add_goes_before_the_inherited_entries(self):
        out = sandbox.edit_list_ace(BASE, SID, True)
        self.assertEqual(out, "D:PAI(A;;FA;;;SY)(A;;FA;;;BA)(A;;0x1200a9;;;" + SID + ")(A;OICIID;FA;;;S-1-5-21-1-2-3-1001)(A;OICIID;FRFX;;;AU)")
        self.assertEqual(sandbox.edit_list_ace(out, SID, True), out)  # twice is once

    def test_remove_takes_only_the_explicit_entry_of_that_sid(self):
        added = sandbox.edit_list_ace(BASE, SID, True)
        self.assertEqual(sandbox.edit_list_ace(added, SID, False), BASE)
        inherited = BASE + f"(A;OICIID;FRFX;;;{SID})"
        self.assertEqual(sandbox.edit_list_ace(inherited, SID, False), inherited)

    def test_a_list_it_does_not_understand_is_refused(self):
        for bad in ("", "S:(AU;;;;;WD)", "D:(XA;;FX;;;S-1-1-0;(@User.x==1))", "D:(A;;FA;;;SY)S:(AU;SA;FA;;;WD)"):
            with self.assertRaises(ValueError):
                sandbox.edit_list_ace(bad, SID, True)


@unittest.skipUnless(sys.platform == "win32", "Windows ACLs")
class RealFolderTests(unittest.TestCase):
    def test_grant_and_removal_on_a_real_folder_without_touching_its_children(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            top = Path(d) / "anc"
            (top / "sub").mkdir(parents=True)
            (top / "sub" / "f.txt").write_text("x")
            self.assertTrue(sandbox._list_ace(top, SID, True))
            rc, out = sandbox._icacls(str(top))
            self.assertTrue(sandbox._names_sid(out, SID), out)
            rc, out = sandbox._icacls(str(top / "sub" / "f.txt"))
            self.assertFalse(sandbox._names_sid(out, SID), out)  # not inherited by anything below
            self.assertTrue(sandbox._list_ace(top, SID, False))
            rc, out = sandbox._icacls(str(top))
            self.assertFalse(sandbox._names_sid(out, SID), out)
            # the folder is still fully usable by its owner
            (top / "new.txt").write_text("y")


if __name__ == "__main__":
    unittest.main()


class ReviewL3Tests(unittest.TestCase):
    def test_null_dacl_is_left_to_icacls(self):
        from trigami.sandbox import edit_list_ace
        with self.assertRaises(ValueError):
            edit_list_ace("D:NO_ACCESS_CONTROL", "S-1-15-2-1", True)

    def test_remove_keeps_deny_entries(self):
        from trigami.sandbox import edit_list_ace
        sid = "S-1-15-2-1"
        sddl = f"D:(D;;FA;;;{sid})(A;;0x1200a9;;;{sid})(A;OICIID;FA;;;SY)"
        self.assertEqual(edit_list_ace(sddl, sid, False), f"D:(D;;FA;;;{sid})(A;OICIID;FA;;;SY)")
