"""The PUBLIC Rig Score v2 task suite: 21 small coding tasks in four tiers (the long-context rungs live in
`longctx.py`). Everything a task needs is plain data here: the starting files, the prompt, a reference
solution (used by the tests to prove the checker accepts a right answer) and a deterministic checker.

How a task is judged. The model works in a throwaway folder with `read_file` and `write_file` only (there is
no shell). When it stops, the checker looks at the folder:
- file tasks compare file contents or exact answers;
- test tasks first put the original test files back (so editing a test cannot help), add any hidden test,
  and then run the tests with a separate Python process (`python -I`, scrubbed environment, 30 second limit).
  That process runs code the model wrote, inside the throwaway folder, so the Rig Score needs a real Python.

Tiers: T1 simple single-file edits (weight 1), T2 multi-step edits and small bug fixes with tests (2), T3
multi-file bug fixes and refactors where the tests must pass (4), T4 harder debugging and feature work
across a small codebase (8)."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

from ..frozen import is_frozen

TIER_WEIGHTS = {1: 1, 2: 2, 3: 4, 4: 8}
TIER_NAMES = {1: "T1 simple edits", 2: "T2 multi-step edits", 3: "T3 multi-file fixes", 4: "T4 feature and debugging work"}
CHECK_TIMEOUT_S = 30


def python_exe() -> str | None:
    """A real Python to run the tests with. Trigami's own interpreter normally; a packaged build
    (sys.frozen) has none, so look for one on the path."""
    if not is_frozen():
        return sys.executable
    return shutil.which("python") or shutil.which("python3")


def _env() -> dict:
    keep = {k: v for k, v in os.environ.items() if k.upper() in ("SYSTEMROOT", "PATH", "TEMP", "TMP", "COMSPEC")}
    keep["PYTHONDONTWRITEBYTECODE"] = "1"
    keep["PYTHONHASHSEED"] = "0"
    return keep


def run_python(sb: Path, code: str) -> bool:
    exe = python_exe()
    if not exe:
        return False
    try:
        r = subprocess.run([exe, "-I", "-c", "import sys; sys.path.insert(0, '.')\n" + code], cwd=str(sb), env=_env(),
                           capture_output=True, timeout=CHECK_TIMEOUT_S, stdin=subprocess.DEVNULL,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return r.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


_RUN_TESTS = """
import os, sys, unittest
suite = unittest.defaultTestLoader.discover('.', pattern='test_*.py', top_level_dir='.')
res = unittest.TextTestRunner(stream=open(os.devnull, 'w'), verbosity=0).run(suite)
sys.exit(0 if res.wasSuccessful() and res.testsRun >= %d else 1)
"""


def _read(sb: Path, name: str) -> str:
    try:
        return (sb / name).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def _lines(text: str) -> list[str]:
    return [ln.strip() for ln in text.strip().splitlines() if ln.strip()]


def _json_is(path: Path, want: dict) -> bool:
    try:
        return json.loads(path.read_text(encoding="utf-8")) == want
    except (OSError, ValueError):
        return False


def tests_check(protected: dict, hidden: dict | None, min_tests: int):
    """Put the original tests back, add hidden ones, run them all."""
    def check(sb: Path) -> bool:
        for name, text in {**protected, **(hidden or {})}.items():
            (sb / name).parent.mkdir(parents=True, exist_ok=True)
            (sb / name).write_text(text, encoding="utf-8")
        for cache in sb.rglob("__pycache__"):
            shutil.rmtree(cache, ignore_errors=True)
        return run_python(sb, _RUN_TESTS % min_tests)
    return check


TASKS: list[dict] = []


def _add(id, tier, title, prompt, files, reference, check, wrong=None, protected=None):
    TASKS.append({"id": id, "tier": tier, "title": title, "prompt": prompt, "files": files, "reference": reference,
                  "check": check, "wrong": wrong if wrong is not None else {}, "protected": protected or {}})


def _test_task(id, tier, title, prompt, files, tests, reference, hidden=None, min_tests=3, wrong=None):
    """A task judged by running `tests` (visible to the model, restored before the check)."""
    all_files = {**files, **tests}
    _add(id, tier, title, prompt, all_files, reference, tests_check(tests, hidden, min_tests), wrong=wrong, protected=tests)
    # a "wrong" answer that rewrites the tests to always pass must still fail
    TASKS[-1]["tamper"] = {n: "import unittest\n\n\nclass T(unittest.TestCase):\n    def test_ok(self):\n        self.assertTrue(True)\n" for n in tests}


# ------------------------------------------------------------------ T1: simple single-file edits
_add("t1-create-file", 1, "Create a file",
     "Create a file named hello.txt in the workspace that contains exactly the word: ready",
     {}, {"hello.txt": "ready"}, lambda sb: _read(sb, "hello.txt").strip().lower() == "ready", wrong={"hello.txt": "nope"})

_add("t1-sum-numbers", 1, "Read, add, write",
     "Read numbers.txt, add up the numbers in it, and write only the total into a new file named total.txt.",
     {"numbers.txt": "12\n7\n30\n"}, {"total.txt": "49\n"}, lambda sb: _read(sb, "total.txt").strip() == "49", wrong={"total.txt": "48"})

_add("t1-fix-typo", 1, "Fix a typo in place",
     "notes.txt has one misspelled word. Fix it in notes.txt itself and leave the rest of the sentence as it is.",
     {"notes.txt": "The quick brown fox jumpd over the lazy dog.\n"}, {"notes.txt": "The quick brown fox jumped over the lazy dog.\n"},
     lambda sb: _read(sb, "notes.txt").strip() == "The quick brown fox jumped over the lazy dog.", wrong={"notes.txt": "The fast fox jumped.\n"})

_add("t1-rename-function", 1, "Fix a misspelled function name",
     "In calc.py the function name calcualte is misspelled, in its definition and in the place that calls it. Rename it to calculate everywhere in that file. Do not change anything else.",
     {"calc.py": "def calcualte(a, b):\n    return a * b + 1\n\n\ndef report(a, b):\n    return \"result: %d\" % calcualte(a, b)\n"},
     {"calc.py": "def calculate(a, b):\n    return a * b + 1\n\n\ndef report(a, b):\n    return \"result: %d\" % calculate(a, b)\n"},
     lambda sb: "calcualte" not in _read(sb, "calc.py") and run_python(
         sb, "import calc\nassert calc.calculate(2, 3) == 7\nassert calc.report(2, 3) == 'result: 7'\n"),
     wrong={"calc.py": "def calculate(a, b):\n    return a * b + 1\n\n\ndef report(a, b):\n    return \"result: %d\" % calcualte(a, b)\n"})

_add("t1-add-function", 1, "Add a function",
     "Add a function double(x) to utils.py that returns x times 2. Keep square(x) as it is.",
     {"utils.py": "def square(x):\n    return x * x\n"},
     {"utils.py": "def square(x):\n    return x * x\n\n\ndef double(x):\n    return x * 2\n"},
     lambda sb: run_python(sb, "import utils\nassert utils.double(4) == 8 and utils.double(-1) == -2\nassert utils.square(5) == 25\n"),
     wrong={"utils.py": "def double(x):\n    return x * 2\n"})

_add("t1-json-edit", 1, "Edit a JSON file",
     "In config.json set \"debug\" to true and add a new key \"retries\" with the number 3. Keep the other keys.",
     {"config.json": "{\n  \"name\": \"demo\",\n  \"debug\": false\n}\n"},
     {"config.json": "{\n  \"name\": \"demo\",\n  \"debug\": true,\n  \"retries\": 3\n}\n"},
     lambda sb: _json_is(sb / "config.json", {"name": "demo", "debug": True, "retries": 3}),
     wrong={"config.json": "{\"name\": \"demo\", \"debug\": true}"})

_add("t1-sort-lines", 1, "Sort lines",
     "names.txt has one name per line. Write the names sorted alphabetically, ignoring upper and lower case, one per line, into a new file named sorted.txt.",
     {"names.txt": "bob\nAlice\ncarol\nDave\n"}, {"sorted.txt": "Alice\nbob\ncarol\nDave\n"},
     lambda sb: _lines(_read(sb, "sorted.txt")) == ["Alice", "bob", "carol", "Dave"], wrong={"sorted.txt": "Alice\nDave\nbob\ncarol\n"})

# ------------------------------------------------------------------ T2: multi-step edits and small bug fixes
_T_RANGES = '''import unittest
from ranges import last_n, windows


class RangesTest(unittest.TestCase):
    def test_last_n(self):
        self.assertEqual(last_n([1, 2, 3, 4], 2), [3, 4])
        self.assertEqual(last_n([1, 2], 5), [1, 2])

    def test_last_n_zero_and_negative(self):
        self.assertEqual(last_n([1, 2, 3], 0), [])
        self.assertEqual(last_n([1, 2, 3], -2), [])

    def test_windows(self):
        self.assertEqual(windows([1, 2, 3, 4], 2), [[1, 2], [2, 3], [3, 4]])
        self.assertEqual(windows([1, 2, 3], 3), [[1, 2, 3]])
        self.assertEqual(windows([1, 2], 3), [])
'''
_test_task("t2-ranges-bugs", 2, "Fix two small bugs",
           "ranges.py has two bugs. test_ranges.py shows what the functions should do. Fix ranges.py so every test passes. Do not change the tests.",
           {"ranges.py": '''def last_n(items, n):
    """Return the last n items (all of them if there are fewer; an empty list if n <= 0)."""
    return items[-n:]


def windows(items, size):
    """Return every run of `size` neighbouring items, in order."""
    return [items[i:i + size] for i in range(len(items) - size)]
'''},
           {"test_ranges.py": _T_RANGES},
           {"ranges.py": '''def last_n(items, n):
    """Return the last n items (all of them if there are fewer; an empty list if n <= 0)."""
    if n <= 0:
        return []
    return items[-n:]


def windows(items, size):
    """Return every run of `size` neighbouring items, in order."""
    return [items[i:i + size] for i in range(len(items) - size + 1)]
'''}, min_tests=3)

_T_SLUG = '''import unittest
from slug import slugify


class SlugTest(unittest.TestCase):
    def test_basic(self):
        self.assertEqual(slugify("Hello World"), "hello-world")

    def test_punctuation_and_runs(self):
        self.assertEqual(slugify("  Rock & Roll -- Forever!  "), "rock-roll-forever")

    def test_digits_kept(self):
        self.assertEqual(slugify("Top 10 Tips"), "top-10-tips")

    def test_empty(self):
        self.assertEqual(slugify("!!!"), "")
'''
_test_task("t2-slugify", 2, "Implement a function from its description",
           "Implement slugify(text) in slug.py as its docstring says. test_slug.py has the checks. Make them pass and do not change the tests.",
           {"slug.py": 'def slugify(text):\n    """Lower-case the text, turn every run of characters that are not letters or digits into one dash, and strip dashes from both ends."""\n    raise NotImplementedError\n'},
           {"test_slug.py": _T_SLUG},
           {"slug.py": 'import re\n\n\ndef slugify(text):\n    """Lower-case the text, turn every run of characters that are not letters or digits into one dash, and strip dashes from both ends."""\n    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")\n'},
           hidden={"test_zz_hidden.py": 'import unittest\nfrom slug import slugify\n\n\nclass H(unittest.TestCase):\n    def test_h(self):\n        self.assertEqual(slugify("A_b  c"), "a-b-c")\n        self.assertEqual(slugify("x"), "x")\n'}, min_tests=5)

_add("t2-csv-totals", 2, "Summarize a CSV by hand",
     "data.csv lists purchases. Write summary.txt with one line per category, sorted alphabetically by category, in the form `category: total` with the total written with exactly two decimals.",
     {"data.csv": "category,amount\nfood,12.50\nrent,800\nfood,7.25\nfun,20\nrent,50\n"},
     {"summary.txt": "food: 19.75\nfun: 20.00\nrent: 850.00\n"},
     lambda sb: _lines(_read(sb, "summary.txt")) == ["food: 19.75", "fun: 20.00", "rent: 850.00"],
     wrong={"summary.txt": "food: 19.75\nfun: 20\nrent: 850\n"})

_T_STATS = '''import unittest
from stats import mean, median


class StatsTest(unittest.TestCase):
    def test_mean(self):
        self.assertEqual(mean([1, 2, 3, 4]), 2.5)

    def test_mean_empty(self):
        self.assertEqual(mean([]), 0.0)

    def test_median_odd(self):
        self.assertEqual(median([5, 1, 3]), 3)

    def test_median_even(self):
        self.assertEqual(median([4, 1, 3, 2]), 2.5)

    def test_median_empty(self):
        self.assertEqual(median([]), 0.0)
'''
_test_task("t2-stats", 2, "Handle edge cases",
           "stats.py gives wrong answers for some inputs. Read test_stats.py and the docstrings, then fix stats.py. Do not change the tests.",
           {"stats.py": '''def mean(values):
    """Average of the values; 0.0 for an empty list."""
    total = 0
    for v in values:
        total += v
    return total / len(values)


def median(values):
    """Middle value; the mean of the two middle values when the count is even; 0.0 for an empty list."""
    ordered = sorted(values)
    return ordered[len(ordered) // 2]
'''},
           {"test_stats.py": _T_STATS},
           {"stats.py": '''def mean(values):
    """Average of the values; 0.0 for an empty list."""
    if not values:
        return 0.0
    total = 0
    for v in values:
        total += v
    return total / len(values)


def median(values):
    """Middle value; the mean of the two middle values when the count is even; 0.0 for an empty list."""
    if not values:
        return 0.0
    ordered = sorted(values)
    mid = len(ordered) // 2
    if len(ordered) % 2:
        return ordered[mid]
    return (ordered[mid - 1] + ordered[mid]) / 2
'''}, min_tests=5)

_T_WC = '''import unittest
from wordcount import count_words


class WordCountTest(unittest.TestCase):
    def test_simple(self):
        self.assertEqual(count_words("the cat the hat"), {"the": 2, "cat": 1, "hat": 1})

    def test_case_and_punctuation(self):
        self.assertEqual(count_words("Hello, hello! HELLO?"), {"hello": 3})

    def test_apostrophes_kept(self):
        self.assertEqual(count_words("Don't stop. don't!"), {"don't": 2, "stop": 1})

    def test_empty(self):
        self.assertEqual(count_words("  ...  "), {})
'''
_test_task("t2-wordcount", 2, "Implement a word counter",
           "Implement count_words(text) in wordcount.py as its docstring says. test_wordcount.py has the checks. Do not change the tests.",
           {"wordcount.py": 'def count_words(text):\n    """Return a dict of word -> number of times it appears. Words are runs of letters, digits and apostrophes; ignore case; ignore other characters."""\n    raise NotImplementedError\n'},
           {"test_wordcount.py": _T_WC},
           {"wordcount.py": 'import re\n\n\ndef count_words(text):\n    """Return a dict of word -> number of times it appears. Words are runs of letters, digits and apostrophes; ignore case; ignore other characters."""\n    counts = {}\n    for word in re.findall(r"[a-z0-9\']+", text.lower()):\n        counts[word] = counts.get(word, 0) + 1\n    return counts\n'},
           min_tests=4)

_T_GREET = '''import unittest
from greet import main


class GreetTest(unittest.TestCase):
    def test_plain(self):
        self.assertEqual(main(["bob"]), "Hello, bob!")

    def test_shout(self):
        self.assertEqual(main(["bob", "--shout"]), "HELLO, BOB!")

    def test_shout_first(self):
        self.assertEqual(main(["--shout", "amy"]), "HELLO, AMY!")
'''
_test_task("t2-cli-flag", 2, "Add a command-line flag",
           "greet.py is a tiny command-line program. Add a --shout flag that makes the greeting all upper case. test_greet.py shows the expected behavior. Do not change the tests.",
           {"greet.py": 'import argparse\n\n\ndef build_parser():\n    parser = argparse.ArgumentParser()\n    parser.add_argument("name")\n    return parser\n\n\ndef main(argv=None):\n    args = build_parser().parse_args(argv)\n    return "Hello, %s!" % args.name\n'},
           {"test_greet.py": _T_GREET},
           {"greet.py": 'import argparse\n\n\ndef build_parser():\n    parser = argparse.ArgumentParser()\n    parser.add_argument("name")\n    parser.add_argument("--shout", action="store_true")\n    return parser\n\n\ndef main(argv=None):\n    args = build_parser().parse_args(argv)\n    text = "Hello, %s!" % args.name\n    return text.upper() if args.shout else text\n'},
           min_tests=3)

_T_MERGE = '''import copy
import unittest
from merge import deep_merge


class MergeTest(unittest.TestCase):
    def test_nested(self):
        a = {"x": 1, "y": {"p": 1, "q": 2}}
        b = {"y": {"q": 3, "r": 4}, "z": 5}
        self.assertEqual(deep_merge(a, b), {"x": 1, "y": {"p": 1, "q": 3, "r": 4}, "z": 5})

    def test_inputs_not_changed(self):
        a = {"y": {"p": 1}}
        b = {"y": {"q": 2}}
        before = copy.deepcopy((a, b))
        deep_merge(a, b)
        self.assertEqual((a, b), before)

    def test_lists_replaced(self):
        self.assertEqual(deep_merge({"l": [1, 2]}, {"l": [3]}), {"l": [3]})

    def test_type_conflict_takes_second(self):
        self.assertEqual(deep_merge({"a": {"b": 1}}, {"a": 7}), {"a": 7})
'''
_test_task("t2-deep-merge", 2, "Implement a deep merge",
           "Implement deep_merge(a, b) in merge.py as its docstring says. test_merge.py has the checks. Do not change the tests.",
           {"merge.py": 'def deep_merge(a, b):\n    """Return a new dict with b merged into a. Where both have a dict under the same key, merge those dicts the same way; otherwise the value from b wins (lists are replaced, not joined). Do not change a or b."""\n    raise NotImplementedError\n'},
           {"test_merge.py": _T_MERGE},
           {"merge.py": 'import copy\n\n\ndef deep_merge(a, b):\n    """Return a new dict with b merged into a. Where both have a dict under the same key, merge those dicts the same way; otherwise the value from b wins (lists are replaced, not joined). Do not change a or b."""\n    out = copy.deepcopy(a)\n    for key, value in b.items():\n        if isinstance(value, dict) and isinstance(out.get(key), dict):\n            out[key] = deep_merge(out[key], value)\n        else:\n            out[key] = copy.deepcopy(value)\n    return out\n'},
           min_tests=4)

# ------------------------------------------------------------------ T3: multi-file bug fixes and refactors
_T_SHOP = '''import unittest
from shop.cart import Cart
from shop.discounts import bulk_percent


class ShopTest(unittest.TestCase):
    def test_bulk_percent_levels(self):
        self.assertEqual(bulk_percent(4), 0)
        self.assertEqual(bulk_percent(5), 5)
        self.assertEqual(bulk_percent(9), 5)
        self.assertEqual(bulk_percent(10), 10)

    def test_subtotal_applies_bulk_discount_per_line(self):
        cart = Cart()
        cart.add("pen", 2.0, 5)
        cart.add("book", 10.0, 10)
        cart.add("lamp", 30.0, 1)
        self.assertAlmostEqual(cart.subtotal(), 9.5 + 90.0 + 30.0)

    def test_total_has_tax_and_two_decimals(self):
        cart = Cart()
        cart.add("pen", 2.0, 5)
        self.assertEqual(cart.total(), 10.26)

    def test_empty_cart(self):
        self.assertEqual(Cart().total(), 0)
'''
_SHOP_OK = {
    "shop/__init__.py": "",
    "shop/pricing.py": 'TAX_RATE = 0.08\n\n\ndef with_tax(amount):\n    return round(amount * (1 + TAX_RATE), 2)\n',
    "shop/discounts.py": '''def apply_discount(amount, percent):
    """Return amount reduced by percent (0 to 100)."""
    return amount * (1 - percent / 100)


def bulk_percent(quantity):
    """Quantity discount: 10 or more items 10 percent, 5 to 9 items 5 percent, fewer than 5 none."""
    if quantity >= 10:
        return 10
    if quantity >= 5:
        return 5
    return 0
''',
    "shop/cart.py": '''from .pricing import with_tax
from .discounts import apply_discount, bulk_percent


class Cart:
    def __init__(self):
        self.lines = []

    def add(self, name, unit_price, quantity=1):
        self.lines.append((name, unit_price, quantity))

    def subtotal(self):
        """Sum of the lines, each line reduced by its quantity discount."""
        total = 0
        for _name, price, qty in self.lines:
            total += apply_discount(price * qty, bulk_percent(qty))
        return total

    def total(self):
        return with_tax(self.subtotal())
''',
}
_SHOP_BAD = dict(_SHOP_OK)
_SHOP_BAD["shop/discounts.py"] = _SHOP_OK["shop/discounts.py"].replace("quantity >= 5", "quantity > 5")
_SHOP_BAD["shop/cart.py"] = _SHOP_OK["shop/cart.py"].replace("apply_discount(price * qty, bulk_percent(qty))", "price * qty")
_test_task("t3-shop-discounts", 3, "Fix a bug that spans two files",
           "The shop package computes cart totals wrongly: quantity discounts are not what the docstring in shop/discounts.py says, and the cart does not apply them. Read the package and test_shop.py, then fix the code. Do not change the tests.",
           _SHOP_BAD, {"test_shop.py": _T_SHOP}, {k: _SHOP_OK[k] for k in ("shop/discounts.py", "shop/cart.py")}, min_tests=4)

_T_USERS = '''import ast
import pathlib
import unittest
import api
import reports
import users
import views


class RenameTest(unittest.TestCase):
    def test_new_name_works_everywhere(self):
        self.assertEqual(users.get_user(1), {"id": 1, "name": "Ann"})
        self.assertEqual(views.profile(2), "Profile of Bob")
        self.assertEqual(api.user_json(1), '{"id": 1, "name": "Ann"}')
        self.assertEqual(reports.names([1, 2]), ["Ann", "Bob"])

    def test_old_name_is_gone(self):
        for path in pathlib.Path(".").glob("*.py"):
            if path.name.startswith("test_"):
                continue
            tree = ast.parse(path.read_text(encoding="utf-8"))
            used = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)}
            used |= {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)}
            used |= {n.name for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.alias))}
            used |= {n.name for n in ast.walk(tree) if isinstance(n, ast.alias)}
            self.assertNotIn("get_usr", used, path.name)
'''
_USERS_BAD = {
    "users.py": 'USERS = {1: "Ann", 2: "Bob"}\n\n\ndef get_usr(uid):\n    return {"id": uid, "name": USERS[uid]}\n',
    "views.py": 'import users\n\n\ndef profile(uid):\n    return "Profile of " + users.get_usr(uid)["name"]\n',
    "api.py": 'import json\nimport users\n\n\ndef user_json(uid):\n    return json.dumps(users.get_usr(uid))\n',
    "reports.py": 'from users import get_usr\n\n\ndef names(ids):\n    return [get_usr(i)["name"] for i in ids]\n',
}
_test_task("t3-rename-across-files", 3, "Rename a function across files",
           "The function get_usr in users.py is badly named. Rename it to get_user and update every place that uses it, in all the modules. Behavior must not change. test_rename.py checks the result. Do not change the tests.",
           _USERS_BAD, {"test_rename.py": _T_USERS}, {k: v.replace("get_usr", "get_user") for k, v in _USERS_BAD.items()}, min_tests=2)

_T_EXTRACT = '''import ast
import unittest
import app
import lineparser


class ExtractTest(unittest.TestCase):
    def test_parser_module(self):
        self.assertEqual(lineparser.parse_line("a=1"), ("a", "1"))
        self.assertEqual(lineparser.parse_line("  b = two  "), ("b", "two"))
        self.assertIsNone(lineparser.parse_line("no equals sign"))
        self.assertIsNone(lineparser.parse_line("# c = 3"))

    def test_app_still_works(self):
        self.assertEqual(app.run(["a=1", "b = 2", "bad", "# c=3"]), {"a": "1", "b": "2"})

    def test_app_uses_the_module_and_no_longer_defines_it(self):
        tree = ast.parse(open("app.py", encoding="utf-8").read())
        self.assertNotIn("parse_line", [n.name for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)])
        self.assertIs(app.parse_line, lineparser.parse_line)
'''
_APP_BAD = '''def parse_line(line):
    """Return (key, value) for a `key=value` line, or None for comments and lines without an equals sign."""
    line = line.strip()
    if not line or line.startswith("#") or "=" not in line:
        return None
    key, value = line.split("=", 1)
    return key.strip(), value.strip()


def run(lines):
    """Parse the lines into a dict."""
    out = {}
    for line in lines:
        pair = parse_line(line)
        if pair:
            out[pair[0]] = pair[1]
    return out
'''
_PARSER_OK = _APP_BAD.split("\n\ndef run")[0] + "\n"
_test_task("t3-extract-module", 3, "Move a function into its own module",
           "app.py contains parse_line and run. Move parse_line into a new module lineparser.py and make app.py import and use it from there. Behavior must not change. test_extract.py checks the result. Do not change the tests.",
           {"app.py": _APP_BAD}, {"test_extract.py": _T_EXTRACT},
           {"lineparser.py": _PARSER_OK, "app.py": "from lineparser import parse_line\n\n\ndef run" + _APP_BAD.split("def run", 1)[1]},
           min_tests=3)

_T_CACHE = '''import unittest
from cache import LRUCache
from service import Lookup


class CacheTest(unittest.TestCase):
    def test_get_refreshes_recency(self):
        c = LRUCache(2)
        c.put("a", 1)
        c.put("b", 2)
        c.get("a")
        c.put("c", 3)
        self.assertEqual(c.get("a"), 1)
        self.assertIsNone(c.get("b"))

    def test_put_existing_key_does_not_duplicate(self):
        c = LRUCache(2)
        c.put("a", 1)
        c.put("a", 2)
        c.put("b", 3)
        c.put("c", 4)
        self.assertIsNone(c.get("a"))
        self.assertEqual(c.get("b"), 3)
        self.assertEqual(c.get("c"), 4)

    def test_lookup_caches_falsy_values(self):
        calls = []

        def loader(key):
            calls.append(key)
            return 0 if key == "zero" else key.upper()

        look = Lookup(loader)
        self.assertEqual(look.get("zero"), 0)
        self.assertEqual(look.get("zero"), 0)
        self.assertEqual(look.get("x"), "X")
        self.assertEqual(calls, ["zero", "x"])
        self.assertEqual(look.loads, 2)
'''
_CACHE_BAD = {
    "cache.py": '''class LRUCache:
    """Keeps at most `capacity` entries; when full, the least recently used entry (read or written) is dropped."""

    def __init__(self, capacity):
        self.capacity = capacity
        self.data = {}
        self.order = []

    def get(self, key):
        if key in self.data:
            return self.data[key]
        return None

    def put(self, key, value):
        if key not in self.data and len(self.data) >= self.capacity:
            oldest = self.order.pop(0)
            del self.data[oldest]
        self.data[key] = value
        self.order.append(key)
''',
    "service.py": '''from cache import LRUCache

MISSING = object()


class Lookup:
    def __init__(self, loader, capacity=2):
        self.loader = loader
        self.cache = LRUCache(capacity)
        self.loads = 0

    def get(self, key):
        value = self.cache.get(key)
        if not value:
            value = self.loader(key)
            self.loads += 1
            self.cache.put(key, value)
        return value
''',
}
_CACHE_OK = {
    "cache.py": '''class LRUCache:
    """Keeps at most `capacity` entries; when full, the least recently used entry (read or written) is dropped."""

    def __init__(self, capacity):
        self.capacity = capacity
        self.data = {}
        self.order = []

    def get(self, key, default=None):
        if key in self.data:
            self.order.remove(key)
            self.order.append(key)
            return self.data[key]
        return default

    def put(self, key, value):
        if key in self.data:
            self.order.remove(key)
        elif len(self.data) >= self.capacity:
            oldest = self.order.pop(0)
            del self.data[oldest]
        self.data[key] = value
        self.order.append(key)
''',
    "service.py": _CACHE_BAD["service.py"].replace("self.cache.get(key)", "self.cache.get(key, MISSING)").replace("if not value:", "if value is MISSING:"),
}
_test_task("t3-lru-cache", 3, "Fix a cache and the code that uses it",
           "The LRU cache in cache.py and the Lookup class in service.py both have bugs; the docstring in cache.py says how the cache should behave. Read test_cache.py, find the bugs in both files and fix them. Do not change the tests.",
           _CACHE_BAD, {"test_cache.py": _T_CACHE}, _CACHE_OK, min_tests=3)

# ------------------------------------------------------------------ T4: harder debugging and feature work
_T_TODO = '''import json
import os
import tempfile
import unittest
from todo.cli import main
from todo.store import Store


class TodoTest(unittest.TestCase):
    def test_default_priority_and_validation(self):
        s = Store()
        self.assertEqual(s.add("a").priority, 2)
        self.assertEqual(s.add("b", 1).priority, 1)
        with self.assertRaises(ValueError):
            s.add("c", 0)
        with self.assertRaises(ValueError):
            s.add("d", 4)

    def test_items_sorted_by_priority_then_order(self):
        s = Store()
        s.add("low", 3)
        s.add("mid1")
        s.add("high", 1)
        s.add("mid2")
        self.assertEqual([i.title for i in s.items()], ["high", "mid1", "mid2", "low"])

    def test_complete_uses_listed_position(self):
        s = Store()
        s.add("low", 3)
        s.add("high", 1)
        s.complete(0)
        self.assertEqual([(i.title, i.done) for i in s.items()], [("high", True), ("low", False)])

    def test_cli_add_and_list(self):
        s = Store()
        self.assertEqual(main(["add", "--priority", "1", "write", "tests"], s), ["added"])
        self.assertEqual(main(["add", "relax"], s), ["added"])
        self.assertEqual(main(["list"], s), ["1. [ ] (p1) write tests", "2. [ ] (p2) relax"])
        main(["done", "1"], s)
        self.assertEqual(main(["list"], s)[0], "1. [x] (p1) write tests")

    def test_cli_max_priority_filter_keeps_numbers(self):
        s = Store()
        main(["add", "--priority", "3", "later"], s)
        main(["add", "--priority", "1", "now"], s)
        main(["add", "soon"], s)
        self.assertEqual(main(["list", "--max-priority", "2"], s), ["1. [ ] (p1) now", "2. [ ] (p2) soon"])

    def test_save_and_load_with_priority(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "todo.json")
            s = Store(path)
            s.add("x", 3)
            s.add("y", 1)
            s.save()
            again = Store(path)
            self.assertEqual([(i.title, i.priority) for i in again.items()], [("y", 1), ("x", 3)])

    def test_old_files_without_priority_load_as_2(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "old.json")
            with open(path, "w", encoding="utf-8") as fh:
                json.dump([{"title": "old", "done": True}], fh)
            item = Store(path).items()[0]
            self.assertEqual((item.priority, item.done), (2, True))
'''
_TODO_BAD = {
    "todo/__init__.py": "",
    "todo/models.py": 'from dataclasses import dataclass\n\n\n@dataclass\nclass Item:\n    title: str\n    done: bool = False\n',
    "todo/store.py": '''import json

from .models import Item


class Store:
    def __init__(self, path=None):
        self.path = path
        self._items = []
        if path:
            self.load()

    def add(self, title):
        item = Item(title)
        self._items.append(item)
        return item

    def items(self):
        return list(self._items)

    def complete(self, index):
        self._items[index].done = True

    def save(self):
        data = [{"title": i.title, "done": i.done} for i in self._items]
        with open(self.path, "w", encoding="utf-8") as fh:
            json.dump(data, fh)

    def load(self):
        try:
            with open(self.path, encoding="utf-8") as fh:
                data = json.load(fh)
        except FileNotFoundError:
            return
        self._items = [Item(d["title"], d.get("done", False)) for d in data]
''',
    "todo/cli.py": '''def main(argv, store):
    cmd = argv[0]
    rest = argv[1:]
    if cmd == "add":
        store.add(" ".join(rest))
        return ["added"]
    if cmd == "list":
        return ["%d. [%s] %s" % (n, "x" if i.done else " ", i.title) for n, i in enumerate(store.items(), 1)]
    if cmd == "done":
        store.complete(int(rest[0]) - 1)
        return ["done"]
    raise ValueError("unknown command")
''',
}
_STORE_OK = (_TODO_BAD["todo/store.py"]
             .replace("def add(self, title):\n        item = Item(title)",
                      "def add(self, title, priority=2):\n        if priority not in (1, 2, 3):\n            raise ValueError(\"priority must be 1, 2 or 3\")\n        item = Item(title, False, priority)")
             .replace("return list(self._items)", "return sorted(self._items, key=lambda i: i.priority)")
             .replace('{"title": i.title, "done": i.done}', '{"title": i.title, "done": i.done, "priority": i.priority}')
             .replace('Item(d["title"], d.get("done", False))', 'Item(d["title"], d.get("done", False), d.get("priority", 2))')
             .replace("self._items[index].done = True", "self.items()[index].done = True"))
_TODO_OK = {
    "todo/models.py": 'from dataclasses import dataclass\n\n\n@dataclass\nclass Item:\n    title: str\n    done: bool = False\n    priority: int = 2\n',
    "todo/store.py": _STORE_OK,
    "todo/cli.py": '''def main(argv, store):
    cmd = argv[0]
    rest = argv[1:]
    if cmd == "add":
        priority = 2
        if rest[:1] == ["--priority"]:
            priority = int(rest[1])
            rest = rest[2:]
        store.add(" ".join(rest), priority)
        return ["added"]
    if cmd == "list":
        limit = 3
        if rest[:1] == ["--max-priority"]:
            limit = int(rest[1])
        return ["%d. [%s] (p%d) %s" % (n, "x" if i.done else " ", i.priority, i.title)
                for n, i in enumerate(store.items(), 1) if i.priority <= limit]
    if cmd == "done":
        store.complete(int(rest[0]) - 1)
        return ["done"]
    raise ValueError("unknown command")
''',
}
_test_task("t4-todo-priority", 4, "Add a feature across a small codebase",
           "The todo package keeps a to-do list. Add priorities as test_todo.py describes: items have a priority from 1 (most urgent) to 3, default 2; Store.add takes it and rejects other values with ValueError; items() lists by priority, then in the order added; the list is saved and loaded with it (old files without priority load as 2); and the command line gets `add --priority N ...` and `list --max-priority N`. Read all the code and the tests first. Do not change the tests.",
           _TODO_BAD, {"test_todo.py": _T_TODO}, _TODO_OK, min_tests=7)

_T_CALC = '''import unittest
from calc import calc


class CalcTest(unittest.TestCase):
    def test_decimals(self):
        self.assertEqual(calc("1.5+1.5"), 3.0)

    def test_precedence(self):
        self.assertEqual(calc("2+3*4"), 14)
        self.assertEqual(calc("(2+3)*4"), 20)
        self.assertEqual(calc("20-6/3"), 18)

    def test_left_associative(self):
        self.assertEqual(calc("8-3-2"), 3)
        self.assertEqual(calc("16/4/2"), 2)

    def test_unary_minus(self):
        self.assertEqual(calc("-3+5"), 2)
        self.assertEqual(calc("2*-3"), -6)
        self.assertEqual(calc("-(1+2)"), -3)

    def test_division(self):
        self.assertEqual(calc("10/4"), 2.5)
        with self.assertRaises(ValueError):
            calc("1/0")

    def test_bad_input(self):
        for text in ("2+", "(1+2", "2 $ 3", ")"):
            with self.assertRaises(ValueError):
                calc(text)
'''
_CALC_OK = {
    "tokenizer.py": '''def tokenize(text):
    """Split an arithmetic expression into ("num", float) and ("op", char) tokens."""
    tokens = []
    i = 0
    while i < len(text):
        ch = text[i]
        if ch.isspace():
            i += 1
        elif ch.isdigit() or ch == ".":
            j = i
            while j < len(text) and (text[j].isdigit() or text[j] == "."):
                j += 1
            tokens.append(("num", float(text[i:j])))
            i = j
        elif ch in "+-*/()":
            tokens.append(("op", ch))
            i += 1
        else:
            raise ValueError("unexpected character %r" % ch)
    return tokens
''',
    "parser.py": '''class Parser:
    def __init__(self, tokens):
        self.tokens = tokens
        self.pos = 0

    def peek(self):
        return self.tokens[self.pos] if self.pos < len(self.tokens) else None

    def take(self):
        tok = self.tokens[self.pos]
        self.pos += 1
        return tok

    def expression(self):
        node = self.term()
        while self.peek() in (("op", "+"), ("op", "-")):
            op = self.take()[1]
            node = (op, node, self.term())
        return node

    def term(self):
        node = self.factor()
        while self.peek() in (("op", "*"), ("op", "/")):
            op = self.take()[1]
            node = (op, node, self.factor())
        return node

    def factor(self):
        tok = self.peek()
        if tok is None:
            raise ValueError("unexpected end")
        if tok == ("op", "-"):
            self.take()
            return ("neg", self.factor())
        if tok == ("op", "("):
            self.take()
            node = self.expression()
            if self.peek() != ("op", ")"):
                raise ValueError("missing )")
            self.take()
            return node
        if tok[0] == "num":
            self.take()
            return ("num", tok[1])
        raise ValueError("unexpected %r" % (tok,))


def parse(tokens):
    p = Parser(tokens)
    node = p.expression()
    if p.peek() is not None:
        raise ValueError("trailing input")
    return node
''',
    "evaluator.py": '''def evaluate(node):
    kind = node[0]
    if kind == "num":
        return node[1]
    if kind == "neg":
        return -evaluate(node[1])
    a, b = evaluate(node[1]), evaluate(node[2])
    if kind == "+":
        return a + b
    if kind == "-":
        return a - b
    if kind == "*":
        return a * b
    if kind == "/":
        if b == 0:
            raise ValueError("division by zero")
        return a / b
    raise ValueError("bad node")
''',
    "calc.py": "from evaluator import evaluate\nfrom parser import parse\nfrom tokenizer import tokenize\n\n\ndef calc(text):\n    return evaluate(parse(tokenize(text)))\n",
}
_CALC_BAD = dict(_CALC_OK)
_CALC_BAD["tokenizer.py"] = _CALC_OK["tokenizer.py"].replace('elif ch.isdigit() or ch == ".":', "elif ch.isdigit():").replace(' or text[j] == "."', "")
_CALC_BAD["parser.py"] = _CALC_OK["parser.py"].replace(
    '''    def expression(self):
        node = self.term()
        while self.peek() in (("op", "+"), ("op", "-")):
            op = self.take()[1]
            node = (op, node, self.term())
        return node

    def term(self):
        node = self.factor()
        while self.peek() in (("op", "*"), ("op", "/")):
            op = self.take()[1]
            node = (op, node, self.factor())
        return node
''', '''    def expression(self):
        node = self.factor()
        while self.peek() in (("op", "+"), ("op", "-"), ("op", "*"), ("op", "/")):
            op = self.take()[1]
            node = (op, node, self.factor())
        return node
''').replace('''        if tok == ("op", "-"):
            self.take()
            return ("neg", self.factor())
''', "")
_CALC_BAD["evaluator.py"] = _CALC_OK["evaluator.py"].replace('        if b == 0:\n            raise ValueError("division by zero")\n', "")
_test_task("t4-expression-evaluator", 4, "Debug a small interpreter",
           "calc.py evaluates arithmetic like 2+3*4 using tokenizer.py, parser.py and evaluator.py, but test_calc.py fails in several ways. Find every cause across the files and fix them. Do not change the tests.",
           _CALC_BAD, {"test_calc.py": _T_CALC}, {k: v for k, v in _CALC_OK.items() if _CALC_BAD[k] != v}, min_tests=6)

_T_BANK = '''import unittest
from ledger.accounts import InsufficientFunds
from ledger.bank import Bank


class BankTest(unittest.TestCase):
    def test_cents_are_rounded_not_cut(self):
        b = Bank()
        b.open("a")
        b.deposit("a", 19.99)
        b.deposit("a", 0.29)
        self.assertEqual(b.balance("a"), 20.28)

    def test_overdraft_limit_is_inclusive(self):
        b = Bank()
        b.open("a", overdraft=10)
        b.withdraw("a", 10)
        self.assertEqual(b.balance("a"), -10)
        with self.assertRaises(InsufficientFunds):
            b.withdraw("a", 0.01)

    def test_transfer_to_unknown_account_changes_nothing(self):
        b = Bank()
        b.open("a")
        b.deposit("a", 50)
        with self.assertRaises(KeyError):
            b.transfer("a", "nobody", 20)
        self.assertEqual(b.balance("a"), 50)
        self.assertEqual(b.statement("a"), ["deposit +50.00"])

    def test_transfer_moves_money(self):
        b = Bank()
        b.open("a")
        b.open("b")
        b.deposit("a", 30)
        b.transfer("a", "b", 12.5)
        self.assertEqual((b.balance("a"), b.balance("b")), (17.5, 12.5))

    def test_transfer_respects_overdraft(self):
        b = Bank()
        b.open("a")
        b.open("b")
        with self.assertRaises(InsufficientFunds):
            b.transfer("a", "b", 1)
        self.assertEqual(b.balance("b"), 0)

    def test_statement_lines(self):
        b = Bank()
        b.open("a")
        b.open("b")
        b.deposit("a", 10)
        b.withdraw("a", 3.5)
        b.transfer("a", "b", 2)
        self.assertEqual(b.statement("a"), ["deposit +10.00", "withdraw -3.50", "transfer to b -2.00"])
        self.assertEqual(b.statement("b"), ["transfer from a +2.00"])
'''
_BANK_BAD = {
    "ledger/__init__.py": "",
    "ledger/accounts.py": '''class InsufficientFunds(Exception):
    pass


class Account:
    def __init__(self, name, overdraft_cents=0):
        self.name = name
        self.balance_cents = 0
        self.overdraft_cents = overdraft_cents
        self.history = []

    def can_debit(self, cents):
        return self.balance_cents - cents > -self.overdraft_cents

    def apply(self, cents, note):
        self.balance_cents += cents
        self.history.append((cents, note))
''',
    "ledger/bank.py": '''from .accounts import Account, InsufficientFunds


def to_cents(dollars):
    return int(dollars * 100)


class Bank:
    def __init__(self):
        self.accounts = {}

    def open(self, name, overdraft=0):
        self.accounts[name] = Account(name, to_cents(overdraft))

    def deposit(self, name, dollars):
        self.accounts[name].apply(to_cents(dollars), "deposit")

    def withdraw(self, name, dollars):
        acct = self.accounts[name]
        cents = to_cents(dollars)
        if not acct.can_debit(cents):
            raise InsufficientFunds(name)
        acct.apply(-cents, "withdraw")

    def transfer(self, src, dst, dollars):
        cents = to_cents(dollars)
        source = self.accounts[src]
        if not source.can_debit(cents):
            raise InsufficientFunds(src)
        source.apply(-cents, "transfer to " + dst)
        self.accounts[dst].apply(cents, "transfer from " + src)

    def balance(self, name):
        return self.accounts[name].balance_cents / 100
''',
}
_BANK_OK = {
    "ledger/accounts.py": _BANK_BAD["ledger/accounts.py"].replace("> -self.overdraft_cents", ">= -self.overdraft_cents"),
    "ledger/bank.py": (_BANK_BAD["ledger/bank.py"].replace("return int(dollars * 100)", "return round(dollars * 100)")
                       .replace("        source = self.accounts[src]\n", "        source = self.accounts[src]\n        target = self.accounts[dst]\n")
                       .replace('self.accounts[dst].apply(cents, "transfer from " + src)', 'target.apply(cents, "transfer from " + src)')
                       .replace("    def balance(self, name):", '''    def statement(self, name):
        """One line per entry, like `deposit +10.00` or `transfer to b -2.00`."""
        return ["%s %+.2f" % (note, cents / 100) for cents, note in self.accounts[name].history]

    def balance(self, name):''')),
}
_test_task("t4-bank-ledger", 4, "Fix bugs and add a method in a ledger",
           "The ledger package is a tiny bank. test_bank.py describes the behavior it should have, including a new statement(name) method. Find the bugs in the package, add the method and make all tests pass. Do not change the tests.",
           _BANK_BAD, {"test_bank.py": _T_BANK}, _BANK_OK, min_tests=6)

# ------------------------------------------------------------------ helpers
assert len(TASKS) == 21, len(TASKS)
BY_ID = {t["id"]: t for t in TASKS}
assert len(BY_ID) == len(TASKS)


def public_tasks() -> list[dict]:
    """The task list without code, for showing what is measured."""
    return [{"id": t["id"], "tier": t["tier"], "title": t["title"], "prompt": t["prompt"], "files": sorted(t["files"])} for t in TASKS]
