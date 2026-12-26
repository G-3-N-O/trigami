"""The run card (build 44): what a finished run tells the person, in four short parts.

The model may end its final answer with one optional fenced block tagged `trigami-card`:

    ```trigami-card
    {"next_steps": ["Run: python bot.py --login"], "not_verified": ["Only tested with mock data"]}
    ```

`split_final` takes that block out of the visible text and returns what it said. The card itself (`build_card`) is
made by the harness: the state, the seconds and the "verified" lines come from facts the harness saw (the project's
tests, a live check), never from what the model claims. Prose is never scraped for steps.
"""

from __future__ import annotations

import json
import re
import unicodedata

CARD_TAG = "trigami-card"
MAX_STEPS = 8
MAX_STEP_CHARS = 200
MAX_LINES = 8
MAX_BLOCK_CHARS = 4000  # a block longer than this is dropped (and still removed from the text)

# One short paragraph for the system prompts (native and text mode): paid on every run, so it stays small.
CARD_HELP = (
    "Only when the person must do something themselves (log in, add a key, run a command) or you could not verify "
    "something, end your final answer with a block ```trigami-card on its own line, then "
    '{"next_steps": ["..."], "not_verified": ["..."]}, then ``` on its own line. Otherwise add no block.'
)

LABELS = {"finished": "Finished", "needs_you": "Finished, needs you", "stopped": "Stopped", "failed": "Failed"}
STATES = tuple(LABELS)
_FAILED = ("tests_failed", "tests_weakened", "provider_error", "parse_failed", "context_overflow", "error")

_BLOCK = re.compile(r"(?:^|\r?\n)[ \t]*```[ \t]*" + re.escape(CARD_TAG) + r"[ \t]*\r?\n(.*?)\r?\n?[ \t]*```[ \t]*(?=\r?\n|$)",
                    re.DOTALL | re.IGNORECASE)
_CTRL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")
# Build 76 (item 163): bidi controls and invisible characters (zero-width, BOM, Unicode tag characters) can make card text read differently
# from what it says, so they are removed (not turned into spaces) from every line a card shows.
_HIDDEN_EXTRA = frozenset(["ㅤ", "ﾠ", "ᅟ", "ᅠ"])  # Hangul fillers: blank-looking letters (category Lo)


def _invisible(ch: str) -> bool:
    """Every format character (category Cf: zero-width, bidi, soft hyphen, word joiner, BOM, Unicode tags, ...) plus variation
    selectors and Hangul fillers. This also drops U+200D (the emoji joiner); a joined emoji then shows as its parts, which is safe."""
    o = ord(ch)
    return unicodedata.category(ch) == "Cf" or 0xFE00 <= o <= 0xFE0F or 0xE0100 <= o <= 0xE01EF or ch in _HIDDEN_EXTRA


def _strip_invisible(value: str) -> str:
    return "".join(ch for ch in value if not _invisible(ch))


def _clean_line(value: object, limit: int = MAX_STEP_CHARS) -> str:
    if not isinstance(value, str):
        return ""
    return " ".join(_CTRL.sub(" ", _strip_invisible(value)).split())[:limit]


STOP_WORDS = {"budget": "Stopped: the step limit was reached", "stall": "Stopped: nothing was finishing, so it asked to stop",
              "loop": "Stopped: it was repeating itself", "canceled": "Stopped: canceled", "no_work": "Stopped: it did no work",
              "interrupted": "Stopped: interrupted"}


def _strs(value: object) -> list[str]:
    return [x for x in value if isinstance(x, str) and x.strip()][:MAX_STEPS * 2] if isinstance(value, list) else []


def _clean_list(value: object) -> list[str]:
    if not isinstance(value, list):
        return []
    out: list[str] = []
    for item in value[:MAX_STEPS * 4]:
        line = _clean_line(item)
        if line and line not in out:
            out.append(line)
        if len(out) >= MAX_STEPS:
            break
    return out


def split_final(text: str) -> tuple[str, dict]:
    """(visible text, model card). Every trigami-card block is removed from the text; the last one that holds a JSON
    object is the card: {"next_steps": [...], "not_verified": [...]} (each at most 8 lines of 200 characters). With no
    block, or an unreadable one, the card is {}. Never raises."""
    if not isinstance(text, str) or CARD_TAG not in text.lower():
        return (text if isinstance(text, str) else ""), {}
    card: dict = {}
    try:
        for m in _BLOCK.finditer(text):
            body = m.group(1).strip()
            if not body or len(body) > MAX_BLOCK_CHARS:
                continue
            try:
                obj = json.loads(body)
            except ValueError:
                continue
            if isinstance(obj, dict):
                steps, nv = _clean_list(obj.get("next_steps")), _clean_list(obj.get("not_verified"))
                card = {k: v for k, v in (("next_steps", steps), ("not_verified", nv)) if v}
        clean = _BLOCK.sub("", text)
    except Exception:
        return text, {}
    return clean.strip() if clean != text else text, card


