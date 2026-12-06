"""End-of-task offers (build 69, package A7, item 77).

A final answer often ends with an offer or a question ("Say the word and I'll prune the 151 originals"). It sat inside a long
answer with no button and no alert. This module finds such an ending with a small rule set (no model call) and gives up to two
short buttons ("Yes, prune the 151 originals", "No, keep them").

  detect(text)   -> None, or {"kind": "offer" | "choice" | "question", "question": str, "buttons": [{"label", "answer"}, ...]}
  mark(summary)  -> True when the run's card was turned into "Finished, needs you" (call it once, right after build_card)
  check_first_line()  the "Check with me first" switch (item 77b): one task, off by default, never saved to disk

Only the LAST sentence of the answer counts (after polite closers such as "Hope this helps!" are taken off). A question that
an answer follows, one in a quote or a code block, and offers to only explain more give nothing."""

from __future__ import annotations

import re
import threading

from . import hooks, runcard

MAX_LABEL = 40
MAX_QUESTION = 200

# ---- reading the end of an answer --------------------------------------------------------------------------------------
_FENCE = re.compile(r"```.*?(?:```|\Z)", re.DOTALL)
_SENT_SPLIT = re.compile(r"(?<=[.!?])[\"')\]*_]*\s+(?=[\"'(\[*_`A-Z0-9-])|\n+")
_MD = re.compile(r"[*_`]+")
_BULLET = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+")

_CLOSERS = re.compile(
    r"^(?:"
    r"(?:i\s+)?hope (?:this|that|it)(?: all)? (?:helps|works|is helpful|makes sense|answers)|hope (?:this|that|it) (?:was )?(?:helpful|useful|clear)"
    r"|(?:please )?(?:feel free to|don't hesitate to|do not hesitate to) (?:ask|reach out|let me know|message)"
    r"|let me know (?:if you (?:have|need|run into|see|get|hit|want any|would like any|'d like any)(?! me to)|how (?:it|that|this) (?:goes|went|works|worked)|what you think|if (?:that|this|it) (?:works|helps|doesn't|does not|is ok|is okay|looks)|if there'?s anything|if anything).*"
    r"|(?:i'?m|i am) (?:always )?(?:here|available)\b.*"
    r"|(?:happy|glad) to help\b.*"
    r"|(?:good luck|enjoy|have fun|cheers|thanks|thank you|take care|best of luck|you'?re welcome)\b.*"
    r"|(?:is there|are there) anything(?: else)?.*"
    r"|anything else(?: you (?:need|want|'d like|would like))?(?: (?:i|me) can (?:help|do)(?: with)?)?.*"
    r"|(?:do you|did you) have any (?:other |more |further |additional )?questions.*"
    r"|(?:does|did|is|was) (?:that|this|it) (?:help|helps|helpful|clear|make sense|answer|work for you|what you (?:wanted|needed|were looking for|had in mind)|ok|okay|right)\b.*"
    r"|(?:is|was) (?:that|this) (?:what you|enough|all|ok|okay)\b.*"
    r"|(?:does|do) (?:that|this|it|everything) (?:make sense|look good|look right|sound right|sound ok|sound okay)\b.*"
    r"|make sense\b.*"
    r"|(?:would|do) you (?:like|want) (?:any )?(?:more|further|additional|another) (?:help|details?|information|info|examples?|explanation|context)\b.*"
    r"|what (?:would you like to do next|else (?:can|could) i (?:help|do)(?: you)?(?: with)?|can i (?:help|do) (?:for you )?(?:with )?(?:next|now|else))\b.*"
    r"|how (?:can|may) i (?:help|assist)\b.*"
    r"|(?:isn'?t|wasn'?t|aren'?t|doesn'?t|don'?t|won'?t) (?:that|it|this|they)\b.*"
    r"|(?:right|ok|okay|yes|no|correct|got it|deal)\s*[?!.]*"
    r")\s*[.!?)\"'*_]*$", re.I)
# "Let me know if you want ..." is an offer, so its closer form must not swallow it: the lookahead above already leaves "want me to".

