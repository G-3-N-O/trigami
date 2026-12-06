"""The warm in-memory index and the matcher for lessons (build 69, package A4, item 90).

One `Matcher` is built per run from the lessons that may be shown (already verified, signature-checked and in scope by the caller).
A lookup then costs set arithmetic on a few hundred candidates, never a scan of every lesson and never a model call:

  * candidates come from the index by PROGRAM (the program that failed or is about to run) and by the words of the ERROR SIGNATURE,
    plus the existing full-text index (lessons_fts) for lessons that name neither;
  * each candidate gets a CONFIDENCE (wisdom_tuning, "the confidence formula"); below the floor of the moment it is dropped;
  * the rest are ordered by relevance band, then by the helped rate (never by how often a lesson was shown), then recency of help and
    software version.

Nothing here writes to the database. Every number lives in wisdom_tuning.py.
"""
from __future__ import annotations

import re
import time

from . import wisdom_tuning as T

_WORD = re.compile(r"[a-z][a-z0-9]{2,}")
_PROG_OK = re.compile(r"^[a-z0-9][a-z0-9._+-]{1,39}$")
_STOP: frozenset | None = None


def _stop() -> frozenset:
    global _STOP
    if _STOP is None:
        from .wisdom_db import STOPWORDS
        _STOP = frozenset(STOPWORDS) | T.GENERIC_TERMS
    return _STOP


def stem(w: str) -> str:
    """A small, fixed stemmer so "installing", "installed" and "installs" meet: no dictionary, no model."""
    n = len(w)
    if n > 5 and w.endswith("ies"):
        return w[:-3] + "y"
    if n > 6 and w.endswith("ing"):
        return w[:-3]
    if n > 5 and w.endswith("ed"):
        return w[:-2]
    if n > 5 and w.endswith("es"):
        return w[:-2]
    if n > 4 and w.endswith("s") and not w.endswith("ss"):
        return w[:-1]
    return w


def words(text: object) -> frozenset:
    """The distinctive words of a text (lowercase, stemmed, no stop words and no words that say nothing about what went wrong)."""
    stop = _stop()
    return frozenset(stem(w) for w in _WORD.findall(str(text or "").lower()) if w not in stop)


def sig_words(sig: str) -> frozenset:
    """The words of a normalized error signature (what signature_of returns)."""
    return words(sig)


def expand(text: object) -> str:
    """The extra search words stored with a lesson when it is SAVED: the lesson's own words plus their synonyms (copy -> robocopy, xcopy ...).
    Plain table lookups, no model; a lookup never computes this. Returns a space-separated string, at most 400 characters."""
    from .wisdom import SYNONYMS
    out: set[str] = set()
    for w in _WORD.findall(str(text or "").lower()):
        out.add(w)
        out.update(SYNONYMS.get(w, ()))
    return " ".join(sorted(out))[:400]


def programs_of(command: object) -> frozenset:
    """The programs a command line really runs (one per `&&`, `;` or `|` step, the way wisdom_learn.command_program sees it): `python -m pip`
    is pip, a path is its executable's name. NOT every word of the line: `ssh -T git@github.com` runs ssh, not git."""
    if not isinstance(command, str) or not command.strip():
        return frozenset()
    try:
        from .wisdom_learn import _NOISE_SEGMENTS, _segment_program, _split_segments
        out = set()
        for seg in _split_segments(command)[:8]:
            p = _segment_program(seg)
            if p and p not in _NOISE_SEGMENTS:
                out.add(p[:40].lower())
        return frozenset(out)
    except Exception:
        return frozenset()


def clean_program(prog: object) -> str:
    """A trigger's program as it can be matched: a real program name, never a flag ("--user") or a path fragment."""
    p = str(prog or "").strip().lower()
    return p if _PROG_OK.match(p) and not p.startswith("-") else ""


_ERR_SIG: dict[tuple, str] = {}  # (lesson id, error text) -> its normalized signature, kept for the process (the text of a lesson rarely changes)


def _error_sig(x: dict) -> str:
    err = x.get("error") or ""
    if not err:
        return ""
    key = (x.get("id"), err)
    got = _ERR_SIG.get(key)
    if got is None:
        from .wisdom import signature_of
        got = signature_of(err)
        if len(_ERR_SIG) > 200_000:
            _ERR_SIG.clear()
        _ERR_SIG[key] = got
    return got


_TERMS_OK: dict[str, tuple[tuple, str]] = {}  # lesson id -> ((text it was made from), the extra words that text gives)


