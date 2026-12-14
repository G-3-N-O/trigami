"""QuantLink sharing client (build 104). COLLECT ONLY in this release: Trigami can send scrubbed lessons to QuantLink; nothing is downloaded.

What is shared: coding and file-task lessons that Wisdom rates worthwhile and that a run learned while it only used file, shell, code and test tools
on this PC. Never: lessons from mail, Teams, SharePoint, OneDrive, web or document runs (any run flagged tainted or that read outside content),
typed, imported or synced lessons, lessons with no known source run, skills, code, memory facts, chats. Every field is scrubbed on this PC
(`quantlink_scrub`) and a lesson that is in doubt is dropped, not sent.

Consent lives in `<home>/quantlink.json` (NOT config.toml, which rejects unknown keys, and never synced between PCs):
    share           "on" | "off" | missing (missing = not decided = never send)
    notice_shown    epoch seconds when the installer page or the first-start line was shown (0 = never; nothing is sent before)
    region_default  "on" | "off": what the region rule gave (UI text only)
    share_since     epoch seconds when sharing was last switched on; only lessons from runs that ENDED after this are ever sent, so switching
                    off and on again never sends a backlog
    install_id / install_key   random anonymous ids (never the license, e-mail or machine id)
    sent / dropped  lesson ids already sent / never to be sent (the queue is derived from Wisdom each time, minus these)

Public API: consent_state, apply_installer_choice, needs_notice, mark_notice_shown, set_share, region_iso2, region_default_for, install_ids,
eligible_lessons, share_pending_sync (review and exact batch delivery), sent, delete_sent. Nothing here raises into a caller that is running a task."""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

from .runlock import exclusive
from urllib.parse import urlparse

ENDPOINT = "https://ulrpkmloqbkagnuvwkzd.supabase.co/functions/v1/quantlink-submit"
STATE_NAME = "quantlink.json"
SENT_LOG = "quantlink_sent.jsonl"
INSTALLER_FILE = "installer-choices.json"

BATCH = 10                 # the server takes at most 10 lessons per request
DAILY_CAP = 40             # this client sends at most 40 a day (the server allows 50 per install)
RETRY_AFTER = 15 * 60      # seconds to wait after a failed or refused request before trying again
TIMEOUT = 15
SOURCES_OK = ("retry", "review", "ladder")   # learned by a run (not typed, hinted, corrected, imported, built in or synced)
KINDS_OK = ("ui", "tui")                       # runs a person started and typed (job, mcp, bot, schedule runs stay home)
FILE_TOOLS = frozenset({"read_file", "write_file", "edit_file"})
# shell is allowed here: a run that called it is tainted (and so never exported) unless EVERY shell call passed the strict clean-run
# check (wisdom_learn.shell_is_clean / call_is_clean), so the tool list alone never decides.
EXPORT_TOOLS = FILE_TOOLS | {"shell", "plan", "decide", "remember", "forget", "save_lesson"}
FINAL_REASONS = ("scrub",)                     # a server rejection that is never retried (its privacy scan); anything else ("shape", "too_big") is tried again, up to MAX_TRIES
MAX_TRIES = 5                                  # ... up to this many times, then the lesson is let go
CHECKED_BY = ("test", "retry")                 # verified_by values that mean a check passed (the user's own OK is not a check)

# EU/EEA, UK and Switzerland (and the EU outermost regions and nearby territories, review L1): sharing starts OFF and needs an active yes. Unknown region is treated the same way.
OFF_REGIONS = frozenset("AT BE BG HR CY CZ DK EE FI FR DE GR HU IE IT LV LT LU MT NL PL PT RO SK SI ES SE IS LI NO GB CH RE GP MQ GF YT MF AX GI JE GG IM".split())

_lock = threading.RLock()
_flight = threading.Lock()          # one sender at a time
_endpoint_override: str = ""
_gen = 0                            # bumped whenever sharing is switched off: a sender that started earlier stops before its next request


# ---- state ------------------------------------------------------------------------------------------------------------------------
def _path(home) -> Path:
    return Path(home) / STATE_NAME


def _load(home) -> dict:
    """Only a new installation can start with empty state. Never overwrite a damaged ledger."""
    try:
        d = json.loads(_path(home).read_text(encoding="utf-8"))
    except FileNotFoundError:
        d = {}
    if not isinstance(d, dict):
        raise ValueError("Invalid sharing history")
    if "install_id" in d or "install_key" in d or d.get("sent") or (Path(home) / SENT_LOG).exists():
        if not (re.fullmatch(r"[0-9a-f]{32}", str(d.get("install_id", ""))) and
                re.fullmatch(r"[0-9a-f]{64}", str(d.get("install_key", "")))):
            raise ValueError("Missing installation information")
    return d


