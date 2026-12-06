"""Watching one running shell command (build 69, item 85).

The shell tool used to block in `communicate(timeout=...)`: nothing could look at the command while it ran, so a script that looped
for 25 minutes showed 0 steps, and Cancel could not reach it. Now two pipe readers feed a `LiveOutput` and `supervise` polls the
process, the cancel flag, the time limit and the output. It only reports WHY a command must end; the caller ends the tree.
"""

from __future__ import annotations

import re
import threading
import time
from collections import Counter, deque

from . import run_tuning as _rt


# Build 70: what makes two lines "the same" for the cycle check. Clock times, dates, UUIDs, hex hashes and opaque tokens (cursors, request
# ids: mixed letters and digits, no "/" or ".") differ on every pass of a loop without meaning anything. Everything else is KEPT: short
# and long numbers (a byte counter, a page number that rises is progress) and path-like or URL-like text (a copy loop over distinct
# files is progress).
_NOISE = re.compile(
    r"\d{4}-\d\d-\d\d[T ]?"  # a date
    r"|(?<!\d)\d{1,2}:\d\d(?::\d\d(?:[.,]\d+)?)?(?:Z|[+-]\d\d:?\d\d)?"  # a clock time
    r"|(?<![\w/.])[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}(?![\w/.])"  # a UUID
    r"|(?<![\w/.])(?=[0-9]*[a-fA-F])[0-9a-fA-F]{20,}(?![\w/.])"  # a hex hash or id (needs a letter, so a long number stays)
    r"|(?<![\w/.])(?=[A-Za-z0-9_\-=+]*\d)(?=[A-Za-z0-9_\-=+]*[A-Za-z])[A-Za-z0-9_\-=+]{20,}(?![\w/.\-+=])"  # an opaque token
)


KEY_HEAD = 2000  # chars of a line that are normalized; the noise patterns scan ahead and go quadratic on a 64 KB run of "-" or "=+"


def line_key(line: str) -> str:
    """Build 71: only the first KEY_HEAD chars are normalized. The rest is kept raw, so two long lines that differ only past that
    point stay distinct (a missed cycle, never a false stop)."""
    return (_NOISE.sub("~", line[:KEY_HEAD]) + line[KEY_HEAD:]).strip()


# Build 71 (items 102/105): a counter that rises while a RUNNING TOTAL stays flat is a loop that every line looks new to. the test agent's
# fetch script restarted its cursor and printed "page 7: rows=25 kept_total=25 next=yes", "page 8: ..." for minutes: the page number
# rises, so each line is new, but kept_total never grows. The rule (see `_counter_loops`): lines of one SHAPE (same text with each
# whole number of 1 to 8 digits replaced by "#") where at least one number rises and every other number is flat, and at least one flat
# number carries a clearly RUNNING-total label right before it (review M1/L5): a compound with "total" joined to another word by "_" or
# camel case (kept_total, total_kept, rows_total, totalKept), or "so far", "running total", "cumulative", "accumulated".
# A plain "total 40", "kept 100", "seen 10", "unique 12", "saved 12", "sum 5", "overall 3" or "collected 7" is NOT evidence: honest
# runs print those as constants ("step 3 of 40 (total 40 tasks)"). The label needs a left word boundary ("subtotal 3", "checksum 5",
# "unseen 4" do not count). A flat number that equals a denominator on the same line ("of N", "/N", "out of N") is never evidence.
# A bare counter ("fetching page 7"), a flat page size ("page 7: got 25 orders") and a flat parameter ("processed 17 files, 4 workers")
# stay progress. NOT numbers: a denominator (after "/", "of", "out of"), a percent, a decimal part, a version, a 9+ digit number, or one
# glued to a word or path. Those stay in the shape as text, so a changing one makes the lines distinct. A missed loop falls back to
# the command's time limit; a false stop kills honest work, so when in doubt the rule does not stop. Known misses: (build 76 caught the label AFTER its number, "25 so far", and the restart loop with no total, see
# `_CUM_AFTER` and RESTART_*) a plain-labeled flat total ("request 41: got 25, total 25"), a loop whose lines also carry a timer or
# other changing text, and a loop printing a shape for the first time (new shapes past the 2000 recorded are never called loops).
# Known false-stop risk that remains: an honest run that prints a CONSTANT running-total-labeled number ("page 7, rows_total=100")
# next to a rising counter and nothing else new for the whole window.
_NUM = re.compile(r"(?<![\w./\-$#])(\d{1,8})(?!\w|\.\d)")
_OF = re.compile(r"\bof\s+$", re.I)
_DENOM = re.compile(r"(?:\bof\s+|/)(\d{1,8})(?!\w|\.\d)", re.I)
_CUMULATIVE = re.compile(
    r"(?<![A-Za-z0-9])(?:[A-Za-z]+_total|total_[A-Za-z]+|[a-z]+Total|total[A-Z][A-Za-z]*"  # kept_total, total_kept, rowsTotal, totalKept
    r"|(?i:so far|running total|cumulative|accumulated))[\s_=:\-]*$")