_INFO_ACTIONS = re.compile(
    r"^(?:explain|elaborate|clarify|go (?:in|into) (?:more )?(?:detail|depth)|go deeper|dig (?:in|into|deeper)|walk (?:you|me)? ?through|"
    r"show (?:you )?(?:more|an example|examples|how)|give (?:you )?(?:more|an example|examples|details|a (?:summary|rundown|breakdown))|"
    r"describe|expand|break (?:it|that|this) down|summari[sz]e|tell you more|say more|provide (?:more|an example|examples|details)|"
    r"look into (?:it|that|this) (?:further|more)|answer (?:any|more))\b", re.I)

# the offer shapes: each captures the action in group "act" (may be empty for "Want me to?")
_ASK_LEAD = (r"(?:want me to|would you like me to|do you want me to|would you like for me to|do you wish me to|do you need me to|"
             r"shall i|should i|can i|may i|could i|is it (?:ok|okay|fine|alright) (?:if|for) (?:me to|i)|(?:ok|okay) (?:if i|for me to)|"
             r"are you (?:ok|okay|happy|fine) (?:with|for) me (?:to|)|ready for me to)")
_Q_OFFER = re.compile(r"^(?:(?:and |so |ok,? |okay,? |now )?(?:" + _ASK_LEAD + r")\b\s*(?P<act>[^?]*?))\s*\?+$", re.I)
_Q_YOU = re.compile(r"^(?:would you like to|do you want to|would you like|do you want|do you wish to|would you prefer to)\s+(?P<act>[^?]*?)\s*\?+$", re.I)
_S_SAYWORD = re.compile(
    r"^(?:(?:just |simply )?(?:say|say the word|say yes|say so|say go|say 'go'|tell me|let me know|give me the word|give me the go[- ]ahead|reply|answer|ping me|nod)"
    r"(?: the word| so| yes| go| 'go'| \"go\"| and i(?:'ll| will| can))?(?:,| and| then)?\s+(?:and |then )?(?:i(?:'ll| will| can| could| would)|we(?:'ll| can| will)) (?P<act>.+?))\s*[.!]*$", re.I)
_S_LETME = re.compile(
    r"^(?:just )?(?:let me know|tell me|say|say so|reply|ask)(?: and i(?:'ll| will| can)| if you(?:'d| would)? (?:like|want|prefer)(?: me to)?| whether you(?:'d| would)? (?:like|want)(?: me to)?)"
    r",?\s+(?P<act>.+?)\s*[.!]*$", re.I)
_S_IFYOU = re.compile(
    r"^(?:if (?:you(?:'d| would)? (?:like|want|prefer|wish)|you say so|you(?:'re| are) (?:ok|okay|happy|fine) with (?:that|it)|you give the (?:word|go[- ]ahead)|that (?:sounds|looks) good)(?: me to)?),?\s*"
    r"(?:then |just )?(?:i(?:'ll| will| can| could| would)|we(?:'ll| can| could)) (?P<act>.+?)\s*[.!]*$", re.I)
_S_TRAIL = re.compile(
    r"^(?:i(?:'ll| will| can| could| would)(?: be happy to| be glad to)?|i'?d be (?:happy|glad) to|happy to|glad to|i(?:'m| am) (?:happy|glad) to) (?P<act>.+?),? "
    r"(?:if you(?:'d| would)? (?:like|want|prefer|wish)(?: me to)?|if you say so|when you(?:'re| are) ready|once you (?:say|confirm|approve|give)[^.!]*|on your (?:word|say[- ]so)|if that(?:'s| is) (?:ok|okay|fine)|if you'?d like that)\s*[.!]*$", re.I)
_S_BARE = re.compile(r"^(?:just )?(?:say|say the word|confirm|approve|say yes|give the word)(?: and (?:i(?:'ll| will| can)|we(?:'ll| can)) (?P<act>.+?))?\s*[.!]*$", re.I)
_Q_CONFIRM = re.compile(r"^(?:sound(?:s)? good|does that sound good|does that work(?: for you)?|ok(?:ay)? to proceed|good to go|shall we|ready to (?:go|proceed|start)|how does that sound|is that ok(?:ay)?|ok(?:ay)?|fine with you)\s*\?+$", re.I)
_Q_WH = re.compile(r"^(?:and |so )?(?:(?:what|which|where|who|whom|when|how|whose|why)\b[^?]*\b(?:you|your|i|we)\b[^?]*"
                   r"|(?:what(?: is|'s| are)|where (?:is|are)|which) (?:the |your )?(?:name|path|location|address|url|email|number|id|password|folder|file|drive|account|one|version)\b[^?]*)\?+$", re.I)