def _save(home, d: dict) -> None:
    p = _path(home)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + f".{os.getpid()}.{threading.get_ident()}.tmp")
    tmp.write_text(json.dumps(d, indent=1, sort_keys=True), encoding="utf-8")
    os.replace(tmp, p)


def _update(home, **kw) -> dict:
    with _lock:
        d = _load(home)
        d.update(kw)
        _save(home, d)
        return d


# ---- region -----------------------------------------------------------------------------------------------------------------------
def region_iso2() -> str:
    """The two-letter country code Windows has for this user (GetUserGeoID + GetGeoInfoW), or "" when it cannot be read."""
    if sys.platform != "win32":
        return ""
    try:
        import ctypes
        k = ctypes.windll.kernel32
        geo = k.GetUserGeoID(16)  # GEOCLASS_NATION
        if geo in (0, -1, 0xFFFFFFFF):
            return ""
        buf = ctypes.create_unicode_buffer(8)
        if not k.GetGeoInfoW(geo, 4, buf, 8, 0):  # GEO_ISO2
            return ""
        return buf.value.strip().upper()
    except Exception:
        return ""


def region_default_for(iso2: object) -> str:
    """"on" or "off": the default for a region. EU/EEA, UK, Switzerland and an unknown region start off."""
    code = str(iso2 or "").strip().upper()
    if len(code) != 2 or not code.isalpha() or code in OFF_REGIONS:
        return "off"
    return "on"


# ---- consent ----------------------------------------------------------------------------------------------------------------------
def consent_state(home) -> dict:
    """A waiting installer file is applied first (so the first-start line never races the app-start hook). {"share": "on"|"off"|"", "decided", "notice_shown", "region_default", "share_since", "can_send"}. can_send is True only when sharing is on
    AND the notice (installer page or first-start line) was shown once."""
    if (Path(home) / INSTALLER_FILE).exists():
        apply_installer_choice(home)
    return _view(home)


def _view(home) -> dict:
    try:
        d = _load(home)
    except (OSError, ValueError):
        d = {}  # read-only display fails closed, writes must still report the problem
    share = d.get("share") if d.get("share") in ("on", "off") else ""
    shown = _num(d.get("notice_shown"))
    return {"share": share, "decided": bool(share), "notice_shown": shown, "region_default": d.get("region_default") if d.get("region_default") in ("on", "off") else "",
            "share_since": _num(d.get("share_since")), "can_send": share == "on" and shown > 0}


def _num(v: object) -> float:
    try:
        f = float(v)  # type: ignore[arg-type]
        return f if f > 0 else 0.0
    except (TypeError, ValueError):
        return 0.0


def needs_notice(home) -> bool:
    """True until the installer page or the first-start line has been shown once (the UI shows the line, then calls mark_notice_shown)."""
    return consent_state(home)["notice_shown"] <= 0


def mark_notice_shown(home) -> dict:
    """The first-start line was shown. Sets the time; when nothing was decided yet, the choice becomes the region default (off for EU/EEA, UK,
    Switzerland and unknown regions; on elsewhere). Returns the consent state."""
    with _lock:
        d = _load(home)
        now = time.time()
        if _num(d.get("notice_shown")) <= 0:
            d["notice_shown"] = now
        if d.get("share") not in ("on", "off"):
            default = region_default_for(region_iso2())
            d["region_default"] = default
            d["share"] = default
            if default == "on":
                d["share_since"] = now
            d["share_how"] = "region"
        _save(home, d)
    return consent_state(home)


def set_share(home, on: bool, how: str = "settings") -> dict:
    """The user's choice (Settings switch, the Off button, the first-start line). Turning it on records the time; only lessons from runs that end
    after it are ever sent. Turning it off stops any sender at once. Counts as having seen the notice."""
    global _gen
    with _lock:
        d = _load(home)
        now = time.time()
        was = d.get("share")
        d["share"] = "on" if on else "off"
        d["share_how"] = str(how)[:20]
        if on and was != "on":
            d["share_since"] = now
        if _num(d.get("notice_shown")) <= 0:
            d["notice_shown"] = now
        if not on:
            _gen += 1
        _save(home, d)
    return consent_state(home)