def checked_terms(x: dict) -> str:
    """Build 69 (review L1): the stored extra search words of a lesson are outside its signature, so they are used only when they are exactly
    what the lesson's own text gives (what Wisdom._terms_for makes when it is saved or edited); anything else is ignored ("" is returned and the
    caller makes the words from the text itself). A tampered row cannot make a lesson match a task its text has nothing to do with."""
    stored = str(x.get("terms") or "")
    if not stored:
        return ""
    key = (x.get("problem", x.get("wrong", "")), x.get("fix", x.get("works", "")), x.get("tags", ""), x.get("error", ""))
    lid = str(x.get("id"))
    hit = _TERMS_OK.get(lid)
    if hit is None or hit[0] != key:
        if len(_TERMS_OK) > 200_000:
            _TERMS_OK.clear()
        hit = _TERMS_OK[lid] = (key, expand(" ".join(str(k or "") for k in key)))
    return stored if stored == hit[1] else ""


class Entry:
    """One lesson in the index."""
    __slots__ = ("x", "id", "prog", "tool", "sigs", "kw", "_terms", "_pterms", "_cons", "idx")

    def __init__(self, x: dict, idx: int) -> None:
        self.x = x
        self.id = x["id"]
        self.idx = idx
        t = x.get("trigger_fix") or x.get("trigger") or {}
        if not isinstance(t, dict):
            t = {}
        self.prog = clean_program(t.get("program"))
        self.tool = str(t.get("tool") or "")
        sigs = []
        for s in (t.get("signature"), _error_sig(x)):
            s = str(s or "").strip().lower()
            if len(s) >= 6 and not s.startswith(T.HARNESS_SIG_PREFIX):
                sigs.append((s, sig_words(s)))
        self.sigs = sigs
        kws = t.get("keywords") or ()
        self.kw = tuple(str(k).lower() for k in kws if k) if isinstance(kws, (list, tuple)) else ()
        self._terms: frozenset | None = None
        self._pterms: frozenset | None = None
        self._cons: frozenset | None = None

    @property
    def cons(self) -> frozenset:
        """The concepts of the lesson's own text (what went wrong and what worked): see wisdom_retrieve.concepts_of."""
        if self._cons is None:
            from .wisdom_retrieve import concepts_of
            x = self.x
            self._cons = concepts_of(f"{x.get('problem', x.get('wrong', ''))} {x.get('fix', x.get('works', ''))} {x.get('tags', '')} {x.get('error', '')}")
        return self._cons

    @property
    def terms(self) -> frozenset:
        """Distinctive words of the lesson's problem, fix, error, tags and stored extra words: made on first use (only for candidates)."""
        if self._terms is None:
            x = self.x
            extra = checked_terms(x)
            if not extra:
                extra = expand(f"{x.get('problem', '')} {x.get('fix', '')} {x.get('tags', '')}")
            base = words(f"{x.get('problem', '')} {x.get('fix', '')} {x.get('error', '')} {x.get('tags', '')} {' '.join(self.kw)}")
            self._terms = base | words(extra)
        return self._terms


    @property
    def pterms(self) -> frozenset:
        """The words of what WENT WRONG (the problem, the error and the tags; not the fix): what a short signature is checked against."""
        if self._pterms is None:
            x = self.x
            self._pterms = words(f"{x.get('problem', '')} {x.get('error', '')} {x.get('tags', '')} {' '.join(self.kw)}")
        return self._pterms