_OPT_TAIL = re.compile(r"\s+(?:for|in|as|on|with|at|from)\s+(?:the|this|that|my|our|now|next)\b.*$", re.I)
_Q_YN = re.compile(r"^(?:did you mean|do you mean|is it|is that|is this|are you|do you|does it|did you|have you|has it|was it|can you|could you|will you|would you|are there|is there|do you have)\b[^?]*\?+$", re.I)
_LET_WHICH = re.compile(r"^(?:just |please )?let me know (?:which|what you(?:'d| would) (?:like|prefer|want)|whether|where|how many|who|when)\b.*$", re.I)
_OR = re.compile(r"\s+or\s+", re.I)
_PROPOSAL = re.compile(r"\b(?:i(?:'ll| will| can| could| would)|the plan|proposal|propose|suggest|recommend|next step|options?)\b", re.I)

_GENERIC_YES = "Yes, go ahead"
_GENERIC_NO = "No, not now"


def _plain(text: str) -> str:
    return " ".join(_MD.sub("", text).split())


def _sentences(par: str) -> list[str]:
    out = []
    for raw in _SENT_SPLIT.split(par):
        s = _BULLET.sub("", raw or "").strip()
        s = _plain(s).strip()
        if s:
            out.append(s)
    return out


def _is_closer(s: str) -> bool:
    return bool(_CLOSERS.match(s.strip().lstrip("-—– ")))


def _final_sentences(text: str) -> tuple[list[str], bool]:
    """The sentences of the last paragraph that has any, with the polite closers taken off the end. The flag is False when the
    answer ends in a code block, a quote or a table: then nothing at the end counts."""
    if not isinstance(text, str) or not text.strip():
        return [], False
    low = text.lower()
    if runcard.CARD_TAG in low:
        text, _ = runcard.split_final(text)
    body = text.rstrip()
    if body.endswith("```"):
        return [], False
    body = _FENCE.sub("\n\n", body)
    paras = [p.strip() for p in re.split(r"\n\s*\n", body) if p.strip()]
    if not paras:
        return [], False
    lines = [ln for ln in paras[-1].splitlines() if ln.strip()]
    if lines and lines[-1].lstrip().startswith((">", "|")):
        return [], False
    sents = _sentences(paras[-1])
    # a closer is taken off the end; a paragraph made only of closers falls back to the one before it
    while sents and _is_closer(sents[-1]):
        sents.pop()
        if not sents and len(paras) > 1:
            paras.pop()
            sents = _sentences(paras[-1])
    return sents, True


# ---- labels ----------------------------------------------------------------------------------------------------------
_YOU_TO_ME = ((re.compile(r"\byourselves?\b", re.I), "myself"), (re.compile(r"\byours\b", re.I), "mine"), (re.compile(r"\byour\b", re.I), "my"),
              (re.compile(r"\bfor you\b", re.I), "for me"), (re.compile(r"\byou\b", re.I), "me"))
_TAIL = re.compile(r"\s*(?:,?\s*(?:if you (?:want|like|'d like|would like)|for you|too|as well|right now|now|then|please))+\s*$", re.I)
_DESTROY = re.compile(r"^(?:delete|prune|remove|erase|clear|discard|trash|purge|clean(?: up| out)?|wipe|drop|get rid of|empty)\b", re.I)
_REPLACE = re.compile(r"^(?:overwrite|replace|rename|move|merge|reset|rewrite|reformat|convert|archive|compress|zip|restart|stop|kill|uninstall|install|update|upgrade|revert|undo)\b", re.I)


_DANGLING = {"the", "a", "an", "old", "of", "in", "on", "at", "to", "from", "and", "or", "for", "with", "my", "our", "all", "that", "this"}