def apply_installer_choice(home) -> dict | None:
    """Read `<home>/installer-choices.json` once (written by the installer on an interactive install), save the choice and the time the page was
    shown, then rename it to installer-choices.applied.json. Returns the new consent state, or None when there was no usable file."""
    p = Path(home) / INSTALLER_FILE
    try:
        raw = p.read_text(encoding="utf-8-sig")
    except OSError:
        return None
    try:
        doc = json.loads(raw)
    except ValueError:
        doc = None
    try:
        applied = p.with_name("installer-choices.applied.json")
        try:
            os.replace(p, applied)
        except OSError:
            p.unlink()
    except OSError:
        pass
    if not isinstance(doc, dict) or doc.get("quantlink_share") not in ("on", "off"):
        return None
    now = time.time()
    shown = _num(doc.get("shown_at"))
    if shown <= 0 or shown > now + 60:
        shown = now
    region = str(doc.get("region") or "")[:2].upper()
    with _lock:
        d = _load(home)
        decided = d.get("share") in ("on", "off")
        if doc["quantlink_share"] == "on" and decided and _num(d.get("notice_shown")) > 0:
            return _view(home)  # an installer "yes" never overrides a choice already made here; an installer "no" always does (below)
        if doc["quantlink_share"] == "off":
            global _gen
            _gen += 1  # stops a sender that is already running
        d.update(share=doc["quantlink_share"], notice_shown=shown, share_how="installer", region_default=region_default_for(region))
        if doc["quantlink_share"] == "on":
            d["share_since"] = shown
        _save(home, d)
    return _view(home)


def install_ids(home) -> tuple[str, str]:
    """(install_id, install_key): random, made once per home, kept in quantlink.json. Never the license, e-mail or machine id."""
    with _lock:
        d = _load(home)
        if "install_id" not in d:
            d["install_id"] = secrets.token_hex(16)
            d["install_key"] = secrets.token_hex(32)
            _save(home, d)
        return d["install_id"], d["install_key"]


# ---- eligibility ------------------------------------------------------------------------------------------------------------------
def eligible_lessons(home, *, since: float | None = None, exclude=()) -> list[dict]:
    """The Wisdom lessons that may be shared (before scrubbing), oldest first. The exact rule: verified and signed; learned by a run (source in
    SOURCES_OK, never typed, edited, imported, packed or synced; origin MAC valid); helped at least once OR a test or retry check passed; global
    scope; the source run is KNOWN, started by a person (ui/tui), not tainted, read no outside content, and used only file, shell, code and test
    tools; and it ended after sharing was switched on. Anything unsure is left out. The rule itself is `select_eligible` (shared with the
    seed-export tool, so the two cannot drift apart)."""
    from . import wisdom as W
    w = W.Wisdom(home)
    if since is None:
        since = consent_state(home)["share_since"]
    with w._conn() as c:
        return select_eligible(c, since=since, exclude=exclude, signatures=lambda x: W.is_verified(x) and w.origin_ok(x))


