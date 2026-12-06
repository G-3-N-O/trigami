import unittest

from trigami import nextstep

EDIT_MISMATCH = ("error: old_text was not found in a.py; nothing was changed.\nNearest: line 3 timed out\n"
                 "Read the lines around the nearest match with read_file (start_line and end_line) and copy old_text exactly.")


class EditMismatch(unittest.TestCase):
    def test_edit_mismatch_gets_no_folder_line(self):
        self.assertEqual(nextstep.next_line("ok", "edit_file", EDIT_MISMATCH), "")
        self.assertEqual(nextstep.add_next("ok", "edit_file", EDIT_MISMATCH), EDIT_MISMATCH)

    def test_real_missing_files_still_get_the_folder_line(self):
        for text in ("error: a.py does not exist. edit_file changes an existing file; use write_file to create a new one.",
                     "exit code 1\nNo such file or directory"[:0] + "error: cannot open: No such file or directory"):
            self.assertIn("list the folder", nextstep.next_line("ok", "x", text))


if __name__ == "__main__":
    unittest.main()