def _cut(text: str, limit: int = MAX_LABEL) -> str:
    text = text.strip(" .,;:!?-")
    if len(text) <= limit:
        return text
    cut = text[:limit]
    if " " in cut:
        cut = cut[:cut.rfind(" ")]
    words = cut.split()
    while len(words) > 1 and words[-1].lower() in _DANGLING:
        words.pop()
    return " ".join(words).rstrip(" .,;:!?-")


def _user_side(act: str) -> str:
    act = _TAIL.sub("", act.strip().rstrip("?.! "))
    for rx, rep in _YOU_TO_ME:
        act = rx.sub(rep, act)
    return act.strip()


def _lower_first(s: str) -> str:
    if len(s) > 1 and s[0].isupper() and not s[1].isupper():
        return s[0].lower() + s[1:]
    return s


def _plural_object(act: str) -> bool:
    words = re.findall(r"[A-Za-z0-9']+", act)
    if not words:
        return False
    if any(w.isdigit() and int(w) > 1 for w in words):
        return True
    head = []  # the object itself: the words up to the first preposition ("remove the originals from the old drive")
    for w in words[1:]:
        if w.lower() in ("from", "in", "on", "at", "to", "of", "with", "into", "for", "by"):
            break
        head.append(w)
    last = (head or words)[-1].lower()
    return last in ("them", "all", "copies", "series") or (last.endswith("s") and not last.endswith(("ss", "us", "is")))


def _no_label(act: str) -> str:
    if _DESTROY.match(act):
        return "No, keep them" if _plural_object(act) else "No, keep it"
    if _REPLACE.match(act):
        return "No, leave them as they are" if _plural_object(act) else "No, leave it as it is"
    return "No, thanks"


def _buttons_for(act: str) -> list[dict]:
    act = _user_side(act)
    act = re.sub(r"^(?:go ahead and|just|also|then|now|proceed to|proceed with|start by|begin by)\s+", "", act, flags=re.I)
    if not act or act.lower() in ("that", "it", "so", "this", "do that", "do it", "do so", "proceed", "continue", "go ahead", "go on"):
        return [{"label": _GENERIC_YES, "answer": _GENERIC_YES + "."}, {"label": _GENERIC_NO, "answer": _GENERIC_NO + "."}]
    yes = "Yes, " + _cut(_lower_first(act), MAX_LABEL - 5)
    no = _no_label(act)
    return [{"label": yes, "answer": yes + "."}, {"label": no, "answer": no + "."}]


def _choice(act: str) -> list[dict] | None:
    """"A or B" -> two buttons named after the options. Three or more options, long ones, or a list give nothing."""
    if "," in act:
        return None
    parts = _OR.split(act.strip().rstrip("?. "))
    if len(parts) != 2:
        return None
    out = []
    for p in parts:
        p = _OPT_TAIL.sub("", _user_side(p)) if len(p.split()) > 1 else _user_side(p)
        p = re.sub(r"^(?:to |just |use |go with |the )", "", p, flags=re.I).strip() if len(p.split()) > 1 else p
        if not p or len(p.split()) > 5:
            return None
        lab = _cut(p[0].upper() + p[1:], MAX_LABEL)
        out.append({"label": lab, "answer": lab + "."})
    if out[0]["label"].lower() == out[1]["label"].lower():
        return None
    return out


# ---- the detector ------------------------------------------------------------------------------------------------------
def _result(kind: str, question: str, buttons: list[dict]) -> dict:
    return {"kind": kind, "question": question[:MAX_QUESTION], "buttons": buttons[:2]}


def detect(text: object) -> dict | None:
    """The offer or question at the end of a final answer, or None. Never raises."""
    try:
        return _detect(text)
    except Exception:  # noqa: BLE001  (a bad answer must never break a run)
        return None