def select_eligible(c, *, since: float = 0, signatures=None, exclude=()) -> list[dict]:
    """The one eligibility rule, on an open connection to a Wisdom database (rows readable by name). `signatures(lesson)` is the HMAC
    check (approval signature and origin record): the app always passes it. Only the seed-export tool may pass None, to read a copy of a
    database whose key lives in another account (a person reviews every lesson there). Older runs without complete evidence stay local."""
    from . import wisdom as W
    out: list[dict] = []
    cols = {r[1] for r in c.execute("PRAGMA table_info(lessons)")}
    rcols = {r[1] for r in c.execute("PRAGMA table_info(runs)")}
    if "origin_run" not in cols or not {"tainted", "ext_read", "started", "ended", "tools", "evidence_complete"} <= rcols:
        return []
    extra = ""
    if "pack_id" in cols:
        extra += " AND l.pack_id=''"
    if "untrusted" in cols:
        extra += " AND l.untrusted=0"
    if "flag" in cols:
        extra += " AND l.flag=''"
    # Exclude prior deliveries before loading text or checking signatures. One JSON
    # parameter avoids the SQLite host parameter limit for long-lived installations.
    params = (*SOURCES_OK, *KINDS_OK, float(since or 0))
    if exclude:
        extra += " AND l.id NOT IN (SELECT value FROM json_each(?))"
        params += (json.dumps(list(exclude)),)
    marks = ",".join("?" * len(SOURCES_OK))
    kmarks = ",".join("?" * len(KINDS_OK))
    rows = c.execute(
        f"SELECT l.*, r.tools AS _tools, r.ended AS _ended FROM lessons l JOIN runs r ON r.run_id=l.origin_run "
        f"WHERE l.status='verified' AND l.user_edited=0 AND l.scope='global' AND l.origin_run!='' AND l.source IN ({marks}) "
        f"AND l.origin_kind IN ({kmarks}) AND r.tainted=0 AND r.ext_read=0 AND r.evidence_complete=1 "
        f"AND r.started>? AND r.ended>=r.started AND r.tools!=''{extra} ORDER BY l.created, l.id",
        params)
    for r in rows:
        x = W._to_dict(r)
        tools = set(str(x.get("_tools") or "").split(","))
        if tools.isdisjoint(FILE_TOOLS | {"shell"}) or not tools <= EXPORT_TOOLS:
            continue  # nothing but bookkeeping, or a tool that never leaves this PC; an unclean shell call tainted the run already
        if (x.get("trigger") or {}).get("help"):
            continue  # made with help from the web or a fallback model: not this PC's own work
        if int(x.get("helped") or 0) < 1 and str(x.get("verified_by") or "") not in CHECKED_BY:
            continue
        if signatures is not None:
            try:
                if not signatures(x):
                    continue
            except Exception:
                continue
        out.append(x)
    return out


# ---- network ----------------------------------------------------------------------------------------------------------------------
def use_endpoint(url: str = "") -> None:
    """Tests only: send to a loopback URL (http://127.0.0.1:port/...). Anything else is refused; "" restores the real address."""
    global _endpoint_override
    if url:
        u = urlparse(url)
        if u.scheme not in ("http", "https") or u.hostname not in ("127.0.0.1", "localhost", "::1"):
            raise ValueError("only a loopback address may replace the QuantLink endpoint")
    _endpoint_override = url


def _endpoint() -> str:
    return _endpoint_override or ENDPOINT


def _client_version() -> str:
    try:
        from . import __version__, brand
        return f"{__version__}+{brand.BUILD}"
    except Exception:
        return "2.0.0"


def _post(payload: dict, endpoint: str | None = None) -> tuple[int, dict]:
    """POST JSON; returns (status, reply dict). Raises OSError-like errors for a network failure. HTTPS only (loopback test URLs aside)."""
    url = endpoint or _endpoint()
    u = urlparse(url)
    if not (u.scheme == "https" or (u.scheme == "http" and u.hostname in ("127.0.0.1", "localhost", "::1"))):
        raise OSError("QuantLink needs an https address")
    req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"), method="POST",
                                 headers={"Content-Type": "application/json", "User-Agent": "Trigami-QuantLink"})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:  # noqa: S310 (https or loopback, checked above)
            status, body = resp.status, resp.read(1_000_000)
    except urllib.error.HTTPError as e:
        status, body = e.code, e.read(100_000)
    try:
        doc = json.loads(body.decode("utf-8", "replace") or "{}")
    except ValueError:
        doc = {}
    return status, doc if isinstance(doc, dict) else {}


def _client_id(install_id: str, lesson_id: str) -> str:
    return hashlib.sha256(f"{install_id}:{lesson_id}".encode()).hexdigest()[:20]


# ---- sending ----------------------------------------------------------------------------------------------------------------------
def share_pending_sync(home, *, endpoint: str | None = None, post=None, now: float | None = None, names=None,
                       approval: str = '', selected: list | None = None) -> dict:
    """Preview by default. An explicit approval must match the exact current batch before delivery. Returns
    {"sent": n, "dropped": n, "skipped": reason|""}. Consent is checked again right before the request; switching sharing off stops it."""
    busy = {"sent": 0, "dropped": 0, "skipped": "busy"}
    if not _flight.acquire(blocking=False):
        return busy
    try:
        with exclusive(Path(home) / "quantlink-delivery.lock", timeout=0):
            return _send_once(home, endpoint=endpoint, post=post, now=now, names=names, approval=approval, selected=selected)
    except (OSError, ValueError):
        return busy
    finally:
        _flight.release()