def _split_scratch(written: list[str], tidied: list[str]) -> tuple[list[str], list[str], int, int]:
    """Item 69: (real files written, loose scratch files still in the project, count kept in .scratch, count kept in the old
    .trigami/scratch folder). A file the run wrote is scratch when it sits in `.scratch/` or `.trigami/` or its name reads as
    scratch (tidy.looks_like_scratch); one the tidy moved (`tidied`) is already out of the way and is not listed at all."""
    from .tidy import looks_like_scratch
    moved = {t.replace("\\", "/").lower() for t in tidied}
    real: list[str] = []
    loose: list[str] = []
    hidden = old_hidden = 0
    for w in written:
        low = w.replace("\\", "/").lower().removeprefix("./")
        if low.startswith(".trigami/") or "/.trigami/" in low:
            old_hidden += 1
        elif low.startswith(".scratch/") or "/.scratch/" in low or low in moved:
            hidden += 1
        elif looks_like_scratch(low):
            loose.append(w)
        else:
            real.append(w)
    return real, loose, hidden, old_hidden


def wisdom_line(facts: dict) -> str:
    """Item 67: "Used 3 lessons and 1 skill. Saved 2 lessons. 1 skill waits for your OK." from the facts keys wisdom_used,
    wisdom_saved, skills_used and waiting (whole numbers); zero parts are left out; "" when all are zero."""
    def num(key: str) -> int:
        v = facts.get(key)
        return v if isinstance(v, int) and not isinstance(v, bool) and v > 0 else 0

    def n_of(n: int, word: str) -> str:
        return f"{n} {word}" + ("" if n == 1 else "s")

    lessons, saved, skills, waiting = num("wisdom_used"), num("wisdom_saved"), num("skills_used"), num("waiting")
    parts = []
    used = [n_of(n, w) for n, w in ((lessons, "lesson"), (skills, "skill")) if n]
    if used:
        parts.append("Used " + " and ".join(used) + ".")
    if saved:
        parts.append(f"Saved {n_of(saved, 'lesson')}.")
    if waiting:
        parts.append(f"{n_of(waiting, 'skill')} {'waits' if waiting == 1 else 'wait'} for your OK.")
    return " ".join(parts)


