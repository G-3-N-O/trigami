"""Build 67, review pass 4 (Low): the approval card also flags Unicode tag characters, U+034F, Hangul fillers and U+FFF9 to FFFB."""

import re
import shutil
import subprocess
import unittest
from pathlib import Path

JS = Path(__file__).resolve().parents[1] / "trigami" / "ui" / "static" / "activity.js"


class HiddenChars(unittest.TestCase):
    def test_the_class_lists_them(self):
        src = JS.read_text(encoding="utf-8")
        line = next(l for l in src.splitlines() if "var HIDDEN_RE" in l)
        for piece in (r"\u034F", r"\u115F", r"\u1160", r"\u3164", r"\uFFA0", r"\uFFF9-\uFFFB", r"\uDB40[\uDC00-\uDC7F]"):
            self.assertIn(piece, line)
        self.assertIn("codePointAt", src)

    @unittest.skipUnless(shutil.which("node"), "no node")
    def test_node_flags_each(self):
        script = (r"const s=require('fs').readFileSync(process.argv[1],'utf8');const re=eval(s.match(/var HIDDEN_RE = (\/.*\/g);/)[1]);"
                  r"const c=['a\u{E0041}b','a\u034Fb','a\u3164b','a\uFFFAb','a\u202Eb','plain'];"
                  "console.log(c.map(x=>{re.lastIndex=0;return re.test(x)}).join(','))")
        out = subprocess.run(["node", "-e", script, str(JS)], capture_output=True, text=True, timeout=30)
        self.assertEqual(out.stdout.strip(), "true,true,true,true,true,false", out.stderr)


if __name__ == "__main__":
    unittest.main()