def _send_once(home, *, endpoint, post, now, names, approval, selected):
    post = post or (lambda payload: _post(payload, endpoint))
    res = {"sent": 0, "dropped": 0, "skipped": ""}
    gen = _gen
    try:
        t = time.time() if now is None else now
        consent = consent_state(home)
        if not consent["can_send"]:
            res["skipped"] = "off"
            return res
        d = _load(home)
        if t < _num(d.get("next_try")):
            res["skipped"] = "waiting"
            return res
        day = time.strftime("%Y-%m-%d", time.gmtime(t))
        used = int(d.get("day_count", 0)) if d.get("day") == day else 0
        room = min(BATCH, DAILY_CAP - used)
        if room <= 0:
            res["skipped"] = "daily limit"
            return res
        done = set(d.get("sent") or []) | set((d.get("dropped") or {}).keys())
        todo = eligible_lessons(home, exclude=done)
        if not todo:
            res["skipped"] = "nothing queued"
            return res
        from .quantlink_scrub import known_names, scrub_lesson
        try:
            nm = known_names(home, strict=True) if names is None else names
        except Exception:
            res["skipped"] = "names"  # cannot tell what to hide: send nothing
            return res
        iid, ikey = install_ids(home)
        batch: list[tuple[dict, dict]] = []
        dropped: dict[str, str] = {}
        for x in todo:
            if len(batch) >= room:
                break
            clean, why = scrub_lesson(x, nm)
            if clean is None:
                dropped[x["id"]] = why[:80]
                continue
            clean["client_id"] = _client_id(iid, x["id"])
            batch.append((x, clean))
        if dropped:
            res["filtered"] = len(dropped)
            with _lock:
                d2 = _load(home)
                dr = dict(d2.get("dropped") or {})
                dr.update(dropped)
                d2["dropped"] = dr
                _save(home, d2)
            res["dropped"] = len(dropped)
        if not batch:
            return res
        # the last look: consent and the off switch, right before anything leaves this PC
        if gen != _gen or consent_state(home) != consent:
            res["skipped"] = "off"
            return res
        # The browser gets only scrubbed fields and a digest, never the install secret.
        # Recompute the entire batch locally instead of accepting lesson text from a request.
        preview = [clean for _, clean in batch]
        encoded = json.dumps([consent["share_since"], iid, preview], sort_keys=True, separators=(",", ":"))
        digest = hashlib.sha256(encoded.encode("utf-8")).hexdigest()
        if not approval:
            return {**res, "preview": preview, "digest": digest}
        if (not isinstance(approval, str) or approval != digest or not isinstance(selected, list)
                or any(type(i) is not int or not 0 <= i < len(batch) for i in selected)):
            return {**res, "skipped": "review changed"}
        keep = set(selected)
        private = {x["id"]: "kept private" for i, (x, _) in enumerate(batch) if i not in keep}
        if private:
            with _lock:
                state = _load(home)
                state.setdefault("dropped", {}).update(private)
                _save(home, state)
            res["dropped"] += len(private)
            res["private"] = len(private)
        batch = [item for i, item in enumerate(batch) if i in keep]
        if not batch:
            return res
        if gen != _gen or consent_state(home) != consent:
            return {**res, "skipped": "off"}
        payload = {"action": "submit", "install_id": iid, "install_key": ikey, "client": _client_version(), "lessons": [c for _x, c in batch]}
        try:
            status, reply = post(payload)
        except Exception:
            _update(home, next_try=t + RETRY_AFTER)
            res["skipped"] = "network"
            return res
        if status != 200:
            wait = reply.get("retry_after") if isinstance(reply.get("retry_after"), (int, float)) else RETRY_AFTER
            _update(home, next_try=t + max(60, min(float(wait), 86400)))
            res["skipped"] = f"server {status}"
            return res
        # Only unambiguous per-lesson acknowledgments count as delivered.
        accepted_rows = reply.get("accepted")
        rejected_rows = reply.get("rejected")
        accepted = {a for a in accepted_rows if isinstance(a, str)} if isinstance(accepted_rows, list) else set()
        rejected = {str(r.get("client_id")): str(r.get("reason") or "")[:40] for r in (rejected_rows if isinstance(rejected_rows, list) else []) if isinstance(r, dict)}
        sent_ids, log = [], []
        dropped2: dict[str, str] = {}
        tries = dict(_load(home).get("tries") or {})
        retry = False
        for x, c in batch:
            cid = c["client_id"]
            if (cid in accepted) == (cid in rejected):
                res["unconfirmed"] = res.get("unconfirmed", 0) + 1
                retry = True
            elif cid in accepted:
                sent_ids.append(x["id"])
                log.append({"at": t, "client_id": cid, **{k: c[k] for k in ("problem", "fix", "error", "tags", "software", "version", "model_family", "kind")}})
            elif cid in rejected:
                res["rejected"] = res.get("rejected", 0) + 1
                if rejected[cid] in FINAL_REASONS:  # the server's own privacy scan or size rule: this text will never pass
                    dropped2[x["id"]] = "server: " + rejected[cid]
                else:  # a shape problem is a bug on one side, not a verdict on the lesson: try again later, with a cap
                    n = int(tries.get(x["id"], 0)) + 1
                    if n >= MAX_TRIES:
                        dropped2[x["id"]] = "server: " + rejected[cid]
                    else:
                        tries[x["id"]] = n
                        retry = True
        if log:
            with open(Path(home) / SENT_LOG, "a", encoding="utf-8") as f:
                for line in log:
                    f.write(json.dumps(line, ensure_ascii=True, sort_keys=True) + "\n")
        with _lock:
            d3 = _load(home)
            d3["sent"] = sorted(set(d3.get("sent") or []) | set(sent_ids))
            dr = dict(d3.get("dropped") or {})
            dr.update(dropped2)
            d3["dropped"] = dr
            d3["tries"] = {k: v for k, v in tries.items() if k not in dr and k not in d3["sent"]}
            d3["day"], d3["day_count"] = day, used + len(sent_ids)
            d3["next_try"] = t + RETRY_AFTER if retry else 0
            _save(home, d3)
        res["sent"] = len(sent_ids)
        res["dropped"] += len(dropped2)
        return res
    except Exception:
        res["skipped"] = "error"
        return res


