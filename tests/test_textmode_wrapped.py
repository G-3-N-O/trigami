import unittest


class WrappedToolCallTests(unittest.TestCase):
    """Small models wrap or half-fence their tool calls; those must run, or at least be retried, never taken as
    the final answer (Basalt ended a 23-step run with "<tool_call>{plan done}```" as its last word)."""

    def setUp(self):
        import tempfile
        from trigami.tools import Toolbox
        self._tmp = tempfile.TemporaryDirectory()
        self.tb = Toolbox(self._tmp.name, trust_env=False)

    def tearDown(self):
        self._tmp.cleanup()

    def test_tag_wrapped_call_with_a_stray_fence_runs(self):
        from trigami.textmode import parse
        p = parse(chr(60) + "tool_call" + chr(62) + chr(10) + "{\"tool\": \"read_file\", \"args\": {\"path\": \"a.txt\"}}" + chr(10) + "```" + chr(10), self.tb)
        self.assertEqual((p.tool, p.args), ("read_file", {"path": "a.txt"}))

    def test_tag_wrapped_call_without_closing_tag_runs(self):
        from trigami.textmode import parse
        p = parse('<tool_call>{"tool": "read_file", "args": {"path": "a.txt"}}', self.tb)
        self.assertEqual(p.tool, "read_file")

    def test_fence_missing_its_opening_line_runs(self):
        from trigami.textmode import parse
        p = parse('{"tool": "read_file", "args": {"path": "a.txt"}}\n```', self.tb)
        self.assertEqual(p.tool, "read_file")

    def test_a_broken_attempt_is_an_error_not_a_final_answer(self):
        from trigami.textmode import parse
        p = parse('<tool_call>\n{"tool": "shell", "args": {"command": "dir"', self.tb)
        self.assertTrue(p.error)  # any error means the agent asks for the call again instead of ending the run
        self.assertFalse(p.tool)

    def test_prose_that_mentions_a_tool_is_still_a_final_answer(self):
        from trigami.textmode import parse
        p = parse('Done. I used the "tool" called read_file with "args" path a.txt and it worked.', self.tb)
        self.assertFalse(p.error)
        self.assertFalse(p.tool)


if __name__ == "__main__":
    unittest.main()