def build_card(status: str, steps: int, seconds: float, model_card: dict | None = None, facts: dict | None = None) -> dict:
    """The card for a run that ended with `status` after `steps` agent steps and `seconds` seconds.
    `model_card` is what split_final returned (only next_steps and not_verified are read; its "verified" is ignored).
    `facts` is what the harness saw: {"tests": "passed" | "failed" | "", "live": [{"state": "done" | "skipped" |
    "failed" | "not_possible", "services": [str]}], "mocked": bool}."""
    model_card = model_card if isinstance(model_card, dict) else {}
    facts = facts if isinstance(facts, dict) else {}
    status = str(status or "")
    next_steps = _clean_list(model_card.get("next_steps"))
    verified: list[str] = []
    not_verified = _clean_list(model_card.get("not_verified"))

    if facts.get("verification_gap"):
        not_verified.insert(0, _clean_line(facts["verification_gap"], 160))
    if facts.get("tests") == "passed":
        verified.append("Tests passed (the project's own tests" + (")" if facts.get("tests_unsure") else ", after the last change)"))
    elif facts.get("tests") == "failed":
        line = _clean_line(facts.get("tests_line"), 140).rstrip(".")
        not_verified.insert(0, ("Not finished: " + line) if line else "The project's tests do not pass")
        met = _clean_line(facts.get("targets_met"), 160)
        if met:  # build 88: what was reached is said plainly beside what was not
            verified.append(met.rstrip("."))
    live = facts.get("live")
    for item in live if isinstance(live, list) else []:
        if not isinstance(item, dict):
            continue
        names = ", ".join(_clean_line(s, 60) for s in (item.get("services") or [])[:4] if isinstance(s, str))
        names = f" ({names})" if names else ""
        state = item.get("state")
        if state == "done":
            verified.append("Verified: live" + names)
        elif state == "failed":
            not_verified.append("Live check failed" + names)
        elif state in ("skipped", "not_possible"):
            not_verified.append("Not verified live" + names)
    if facts.get("mocked"):
        not_verified.append("External services were only mocked")
    # Build 61 (9f): an honest card always has done, not done and left behind, from what the harness saw (never from the model's
    # claims), and says plainly when the changes were not checked.
    done = [_clean_line(s, 120) for s in _strs(facts.get("plan_done"))]
    # Build 67 (item 43): the plan and the card must agree. A step that says to run the tests is not "done" when the harness never
    # saw the tests pass (they were blocked or never run); it moves to "not done" with the reason.
    plan_extra: list[str] = []
    if facts.get("tests") != "passed" and not facts.get("tests_seen"):  # build 68 (item 61): a passing run whose summary was missed still counts
        from .gate import RUN_TESTS_STEP
        kept = []
        for item in done:
            if RUN_TESTS_STEP.search(item):
                plan_extra.append(item + " (the tests did not run)")
            else:
                kept.append(item)
        done = kept
    blocked_cmd = str(facts.get("tests_blocked") or "").strip()
    if blocked_cmd:
        not_verified.insert(0, "The test run was blocked: " + _clean_line(blocked_cmd, 80))
    wrote, scratch_left, scratch_hidden, scratch_old = _split_scratch(_strs(facts.get("written")), _strs(facts.get("tidied")))
    if wrote:
        done.append(f"Wrote or changed {len(wrote)} file{'s' if len(wrote) != 1 else ''}: " + ", ".join(_clean_line(w, 60) for w in wrote[:4]) + (" and more" if len(wrote) > 4 else ""))
    open_steps = [_clean_line(s, 120) for s in _strs(facts.get("plan_open"))]
    if status == "done":  # item 81: a "Report result" step is done by the final answer itself; it never needs a tool call
        from .gate import is_report_step
        done += [s for s in open_steps if is_report_step(s)]
        open_steps = [s for s in open_steps if not is_report_step(s)]
    not_done = open_steps + [_clean_line(s, 140) for s in plan_extra]
    rungs = _strs(facts.get("rungs"))
    if rungs:  # item 8: what the when-stuck ladder tried, in plain words
        done.append("Got stuck and tried: " + ", ".join(_clean_line(r, 50) for r in rungs[:6]))
    fb = _clean_line(facts.get("fallback_failed"), 140)
    if fb:  # item 80c: why asking the fallback model did not help, in plain words
        done.append("Asked the fallback model for help: " + fb.rstrip(".") + ".")
    hl = _clean_line(facts.get("help_line"), 220)
    if hl:  # build 69 (A11): "Asked for help: searched the web once; asked Claude once (it said: ...)." (first: it must not be cut off)
        done.insert(0, hl)
    if facts.get("could_not_finish") is True:  # build 69 (A11): never a bare Failed or Stopped: what was tried, and the one thing needed
        tried = [_clean_line(t, 130) for t in _strs(facts.get("help_tried"))[:4]]
        not_done = ["Could not finish. Tried: " + t for t in tried if t][:4] + not_done if tried else ["Could not finish."] + not_done
        need = _clean_line(facts.get("help_need"), 200)
        if need:
            next_steps = [need] + [n for n in next_steps if n != need]
            next_steps = next_steps[:MAX_STEPS]
    if status in STOP_WORDS:
        not_done.insert(0, STOP_WORDS[status])
    left = []
    for item in _strs(facts.get("jobs_running")):
        left.append("Still running on another machine: " + _clean_line(item, 120))
    for item in _strs(facts.get("remote_written")):
        left.append("File written on another machine: " + _clean_line(item, 140))
    for name in scratch_left:  # item 69: scratch files are never listed as work done; they are listed as left behind
        left.append("Scratch file left in the project: " + _clean_line(name, 100))
    if scratch_hidden:
        left.append(f"{scratch_hidden} scratch file{'s' if scratch_hidden != 1 else ''} in .scratch (safe to delete)")
    if scratch_old:  # build 80: the folder older runs used; named only when it has files
        left.append(f"{scratch_old} scratch file{'s' if scratch_old != 1 else ''} in .trigami/scratch (safe to delete)")
    # Items 63, 71, 81: say "not checked" only when no test run was seen at all; never beside "tests do not pass".
    tests_known = facts.get("tests") in ("passed", "failed") or bool(facts.get("tests_seen"))
    if (wrote or scratch_left or scratch_hidden or scratch_old) and not tests_known and not any(isinstance(i, dict) and i.get("state") == "done" for i in (live if isinstance(live, list) else [])):
        not_verified.append("The changes were not checked by running tests")
    if facts.get("checks_not_run"):  # build 125: a project on another machine
        not_verified.append(_clean_line(facts["checks_not_run"], 220))
    # Build 97: the finish check's requirements with no evidence are the same list the final text prints ("Not verified:"), so the card
    # and the text agree. When the combined list is cut, the last line says how many more there are.
    not_verified += [_clean_line(s, 140) for s in _strs(facts.get("finish_check_missing"))]
    not_verified = list(dict.fromkeys(not_verified))
    if len(not_verified) > MAX_LINES:
        more = len(not_verified) - (MAX_LINES - 1)
        not_verified = not_verified[:MAX_LINES - 1] + [f"and {more} more not verified"]
    verified = list(dict.fromkeys(verified))[:MAX_LINES]

    if status == "done" and facts.get("file_change_declined") is True:
        state = "stopped"
        not_done.insert(0, "The file change was declined.")
    elif status == "done":
        state = "needs_you" if next_steps else "finished"
    elif status in _FAILED:
        state = "failed"
    else:
        state = "stopped"  # budget, no_work, stall, loop, canceled, interrupted, anything else
    try:
        secs = round(max(0.0, float(seconds)), 1)
    except (TypeError, ValueError):
        secs = 0.0
    card = {"state": state, "label": LABELS[state], "seconds": secs, "next_steps": next_steps,
            "done": done[:MAX_LINES], "not_done": not_done[:MAX_LINES], "left_behind": left[:MAX_LINES],
            "verified": verified, "not_verified": not_verified}
    wl = wisdom_line(facts)
    if wl:  # item 67: the used-and-learned line (only present when there is something to say)
        card["wisdom"] = wl
    notes = [_clean_line(n, 60) for n in _strs(facts.get("project_notes"))][:8]  # build 69 (C2): which instruction files were read
    notes = [n for n in notes if n]
    if notes:
        card["project_notes"] = notes
    return card