# ---- what was sent, and deleting it ------------------------------------------------------------------------------------------------
def sent(home) -> list[dict]:
    """Exactly what was sent, newest first: the scrubbed fields and the time. This is the "What was sent" list in Settings."""
    out = []
    try:
        for line in (Path(home) / SENT_LOG).read_text(encoding="utf-8").splitlines():
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if isinstance(row, dict):
                out.append(row)
    except OSError:
        pass
    return out[::-1]


def delete_sent(home, *, endpoint: str | None = None, post=None) -> dict:
    """Serialize deletion with the sender, including the receipt write."""
    try:
        with _flight, exclusive(Path(home) / "quantlink-delivery.lock", timeout=TIMEOUT + 2):
            return _delete_sent(home, endpoint=endpoint, post=post)
    except (OSError, ValueError):
        return {"ok": False, "deleted": 0, "error": "Unable to lock sharing history. Please retry deletion."}


def _delete_sent(home, *, endpoint: str | None = None, post=None) -> dict:
    """Ask QuantLink to delete everything this install sent ("Delete what I sent"). On success the local log is cleared too (the ids stay
    marked as sent, so nothing is sent twice). Returns {"ok": bool, "deleted": n, "error": ""}."""
    post = post or (lambda payload: _post(payload, endpoint))
    try:
        d = _load(home)
    except (OSError, ValueError):
        return {"ok": False, "deleted": 0, "error": "Sharing history is missing or unreadable. Deletion could not be confirmed."}
    if "install_id" not in d:
        if d.get("share") == "on":
            _update(home, share_since=time.time())
        return {"ok": True, "deleted": 0, "error": ""}
    try:
        status, reply = post({"action": "delete", "install_id": d["install_id"], "install_key": d["install_key"]})
    except Exception:
        return {"ok": False, "deleted": 0, "error": "Could not reach QuantLink. Try again later."}
    if status != 200:
        return {"ok": False, "deleted": 0, "error": "QuantLink could not delete it right now. Try again later."}
    n = reply.get("deleted") if isinstance(reply, dict) else None
    if type(n) is not int or n < 0:
        return {"ok": False, "deleted": 0, "error": "QuantLink did not confirm deletion."}
    try:
        with _lock:
            state = _load(home)
            if state.get("install_id") != d["install_id"] or state.get("install_key") != d["install_key"]:
                raise ValueError("Installation changed during deletion")
            if state.get("share") == "on":
                _update(home, share_since=time.time())
            (Path(home) / SENT_LOG).unlink(missing_ok=True)
    except (OSError, ValueError):
        return {"ok": False, "deleted": n, "error": "Deleted on QuantLink, but local cleanup failed. Retry deletion."}
    return {"ok": True, "deleted": n, "error": ""}