class Matcher:
    """The index of one run's lessons (build it again when the lesson table changes)."""

    def __init__(self, cands: list[dict], fam_counts: dict | None = None, now: float | None = None) -> None:
        self.now = time.time() if now is None else now
        self.fam = fam_counts or {}
        self.entries: list[Entry] = []
        self.by_id: dict[str, Entry] = {}
        self.by_prog: dict[str, list[Entry]] = {}
        self.by_tok: dict[str, list[Entry]] = {}
        self.by_con: dict[str, list[Entry]] = {}  # concept -> lessons with no error signature (found by what they say)
        for x in cands:
            if x.get("source") == "builtin":
                continue  # the starter pack is found by Wisdom.match (its triggers are plain keywords)
            e = Entry(x, len(self.entries))
            self.entries.append(e)
            self.by_id[e.id] = e
            if e.prog:
                self.by_prog.setdefault(e.prog, []).append(e)
            for c in e.cons:  # lessons with a signature too: found by family when their own signature does not match (see confidence)
                self.by_con.setdefault(c, []).append(e)
            seen: set[str] = set()
            for _s, toks in e.sigs:
                for tk in toks:
                    if tk not in seen:
                        seen.add(tk)
                        self.by_tok.setdefault(tk, []).append(e)
        n = max(1, len(self.entries))
        self.max_post = min(T.INDEX_MAX_POSTINGS, max(50, int(n * T.INDEX_MAX_POSTINGS_SHARE)))

    def __len__(self) -> int:
        return len(self.entries)

    # -- relevance -------------------------------------------------------------------------------------------------------------
    @staticmethod
    def confidence(e: Entry, *, tool: str, programs: frozenset, err_low: str, sig: str, etok: frozenset, evid: frozenset,
                   use_terms: bool = True, econ: frozenset = frozenset(), quoted: frozenset = frozenset()) -> tuple[float, str, bool]:
        """(confidence 0..1, the kind of match, needs_words) of one lesson for this moment; confidence 0 when it does not fit.

        `evid` is the evidence in words: the words of the REAL ERROR when there is one (the command's own words say nothing about what went
        wrong: "install" is in every pip command), else the words of the command and the task. With `use_terms=False` only what costs no
        text work counts (error signature, program, tool); a lesson whose signature is too short to trust alone then comes back with
        needs_words=True and is looked at again, with its words, by the caller."""
        if T.PROGRAM_MISMATCH:
            if e.tool and tool and e.tool != tool:
                return 0.0, "", False
            if e.prog and e.prog not in programs:
                return 0.0, "", False
        has_error = bool(err_low)
        sig_conf, specific = 0.0, False
        for s, toks in e.sigs:
            exact = (len(s) >= 8 and s in err_low) or bool(sig and (s == sig or (len(s) >= 8 and len(sig) >= 8 and (s in sig or sig in s))))
            if exact:
                # a whole sentence of the lesson's error found word for word in the real error is specific whatever its word count
                sig_conf, specific = T.CONF_SIG_EXACT, len(toks) >= T.SIG_SPECIFIC_TOKENS or (len(s) >= T.SIG_LITERAL_MIN_CHARS and s in err_low)
                break
            if len(toks) >= T.SIG_MIN_TOKENS and etok and len(toks & etok) / len(toks) >= T.SIG_PARTIAL_COVER and T.CONF_SIG_PARTIAL > sig_conf:
                sig_conf, specific = T.CONF_SIG_PARTIAL, len(toks) >= T.SIG_SPECIFIC_TOKENS
        by_family = False
        if has_error and e.sigs and not sig_conf:
            # the lesson says which error it is about, and this is another one; only the same error FAMILY worded differently (another language or
            # tool version) can still find it: a shared concept and enough shared words, and the confidence is capped below an exact match
            if not (use_terms and econ and (e.cons & econ) - T.CONCEPT_CONTEXT and len((e.terms & evid) - T.CONCEPT_RESTATING - ({stem(e.prog)} if e.prog else set())) >= T.CONCEPT_SIG_MIN_OTHER):
                return 0.0, "", False
            by_family = True
        if not use_terms:
            if not sig_conf:
                return 0.0, "", False
            if not specific:
                return sig_conf, "", True  # a short signature ("permission denied") alone is not enough: its words must agree too
            n = 0
        else:
            shared = e.terms & evid
            if e.prog:
                shared = shared - {stem(e.prog)}
            n = len(shared)
            if not sig_conf:  # matching by meaning (W1): shared concepts and quoted names count extra, one concept alone is not enough
                sh = e.cons & econ if econ else frozenset()
                k = len(sh) if sh - T.CONCEPT_CONTEXT else 0  # a concept that only names the shell counts only beside a second one
                n += len(shared & quoted) * (T.QUOTED_WORD_VALUE - 1) + k * T.CONCEPT_WORDS
                if k == 1 and len(shared - T.CONCEPT_RESTATING) < T.CONCEPT_MIN_OTHER:
                    n = len(shared)
            if sig_conf and not specific:  # a short signature: the words of what went wrong (not of the fix, and not the signature's own words) must agree
                own = frozenset().union(*(t for _s, t in e.sigs))
                if len((e.pterms & evid) - own - ({stem(e.prog)} if e.prog else set())) < T.SIG_WEAK_MIN_TERMS:
                    return 0.0, "", False
        prog_hit = bool(e.prog and e.prog in programs)
        if sig_conf:
            conf, kind = sig_conf + min(T.CONF_TERM_BONUS_MAX, T.CONF_TERM_BONUS_PER * n), "the same error"
        elif prog_hit:
            conf, kind = T.CONF_PROGRAM_ONLY_BASE + T.CONF_PER_TERM * n, "the same program and words"
        elif n >= T.MIN_SHARED_TERMS_NO_SIG:
            conf, kind = T.CONF_TEXT_BASE + T.CONF_PER_TERM * n, "the same words"
        else:
            return 0.0, "", False
        if prog_hit:
            conf += T.CONF_PROGRAM
            if sig_conf:
                kind = "the same error and program"
        if e.tool and e.tool == tool:
            conf += T.CONF_TOOL
        if by_family:
            conf = min(conf, T.CONCEPT_SIG_MAX_CONF)
        return round(min(1.0, conf), 4), kind, False

    # -- ranking ---------------------------------------------------------------------------------------------------------------
    def rate_of(self, e: Entry) -> tuple[float, int]:
        """(the ranking rate, judged showings). Under MIN_JUDGED judged showings a lesson is ranked as NEW_LESSON_RATE: no rank down on a
        thin record. Raw times shown is not an input."""
        x = e.x
        h, u = int(x.get("helped") or 0), int(x.get("unhelped") or 0)
        f = self.fam.get(e.id)
        if f and f[0] + f[1] >= T.FAMILY_MIN_JUDGED:
            h, u = f
        judged = h + u
        if judged < T.MIN_JUDGED:
            return T.NEW_LESSON_RATE, judged
        return (h + T.RATE_PRIOR_HELPED) / (judged + T.RATE_PRIOR_JUDGED), judged

    def rank_key(self, e: Entry, conf: float, version_match: bool) -> tuple:
        band = sum(1 for edge in T.BAND_EDGES if conf >= edge)
        rate, _j = self.rate_of(e)
        lh = float(e.x.get("last_helped") or 0)
        recent = 1 if lh and (self.now - lh) <= T.RECENT_HELP_DAYS * 86400 else 0
        return (band, round(rate, 4) + T.RECENT_HELP_BONUS * recent + (T.VERSION_MATCH_BONUS if version_match else 0.0), conf, -e.idx)

    # -- the lookup ------------------------------------------------------------------------------------------------------------
    def find(self, *, tool: str, programs: set, command: str = "", error: str = "", text: str = "", floor: float, fts=None,
             accept=None, version_match=None, limit: int = 8, second_gap: float | None = None) -> list[tuple[float, str, dict]]:
        """The lessons that fit this moment, best first, as (confidence, why, lesson). `programs` are the programs the command runs;
        `error` is the real error text (cut to 1,500 characters here); `fts(terms) -> [lesson id]` is the full-text search; `accept(x)` is the
        caller's scope, platform and "not already shown" test; `version_match(x)` says whether the lesson's software version is the run's.
        A second lesson is returned only when it is nearly as good as the first (`second_gap`, T.SECOND_MAX_GAP) and at least T.SECOND_MIN_CONF."""
        from .wisdom import signature_of
        error = str(error or "")[:1500]
        err_low = error.lower()
        sig = signature_of(error) if error else ""
        programs = frozenset(str(p).lower() for p in programs)
        etok = words(error)
        evid = etok if error.strip() else words(f"{command} {text}")
        from .wisdom_retrieve import concepts_of, quoted_names
        econ = (concepts_of(error, "error") | concepts_of(command, "command")) if error.strip() else (concepts_of(command, "command") | concepts_of(text, "lesson"))
        quoted = words(" ".join(quoted_names(error))) if error.strip() else frozenset()
        cand: dict[str, Entry] = {}
        for p in programs:
            for e in self.by_prog.get(p, ()):
                cand[e.id] = e
        for tk in sorted((t for t in etok if t in self.by_tok and len(self.by_tok[t]) <= self.max_post), key=lambda t: len(self.by_tok[t]))[:T.SIG_TOKENS_USED]:
            for e in self.by_tok[tk]:
                cand[e.id] = e
        scored: list[tuple[float, str, Entry]] = []
        weak: list[tuple[float, Entry]] = []
        kw = dict(tool=tool, programs=programs, err_low=err_low, sig=sig, etok=etok, evid=evid, econ=econ, quoted=quoted)
        # A: lessons with an error signature, found by program and by signature word: no text work per lesson
        for e in cand.values():
            if not e.sigs or (accept is not None and not accept(e.x)):
                continue
            conf, kind, needs = self.confidence(e, use_terms=False, **kw)
            if needs:
                weak.append((conf, e))
            elif conf >= floor:
                scored.append((conf, kind, e))
        # a short signature alone is not trusted: the few best of those are checked against the lesson's words
        weak.sort(key=lambda t: (-t[0], t[1].idx))
        for _c, e in weak[:T.WEAK_EVAL_MAX]:
            conf, kind, _n = self.confidence(e, use_terms=True, **kw)
            if conf >= floor:
                scored.append((conf, kind, e))
        # the few best get their shared-word bonus (a lesson's words are looked at only for lessons that already matched)
        scored.sort(key=lambda t: (-t[0], t[2].idx))
        scored = [(*self.confidence(e, use_terms=True, **kw)[:2], e) if i < T.BONUS_TOP_N else (c, k, e) for i, (c, k, e) in enumerate(scored)]
        done = {e.id for _c, _k, e in scored} | {e.id for _c, e in weak}
        # C: lessons with no signature, found by the concepts they and the failure share (a capped posting list per concept)
        for c in econ:
            post = self.by_con.get(c, ())
            if len(post) > self.max_post:
                continue
            for e in post:
                if e.id in done or (accept is not None and not accept(e.x)):
                    continue
                done.add(e.id)
                conf, kind, _n = self.confidence(e, use_terms=True, **kw)
                if conf >= floor:
                    scored.append((conf, kind, e))
        # B: the full-text index (SQLite FTS5, one query) for lessons that have no signature (typed by the user, or saved without an error
        # line), and, before a command (no error text yet), for every lesson: their words are weighed for the few it returns
        strong = sum(1 for c, _k, _e in scored if c >= T.FTS_SKIP_WHEN_CONF)
        if fts is not None and strong < T.FTS_SKIP_WHEN_COUNT and evid:
            terms = sorted(evid, key=lambda t: (-len(t), t))[:T.FTS_MAX_TERMS]
            for lid in fts(terms):
                e = self.by_id.get(lid)
                if e is None or e.id in done or (accept is not None and not accept(e.x)):
                    continue
                done.add(e.id)
                conf, kind, _n = self.confidence(e, use_terms=True, **kw)
                if conf >= floor:
                    scored.append((conf, kind, e))
        scored = [t for t in scored if t[0] >= floor]
        scored.sort(key=lambda t: self.rank_key(t[2], t[0], bool(version_match and version_match(t[2].x))), reverse=True)
        gap = T.SECOND_MAX_GAP if second_gap is None else second_gap
        out = []
        for c, k, e in scored[:max(0, int(limit))]:
            if out and (c < T.SECOND_MIN_CONF or out[0][0] - c > gap):
                continue  # the best 1 to 2 matches: a second one only when it is nearly as good as the first
            out.append((c, k, e.x))
        return out