# Build 76 (item 110): the label AFTER its number. "25 so far", "25 rows so far", "120 collected", "120 total so far". Plain "kept" or
# "saved" after a number stays NOT evidence ("batch 5: 100 saved" is an honest page size), and a label that is itself followed by a
# number ("100 collected 100") belongs to that next number, not to this one.
_CUM_AFTER = re.compile(
    r"^[\s,:;(\-]*(?:[A-Za-z]+\s+)?(?:so far|running total|cumulative|accumulated|collected)\b(?![\s:=]*\d)"
    r"|^[\s,:;(\-]*(?:in\s+)?total so far\b(?![\s:=]*\d)", re.I)
MAX_NUMBERS = 8
RESTART_MIN_LINES = 24  # build 76: a restart loop needs at least this many lines of one shape in the window ...
RESTART_REVISIT = 4  # ... and each distinct set of numbers seen on average at least this many times (cycling counters)
RESTART_BOUND = 100000  # a number past this is no small counter


def shape_of(key: str):
    """(shape, numbers, cumulative flags) of a line key, or None when it has no countable number (or too many)."""
    if len(key) > KEY_HEAD:  # a very long line is no counter line
        return None
    pieces: list[str] = []
    nums: list[int] = []
    cum: list[bool] = []
    denoms = {int(d) for d in _DENOM.findall(key)}
    last = 0
    for m in _NUM.finditer(key):
        before = key[max(0, m.start() - 30):m.start()]
        if key[m.end():m.end() + 1] == "%" or _OF.search(before):
            continue
        if len(nums) >= MAX_NUMBERS:
            return None
        pieces.append(key[last:m.start()])
        pieces.append("#")
        last = m.end()
        nums.append(int(m.group(1)))
        cum.append((bool(_CUMULATIVE.search(before)) or bool(_CUM_AFTER.search(key[m.end():m.end() + 30])))
                   and int(m.group(1)) not in denoms)
    if not nums:
        return None
    pieces.append(key[last:])
    return "".join(pieces), tuple(nums), tuple(cum)