def clean_card(raw: object) -> dict | None:
    """A stored or received card checked field by field (history, API): None when it is not a card."""
    if not isinstance(raw, dict) or raw.get("state") not in STATES:
        return None
    try:
        secs = round(max(0.0, min(float(raw.get("seconds") or 0), 1e7)), 1)
    except (TypeError, ValueError):
        secs = 0.0
    state = raw["state"]
    out = {"state": state, "label": LABELS[state], "seconds": secs, "next_steps": _clean_list(raw.get("next_steps")),
           "done": _clean_list(raw.get("done")), "not_done": _clean_list(raw.get("not_done")),
           "left_behind": _clean_list(raw.get("left_behind")),
           "verified": _clean_list(raw.get("verified")), "not_verified": _clean_list(raw.get("not_verified"))}
    wl = _clean_line(raw.get("wisdom"), 200)
    if wl:
        out["wisdom"] = wl
    notes = [n for n in (_clean_line(x, 60) for x in (raw.get("project_notes") if isinstance(raw.get("project_notes"), list) else [])[:8]) if n]
    if notes:
        out["project_notes"] = notes
    return out


def card_lines(card: dict | None) -> list[str]:
    """The card as plain lines (terminal, phone, job summaries)."""
    c = clean_card(card)
    if c is None:
        return []
    mins, secs = divmod(int(c["seconds"]), 60)
    took = f"{mins} min {secs} s" if mins else f"{secs} s"
    lines = [f"{c['label']} in {took}"] if c["seconds"] else [c["label"]]
    if c["next_steps"]:
        lines.append("What you need to do:")
        lines += [f"  {i}. {s}" for i, s in enumerate(c["next_steps"], 1)]
    for key, title in (("done", "Done:"), ("not_done", "Not done:"), ("left_behind", "Left behind:")):
        if c.get(key):
            lines.append(title)
            lines += [f"  - {s}" for s in c[key]]
    if c["verified"]:
        lines.append("Checked:")
        lines += [f"  - {s}" for s in c["verified"]]
    if c["not_verified"]:
        lines.append("Not checked:")
        lines += [f"  - {s}" for s in c["not_verified"]]
    if c.get("wisdom"):
        lines.append(c["wisdom"])
    return lines


def card_text(card: dict | None) -> str:
    return "\n".join(card_lines(card))