def informative(text: object) -> frozenset:
    """The words of a task that say what KIND of job it is (words every task has, such as "one", "folder" or "tell", are left out)."""
    return words(text) - words(" ".join(T.PRELOAD_NOISE))


def is_warning(x: dict) -> bool:
    """A lesson that only warns (its fix starts "never", "do not", "avoid"): procedures come first at the start of a task."""
    fix = str(x.get("works") or x.get("fix") or "").strip().lower()
    return fix.startswith(T.WARNING_LEADS)


def start_fit(wisdom_search_rows: list[tuple[int, dict]], question: str) -> list[tuple[int, dict]]:
    """The strict pre-search over the full-text hits of Wisdom.search (build 69 round 2): a lesson is kept only when it shares PRELOAD_MIN_TERMS
    informative words with the task and PRELOAD_MIN_SHARE of the task's informative words (or PRELOAD_STRONG_TERMS of them, whatever the length),
    and nothing at all for a task with fewer than PRELOAD_TRIVIAL_WORDS words. Procedures come before warnings, then the more shared words."""
    if len(words(question)) < T.PRELOAD_TRIVIAL_WORDS:
        return []
    q = informative(question)
    if not q:
        return []
    noise = words(" ".join(T.PRELOAD_NOISE))
    out = []
    for strength, x in wisdom_search_rows:
        lt = words(f"{x.get('problem', x.get('wrong', ''))} {x.get('fix', x.get('works', ''))} {x.get('error', '')} {x.get('tags', '')}") | words(checked_terms(x))
        shared = len((lt - noise) & q)
        if shared >= T.PRELOAD_MIN_TERMS and (shared >= T.PRELOAD_STRONG_TERMS or shared / len(q) >= T.PRELOAD_MIN_SHARE):
            out.append((shared, strength, x))
    out.sort(key=lambda t: (is_warning(t[2]), -t[0], -t[1]))
    return [(strength, x) for _shared, strength, x in out]