class LiveOutput:
    """What a running command printed, from its two pipes. Tells output that moves on from the same lines over and over: a line is
    new the first time it is seen. Digits are NOT normalized, so a counter or a growing page number is progress. Build 71: only
    `cycling` revisits that (a rising counter next to a flat running total is a loop). What feeds `_seen` and `last_new`, and so
    `stale` and `quiet`, is unchanged: a counter line is still a new line there, so those slow rules stay the backstop."""

    SEEN_CAP = 20000  # distinct lines remembered

    def __init__(self, keep: int = _rt.COMMAND_OUTPUT_KEPT) -> None:
        self.keep = keep
        self.out = bytearray()
        self.err = bytearray()
        self.tail: list[str] = []
        self._seen: set[int] = set()
        self._part = {"out": "", "err": ""}
        self.last_new = time.monotonic()  # when a new distinct line last appeared
        self.repeated = 0  # lines seen before, since the last new one
        self._events: deque = deque(maxlen=4000)  # (time, was new, key, line) of the most recent lines, for the cycle check
        self._shapes: dict[str, tuple | None] = {}  # key -> shape_of(key), kept for the recent events (cleared when it grows)
        # shape -> [when the CURRENT streak of it began, when it was last printed] (recorded as lines arrive: the deque may be short).
        # A gap longer than the default cycle window starts a new streak (a test that shortens the window only makes this more
        # lenient), so a shape printed once long ago does not count as "printing for the whole window".
        self._shape_first: dict[str, list] = {}
        self.lock = threading.Lock()

    def feed(self, which: str, chunk: bytes) -> None:
        with self.lock:
            buf = self.out if which == "out" else self.err
            if len(buf) < self.keep:
                buf += chunk[: self.keep - len(buf)]
            text = self._part[which] + chunk.decode("utf-8", "replace")
            *lines, self._part[which] = text.split("\n")
            if len(self._part[which]) > 4000:
                lines.append(self._part[which])
                self._part[which] = ""
            for ln in lines:
                ln = ln.rstrip("\r")
                if not ln.strip():
                    continue
                self.tail = (self.tail + [ln])[-12:]
                key = line_key(ln)
                h = hash(key)
                now = time.monotonic()
                self._events.append((now, h not in self._seen, key, ln[:2000]))
                info = self._info(key)
                if info is not None:
                    rec = self._shape_first.get(info[0])
                    if rec is not None:
                        if now - rec[1] > _rt.COMMAND_CYCLE_SECONDS:
                            rec[0] = now
                        rec[1] = now
                    elif len(self._shape_first) < 2000:  # past the cap a new shape is never called a loop (a miss, not a false stop)
                        self._shape_first[info[0]] = [now, now]
                if h in self._seen:
                    self.repeated += 1
                else:
                    if len(self._seen) < self.SEEN_CAP:
                        self._seen.add(h)
                    self.last_new, self.repeated = time.monotonic(), 0  # (past the cap every line counts as moving)

    def stale(self, seconds: float = _rt.COMMAND_REPEAT_SECONDS, min_lines: int = _rt.COMMAND_REPEAT_MIN_LINES) -> bool:
        """True when lines keep arriving, none of them new, for `seconds`. A silent command is never stale: only its limit ends it."""
        with self.lock:
            return self.repeated >= min_lines and time.monotonic() - self.last_new >= seconds

    def cycling(self, seconds: float, min_lines: int = _rt.COMMAND_CYCLE_MIN_LINES, min_kinds: int = _rt.COMMAND_CYCLE_MIN_KINDS) -> bool:
        """True when, for the last `seconds`, lines kept arriving (at least `min_lines`, of at least `min_kinds` different ones) and
        every one had been printed before: output going in circles. One new line (a page number, a counter) is progress, except
        (build 71) the lines of a counter loop: a number that rises next to a flat running total. Those count as already printed,
        and as enough kinds even when they are the only kind (a plain poll with no numbers still needs `min_kinds`)."""
        with self.lock:
            now = time.monotonic()
            recent = [e for e in self._events if e[0] >= now - seconds]
            if len(recent) < min_lines:
                return False
            loops = self._counter_loops(recent, now, seconds, True)
            if not loops and now - self.last_new < seconds:
                return False
            kinds: set = set()
            for e in recent:
                info = self._info(e[2])
                if info is not None and info[0] in loops:
                    kinds.add("#" + info[0])
                    continue
                if e[1]:
                    return False
                kinds.add(e[2])
            return bool(loops) or len(kinds) >= min_kinds

    def _info(self, key: str):
        if len(key) > KEY_HEAD:  # review M2: a very long line is no counter line; do not keep it as a cache key
            return None
        if key not in self._shapes:
            if len(self._shapes) > 8000:
                self._shapes.clear()
            self._shapes[key] = shape_of(key)
        return self._shapes[key]

    def _counter_loops(self, recent: list, now: float, seconds: float, need_age: bool) -> set:
        """Shapes among `recent` events that are a counter loop: at least COMMAND_CYCLE_COUNTER_LINES lines, every number either
        rising (never down, at least 3 distinct values) or flat, at least one of each, a flat one labeled cumulative. With `need_age`
        the shape must also have been printing for the whole window (first seen at least `seconds` ago)."""
        groups: dict[str, list[tuple]] = {}
        for e in recent:
            info = self._info(e[2])
            if info is not None:
                groups.setdefault(info[0], []).append(info)
        out: set = set()
        for shape, infos in groups.items():
            if len(infos) < _rt.COMMAND_CYCLE_COUNTER_LINES:
                continue
            if need_age and now - self._shape_first.get(shape, [now])[0] < seconds:
                continue
            rising = cumulative = 0
            ok = True
            for i in range(len(infos[0][1])):
                col = [inf[1][i] for inf in infos]
                if len(set(col)) == 1:
                    cumulative += 1 if infos[0][2][i] else 0
                elif len(set(col)) >= 3 and all(a <= b for a, b in zip(col, col[1:])):
                    rising += 1
                else:
                    ok = False
                    break
            if ok and rising and cumulative:
                out.add(shape)
                continue
            # Build 76: a restart loop with no running total: a small counter that keeps cycling ("page 8: rows=25 next=yes" with the page
            # going 1..8 and starting over). Many lines, few distinct number sets, every one seen again and again, nothing else changing.
            # A long healthy log has a new number set on almost every line, so it never gets here.
            tuples = [inf[1] for inf in infos]
            distinct = len(set(tuples))
            if (len(infos) >= RESTART_MIN_LINES and 2 <= distinct and distinct * RESTART_REVISIT <= len(infos)
                    and max(max(t) for t in tuples) < RESTART_BOUND):
                out.add(shape)
        return out

    def cycle_summary(self, seconds: float, top: int = 4) -> str:
        """A short account of what came back in the last `seconds`: "'line' x7; 'other' x7". A counter loop is one entry (its latest line)."""
        with self.lock:
            now = time.monotonic()
            recent = [e for e in self._events if e[0] >= now - seconds]
            loops = self._counter_loops(recent, now, seconds, False)
            counts: Counter = Counter()
            example: dict[str, str] = {}
            for e in recent:
                info = self._info(e[2])
                if info is not None and info[0] in loops:
                    k = "#" + info[0]
                    example[k] = e[3]  # the latest line of the counter loop
                else:
                    k = e[2]
                    example.setdefault(k, e[3])
                counts[k] += 1
            picked = [(example[k], n) for k, n in counts.most_common(top)]
        from . import redact as _redact  # a saved login value is never left as a partial prefix: scrub the whole line, then cut it
        return "; ".join(f"'{str(_redact.scrub_registered(ln))[:120]}' x{n}" for ln, n in picked)

    def quiet(self, seconds: float) -> bool:
        """True when no new distinct line appeared for `seconds` (silent, or only repeats)."""
        with self.lock:
            return time.monotonic() - self.last_new >= seconds

    def last_lines(self, n: int = 5) -> list[str]:
        with self.lock:
            return [ln[:300] for ln in self.tail[-n:]]

    def text(self) -> tuple[bytes, bytes]:
        with self.lock:
            return bytes(self.out), bytes(self.err)