def _detect(text: object) -> dict | None:
    sents, ok = _final_sentences(text if isinstance(text, str) else "")
    if not ok or not sents:
        return None
    last = sents[-1]
    prev = sents[-2] if len(sents) > 1 else ""
    if last[:1] in "\"'“‘" or re.search(r"\?[\"'”’)]+$", last):
        return None  # a quoted question is not asked of the person
    if len(last) > 400:
        return None

    m = _Q_OFFER.match(last) or _Q_YOU.match(last)
    if m:
        act = (m.group("act") or "").strip()
        if _INFO_ACTIONS.match(act):
            return None
        if not act:  # "Want me to?" / "Should I?": the action is in the sentence before
            pm = re.match(r"^(?:i(?:'ll| will| can| could| would)(?: also)?|we (?:can|could)|the next step is to|next,? i (?:can|could)) (?P<act>.+?)[.!]*$", prev, re.I)
            if not pm and not prev:
                return None
            return _result("offer", (prev + " " + last).strip(), _buttons_for(pm.group("act") if pm else ""))
        lead_has_or = re.search(r"\bor\b", act, re.I) and not re.search(r"\b(?:or not|or so)\b", act, re.I)
        ch = _choice(act) if lead_has_or else None
        if ch:
            return _result("choice", last, ch)
        if lead_has_or:
            return _result("question", last, [])
        return _result("offer", last, _buttons_for(act))

    for rx in (_S_SAYWORD, _S_LETME, _S_IFYOU, _S_TRAIL):
        m = rx.match(last)
        if m:
            act = m.group("act").strip()
            if _INFO_ACTIONS.match(act):
                return None
            return _result("offer", last, _buttons_for(act))
    m = _S_BARE.match(last)
    if m and (m.group("act") or prev):
        return _result("offer", (prev + " " + last).strip() if not m.group("act") else last, _buttons_for(m.group("act") or ""))
    if _LET_WHICH.match(last):
        return _result("question", last, [])
    if _Q_CONFIRM.match(last):
        if prev and _PROPOSAL.search(prev) and not _is_closer(prev):
            return _result("offer", (prev + " " + last), _buttons_for(""))
        return None
    if last.endswith("?"):
        if _Q_WH.match(last):
            return _result("question", last, [])
        if _Q_YN.match(last) and re.search(r"\byou(?:r|rs)?\b", last, re.I):
            return _result("question", last, [{"label": "Yes", "answer": "Yes."}, {"label": "No", "answer": "No."}])
    return None


# ---- the run card ----------------------------------------------------------------------------------------------------
def mark(summary: dict) -> bool:
    """Call once per ended run, right after `summary["card"] = build_card(...)` and before the turn is saved and the notice is sent.
    When the final answer ends with an offer or a question, the card becomes "Finished, needs you" with the question as its next
    step, so the chat is marked and the existing "Done, needs you" alert goes out. Returns True when it changed the card."""
    try:
        if not isinstance(summary, dict) or str(summary.get("status", "")) != "done":
            return False
        card = summary.get("card")
        if not isinstance(card, dict) or card.get("state") != "finished":
            return False
        found = detect(summary.get("final"))
        if not found:
            return False
        steps = [s for s in (card.get("next_steps") or []) if isinstance(s, str)]
        line = runcard._clean_line("Your answer is needed: " + found["question"])
        steps.append(line)
        card["next_steps"] = runcard._clean_list(steps)
        card["state"] = "needs_you"
        card["label"] = runcard.LABELS["needs_you"]
        return True
    except Exception:  # noqa: BLE001
        return False


# ---- "Check with me first" (item 77b) ---------------------------------------------------------------------------------
CHECK_FIRST_EXAMPLE = "Should I delete the 151 old logs?"
CHECK_FIRST_LINE = (
    "The person asked you to check with them first. Do the look-only parts of the task first (list, count, read). Do not delete, "
    "overwrite or move anything yet. If a choice like that is left, stop and ask it as the very last sentence of your answer, "
    "for example: " + CHECK_FIRST_EXAMPLE + " Do not ask anywhere else in the answer.")

_lock = threading.Lock()
_armed = False


def check_first() -> bool:
    with _lock:
        return _armed


def set_check_first(on: bool) -> bool:
    """Arm or disarm the switch for the NEXT task. Kept in memory only: off after a restart."""
    global _armed
    with _lock:
        _armed = bool(on)
        return _armed


def check_first_line() -> str:
    return CHECK_FIRST_LINE


def _extra_context(run=None, task=None, **_kw):
    """Hook: the first run that starts after the switch was turned on gets the line, and the switch turns itself off (one task)."""
    global _armed
    with _lock:
        if not _armed:
            return None
        _armed = False
    return CHECK_FIRST_LINE


hooks.register("extra_context", _extra_context)
