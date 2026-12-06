"""Builds the frozen 1.10.2 Wisdom home used by test_build64_wisdom_store.py. NOT a test (pytest does not collect this name).

It runs the REAL 1.10.2 code (git worktree of commit db148f8) with a test key patched in, so no OS secret store is touched:

    git worktree add C:\\tmp\\trigami-scratch\\b64\\wt-1102 db148f8
    .venv\\Scripts\\python.exe tests\\fixtures\\wisdom_1_10_2\\make_fixture.py C:\\tmp\\trigami-scratch\\b64\\wt-1102 <out_dir>

and then copies <out_dir>/lessons/bank.json and state.json here. The key is the one tests/conftest.py patches in.
"""
import json
import sys
from pathlib import Path

repo, out = Path(sys.argv[1]), Path(sys.argv[2])
sys.path.insert(0, str(repo))
from trigami import wisdom as W  # noqa: E402  (the 1.10.2 module, from the worktree)

assert str(repo) in str(Path(W.__file__)), W.__file__
W._KEY = b"test-wisdom-approval-key-0123456789"
DAY = 86400.0
T0 = 1_800_000_000.0
now = [T0 - 200 * DAY]
w = W.Wisdom(out, clock=lambda: now[0])


def add(scope, trigger, wrong, works, source="retry"):
    reason, x = w.add(scope=scope, trigger=trigger, wrong=wrong, works=works, source=source)
    assert not reason, reason
    return x["id"]


# two old lessons that will be archived (one approved, one waiting)
old_ok = add("global", {"keywords": ["oldie"]}, "an old thing broke", "an old fix works")
old_pending = add("global", {"keywords": ["oldie2"]}, "another old thing broke", "another old fix")
assert w.approve(old_ok)
now[0] = T0
ok1 = add("global", {"tool": "remote_run", "program": "robocopy", "signature": "process cannot access the file because it is being used by another process",
                     "platform": "windows"},
          "robocopy hit a locked file,  twice ", "pass /R:1 /W:1 so it gives up (caf\u00e9 \u00fcber)")
ok2 = add("project:p1", {"keywords": ["install", "setup"], "tool": "shell"}, "the installer waited forever", "use its quiet flag")
waiting = add("machine:box", {"program": "msiexec"}, "msiexec asked a question", "pass the quiet switch")
mine = add("global", {"keywords": ["mine"]}, "I typed this one", "and it is right")
legacy = add("project:p1", {"keywords": ["legacy"]}, "a lesson from before approvals", "it has no status")
for lid in (ok1, ok2):
    assert w.approve(lid)
assert w.edit(mine, "I typed this one  (edited)", "and it is right now") == ""
w.count_shown([ok1, ok2, waiting])
w.count_shown([ok1])
w.count_result(ok1, True)
w.count_result(ok2, False)
w.set_builtin("builtin:robocopy", False)
w.maintain()  # the two old ones are archived (unused for 180 days)
bank = json.loads((out / "lessons" / "bank.json").read_text(encoding="utf-8"))
assert {x["id"] for x in bank if x["archived"]} == {old_ok, old_pending}
# the one hand-made row: a 1.10.0-era lesson with no status field at all
for x in bank:
    if x["id"] == legacy:
        x.pop("status", None)
        x.pop("approval", None)
(out / "lessons" / "bank.json").write_text(json.dumps(bank, ensure_ascii=False, indent=1), encoding="utf-8")
# what the 1.10.2 code says about each row, to compare with after the move: the content hash (phone approval) and whether its signature verified
expected = {x["id"]: {"hash": W.content_hash(x), "approved": W._approved(x)} for x in bank}
(out / "expected.json").write_text(json.dumps(expected, indent=1), encoding="utf-8")
print(json.dumps({"ok1": ok1, "ok2": ok2, "old_ok": old_ok, "old_pending": old_pending, "waiting": waiting, "mine": mine, "legacy": legacy}))