def pump(stream, which: str, live: LiveOutput) -> None:
    """Read one pipe until it closes (a reader thread)."""
    try:
        read = getattr(stream, "read1", None) or stream.read
        while True:
            chunk = read(65536)
            if not chunk:
                return
            live.feed(which, chunk)
    except (OSError, ValueError):
        return


def minutes_text(seconds: float) -> str:
    s = max(0.0, float(seconds))
    if s < 90:
        return f"{int(round(s))} seconds"
    m = int(round(s / 60))
    return f"{m} minute{'s' if m != 1 else ''}"


def supervise(proc, live: LiveOutput, limit: float, *, canceled=lambda: False, status=None,
              repeat_s: float = _rt.COMMAND_REPEAT_SECONDS, status_s: float = _rt.COMMAND_STATUS_SECONDS,
              poll: float = 0.2, tick=None, quiet_s: float | None = None, cycle_s: float | None = None, reason: str = "") -> str:
    """Wait for `proc` to end. Returns "" when it did, else why it must be ended: "canceled", "timeout", "repeat", "cycle" (or "ended" when
    `tick()`, the admin-prompt watch, says so). `status(message)` hears about every `status_s` seconds of waiting."""
    t0 = time.monotonic()
    next_status = t0 + status_s
    while True:
        if proc.poll() is not None:
            return ""
        if tick is not None and tick():
            return "ended"
        if canceled():
            return "canceled"
        now = time.monotonic()
        if now - t0 >= limit:
            return "timeout"
        if live.stale(repeat_s):
            return "repeat"
        if cycle_s is not None and live.cycling(cycle_s):
            return "cycle"
        if quiet_s is not None and live.quiet(quiet_s):
            return "quiet"
        if status is not None and now >= next_status:
            next_status = now + status_s
            last = live.last_lines(1)
            try:
                status(f"A command is still running ({minutes_text(now - t0)}, limit {minutes_text(limit)}{', reason: ' + reason[:120] if reason else ''})"
                       + (f"; last line: {last[0][:160]}" if last else "; no output yet"))
            except Exception:
                pass
        time.sleep(poll)
