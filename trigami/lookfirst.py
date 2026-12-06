"""Look first, then build; check live before finishing (build 44).

Two small helpers around real web services:

1. Look first. `detect(task)` finds the real sites and services a task names (an address, a bare domain, "use my account
   on X", "X's API", "scrape X", "from X public data"). When it finds one, the hook adds ONE short note to the end of the
   first user message before the first request: check the real site read-only first (is the data public, is a login
   really needed, what do real responses look like), prefer public endpoints, ask for a login only when truly required.
   The note is part of the first message, so the prefix cache is untouched. It names only tools the run really has.
   Browsing needs no new card: when the browse level is off, the first `browse` call already opens the existing locked
   "allow browsing for this session (look only)?" card (policy `browse.ask`); a decline leaves fetch_url / web_search.
   Braveheart runs browse at the Full level, so nothing asks; a hands-off run (job, worker) is told to use fetch_url
   and web_search and never meets that card.

2. Live check. Files the run wrote are scanned for the external services the delivered code calls. Just before the run
   finishes, one card offers up to three read-only GET requests (one per service host) so the result is verified live.
   Only the harness makes the request (`fetch_url`, GET by construction); the delivered script is never run for this.
   Braveheart auto-allows exactly that GET. Without Braveheart a card asks (or the web policy's own card does when web
   access is set to ask). The outcome goes to `agent.note_live_check(state, services)`: done | skipped | failed |
   not_possible. A live fact is a successful real request to the service host during the run, however it was made.

Nothing here can allow, deny or confirm a call the policy has not already decided, and nothing posts, buys or logs in.
"""

from __future__ import annotations

import ipaddress
import re
from urllib.parse import urlsplit

from .policy import CONFIRM, DENY, Decision
from .track import Hook, HookResult, ModelCallCtx, SUMMARY_LABEL

NOTE_MARK = "Harness note (look first):"
MAX_NAMES = 4
MAX_LIVE_HOSTS = 3  # one card, at most this many read-only GETs

# Top-level domains a task is likely to mean as a website. A short list on purpose: ".py", ".md", ".sh", ".rs", ".zip",
# ".exe" are real TLDs too, and a file name must never look like a site.
WEB_TLDS = frozenset(
    "com org net io ai dev app co gov edu us uk de fr nl ca au eu info me tv xyz finance news tech cloud".split())
FILE_EXTS = frozenset(
    "py md toml json txt cfg ini yml yaml js ts sh ps1 bat cmd go rs rb php java cs c cpp h swift kt html css csv log lock "
    "exe dll zip xml sql".split())

_NAME_STOP = frozenset(
    "the a an it this that these those python java javascript typescript json csv html css xml sql yaml toml markdown "
    "readme windows linux mac macos android ios unix bash powershell git github-less unit tests test pytest unittest "
    "january february march april may june july august september october november december monday tuesday wednesday "
    "thursday friday saturday sunday i we you my our your english tkinter pandas numpy flask django sqlite".split())
_LEAD_WORDS = frozenset("use using get fetch scrape scraping crawl read build write make create download pull show list "
                        "find check call open visit query parse print from via the my our your".split())
# Domains that show up in code as documentation or namespace text, not as a service the code talks to.
_NOISE_HOSTS = frozenset(
    "w3.org www.w3.org schema.org json-schema.org purl.org python.org docs.python.org pypi.org readthedocs.io stackoverflow.com "
    "wikipedia.org en.wikipedia.org mozilla.org developer.mozilla.org apache.org opensource.org gnu.org creativecommons.org "
    "github.com example.com example.org example.net www.example.com www.example.org xmlns.com".split())
_PRIVATE_SUFFIXES = (".local", ".localdomain", ".internal", ".lan", ".home", ".test", ".example", ".invalid", ".localhost",
                     ".corp", ".intranet")

_URL = re.compile(r"""https?://[^\s<>"'`)\]}]+""", re.I)
_DOMAIN = re.compile(r"(?<![\w./\\@:-])((?:[a-z0-9][a-z0-9-]*\.)+([a-z]{2,24}))(?![\w@-])(?!\.[a-z0-9])", re.I)
_NAME = r"([A-Z][A-Za-z0-9]{2,}(?:\.[a-z]{2,6})?(?: [A-Z][A-Za-z0-9]{2,})?)"
_ACCOUNT = re.compile(r"(?i:\b(?:my|our|your)\s+(?:\w+\s+)?(?:account|login|profile)\s+(?:on|at|with|in|for))\s+" + _NAME)
_POSS = r"(?:'s|’s|'|’)"  # X's, X' (a name that ends in s)
_POSSESSIVE = re.compile(_NAME + _POSS + r"\s+(?i:(?:public|official|free|open|rest|web|json|trending|live)\s+)*"
                         r"(?i:api|data|feed|endpoint|site|website|service)\b")
_SCRAPE = re.compile(r"(?i:\b(?:scrape|scraping|crawl|crawling))\s+(?i:(?:the|data from|pages from)\s+)?" + _NAME)
_FROM_DATA = re.compile(r"(?i:\b(?:from|via|using|through))\s+" + _NAME + _POSS + r"?\s+(?i:(?:public|official|free|open|live|real-time|"
                        r"trending|json|rest|web|api)\s+)+(?i:data|api|feed|endpoint|site|service)\b")
_PHRASES = (_ACCOUNT, _POSSESSIVE, _SCRAPE, _FROM_DATA)


def _private_host(host: str) -> bool:
    host = host.strip("[]").lower().rstrip(".")
    if not host or host == "localhost" or host.endswith(_PRIVATE_SUFFIXES) or "." not in host and ":" not in host:
        return True
    try:
        addr = ipaddress.ip_address(host)
    except ValueError:
        return False
    return not addr.is_global


def _is_file_name(token: str) -> bool:
    return token.rsplit(".", 1)[-1].lower() in FILE_EXTS


def detect(task: str) -> list[str]:
    """The real sites and services a task names, in order, at most MAX_NAMES: a host (api.example.org) for an address or a
    domain, or the name as written (Stocktwits) for a phrase. File names (calc.py, README.md, config.toml), localhost and
    private or local addresses are never reported. [] means: nothing to look at first."""
    text = task if isinstance(task, str) else ""
    found: list[str] = []

    def add(name: str) -> None:
        n = name.strip().rstrip(".,;:!?").lower()
        if n and n not in found:
            found.append(n)

    for m in _URL.finditer(text):
        raw = m.group(0).rstrip(".,;:!?")
        host = (urlsplit(raw).hostname or "") if raw else ""
        if host and not _private_host(host) and not host.startswith(("example.", "www.example.")):
            add(host)
    scrubbed = _URL.sub(" ", text)
    for m in _DOMAIN.finditer(scrubbed):
        dom, tld = m.group(1), m.group(2).lower()
        if tld not in WEB_TLDS or _is_file_name(dom) or _private_host(dom) or dom.lower().startswith(("example.", "www.example.")):
            continue
        if re.fullmatch(r"(?:[a-z]\.)+[a-z]+", dom, re.I) and len(dom) <= 5:
            continue  # "e.g.", "i.e." style abbreviations
        add(dom)
    for rx in _PHRASES:
        for m in rx.finditer(scrubbed):
            name = m.group(1)
            while " " in name and name.split(" ", 1)[0].lower() in _LEAD_WORDS:  # "Use GitHub" at the start of a sentence
                name = name.split(" ", 1)[1]
            if name.lower() not in _NAME_STOP and not _is_file_name(name):
                add(name)
    return found[:MAX_NAMES]


# ---- the note ---------------------------------------------------------------------------------------------------------

def look_tools(specs, level: str, can_ask: bool) -> tuple[bool, list[str]]:
    """(browse is usable or will ask once, the plain lookup tools this run has). `level` is the policy's browse level now."""
    names = [n for n in ("fetch_url", "web_search") if n in specs]
    browse = "browse" in specs and (level in ("look", "full") or (level == "off" and can_ask))
    return browse, names


def build_note(names: list[str], browse: bool, plain: list[str]) -> str:
    """The short note (about 70 words), or "" when the run has no tool to look with."""
    if not names or not (browse or plain):
        return ""
    if browse and plain:
        how = f"Look with the browse tool at Look level (read only: open, read, scroll; no clicking or forms), or with {' / '.join(plain)}."
    elif browse:
        how = "Look with the browse tool at Look level (read only: open, read, scroll; no clicking or forms)."
    else:
        how = f"Browsing is off, so look with {' / '.join(plain)}."
    return (f"{NOTE_MARK} this task is about a real service ({', '.join(names)}). Before you write code for it, check the real "
            f"site read-only: is the data public, is a login really needed, and what do the real responses look like? {how} "
            "Prefer public endpoints. Ask the user for a login only if you find it is truly required.")


def add_note(content: str, note: str) -> str:
    """The first user message with `note` after the task text (before an untrusted resume summary, never inside it)."""
    if not note or NOTE_MARK in content:
        return content
    head, sep, tail = content.partition("\n\n" + SUMMARY_LABEL)
    return f"{head.rstrip()}\n\n{note}{sep}{tail}"


def task_part(content: str) -> str:
    """The user's own words in a first message: everything before the untrusted resume summary, without our note."""
    head = content.partition("\n\n" + SUMMARY_LABEL)[0]
    head = head.split("\n\n[Wisdom, advice only]")[0]  # build 64: the lessons the question found are ours, not the user's words
    return head.split("\n\n" + NOTE_MARK)[0]


# ---- the code a run delivered -----------------------------------------------------------------------------------------

CODE_SUFFIXES = (".py", ".js", ".mjs", ".ts", ".ps1", ".sh", ".rb", ".php", ".go", ".rs", ".java", ".cs", ".kt", ".swift", ".html")
_COMMENT_LEAD = ("#", "//", "*", "/*", "<!--", "--", "'''", '"""')
_RISKY_PATH = re.compile(r"(?i)(?<![a-z0-9])(?:logout|signout|sign\-out|delete|remove|destroy|buy|order|checkout|pay|purchase|send|post|unsubscribe|confirm|subscribe|cancel|revoke|reset|vote|like|follow|submit|webhook|callback|oauth|clear|kill|run|trigger|update|set|create|add|enable|disable|login|execute|start|stop|restart|write|put|edit|insert|import|upload|publish|invite|approve|reject|transfer|withdraw|deposit|trade|action|exec)(?:s|es|d|ed|ing)?(?![a-z0-9])")  # whole words: "assets" and "output" pass\n_SECRET_QUERY = re.compile(r"(?i)key|token|secret|sig|auth|pass|session|cookie|signature|credential")
_PLACEHOLDER = re.compile(r"[{}<>$%\\^|`\[\]]|YOUR_|XXXX|\.\.\.")


def _is_test_file(path: str) -> bool:
    p = path.replace("\\", "/").lower()
    name = p.rsplit("/", 1)[-1]
    return name.startswith("test_") or name.endswith(("_test.py", ".test.js", ".spec.js", ".test.ts", ".spec.ts")) or "/tests/" in "/" + p


def scan_services(files: dict[str, str]) -> dict[str, list[str]]:
    """{host: [urls]} for the external services the delivered code names. Code files only (a README link is not a call),
    never a test file, never a URL on a comment line, never localhost, a private address or a documentation host."""
    out: dict[str, list[str]] = {}
    for path, text in files.items():
        if not str(path).lower().endswith(CODE_SUFFIXES) or _is_test_file(str(path)) or not isinstance(text, str):
            continue
        for line in text.splitlines():
            if line.lstrip().startswith(_COMMENT_LEAD):
                continue
            for m in _URL.finditer(line):
                url = m.group(0).rstrip(".,;:!?")
                try:
                    host = (urlsplit(url).hostname or "").lower().rstrip(".")
                except ValueError:
                    continue
                if not host or _private_host(host) or host in _NOISE_HOSTS or host.endswith((".w3.org", ".example.com")):
                    continue
                urls = out.setdefault(host, [])
                if url not in urls:
                    urls.append(url)
    return out


def safe_get_url(host: str, urls: list[str]) -> str:
    """The one address the harness may GET for a host: the code's own address when it is concrete (no placeholders) and
    plainly a read (no logout, delete, buy, send ... in the path; a query with a key or token is dropped), else the site's
    front address. Only https or http, never a user name or password."""
    for u in urls:
        try:
            p = urlsplit(u)
        except ValueError:
            continue
        if p.scheme.lower() not in ("http", "https") or p.username or p.password or _PLACEHOLDER.search(u):
            continue
        if _RISKY_PATH.search(p.path):
            continue
        base = f"{p.scheme.lower()}://{p.netloc}{p.path}"
        return base  # no query string: a query can carry an action word or a secret
    scheme = "https"
    if urls:
        try:
            scheme = "http" if urlsplit(urls[0]).scheme.lower() == "http" else "https"
        except ValueError:
            pass
    return f"{scheme}://{host}/"


def _http_status(text: str) -> int:
    m = re.match(r"HTTP (\d{3})", text or "")
    return int(m.group(1)) if m else 0


def _host_of(url: object) -> str:
    try:
        return (urlsplit(str(url)).hostname or "").lower().rstrip(".")
    except ValueError:
        return ""


# ---- a named file or folder that is not there (build 69, item 87) ----------------------------------------------------------
_WANTED_FILE = re.compile(r"(?<![\w./\\-])([\w.-]+\.(?:" + "|".join(sorted(FILE_EXTS)) + r"))(?![\w-])", re.I)
_WANTED_FOLDER = re.compile(r"\b(?:in|from|inside|under|of)?\s*(?:the\s+)?`?([A-Za-z][\w.-]{2,})`?\s+(?:folder|directory)\b", re.I)
_MISSING = re.compile(r"not found|no such file|does not exist|cannot find|could not find|no matches|nothing found|\(empty\)|"
                      r"is empty|0 results|no files", re.I)
LOOK_TOOLS = frozenset({"read_file", "list_files", "list_dir", "search_files", "grep", "glob", "shell"})
_FOLDER_STOP = frozenset({"the", "this", "that", "project", "same", "new", "old", "my", "your", "a", "an", "output", "target"})
MISS_LIMIT = 2


def wanted_names(task: str) -> list[str]:
    """File and folder names the task itself gives ("API_NOTES.txt", "the WebService folder"), lowercase, at most 6."""
    text = task if isinstance(task, str) else ""
    out: list[str] = []
    for m in _WANTED_FILE.finditer(_URL.sub(" ", text)):
        n = m.group(1).lower()
        made = re.search(r"\b(?:write|writes|create|make|build|generate|save|produce|output|add|new|called|named)\b[^.\n]{0,40}" + re.escape(m.group(1)),
                         text, re.I)  # a file the task asks for is not expected to exist yet
        if n not in out and not made:
            out.append(n)
    for m in _WANTED_FOLDER.finditer(text):
        n = m.group(1).lower()
        if n not in _FOLDER_STOP and n not in out:
            out.append(n)
    return out[:6]


def not_found_note(name: str, checked: list[str]) -> str:
    paths = "; ".join(checked[:4])
    return (f"Harness note: `{name}` was not found after {len(checked)} looks (checked: {paths}). Say so now in your answer: "
            "name these paths and ask the user where it is. Do not keep searching, and a search of a whole drive is a last resort.")


class LookFirstHook(Hook):
    """Adds the look-first note, remembers what the run looked at and wrote, and does the live check at the end.

    `executor` and `policy` are the run's own. `can_ask` is False for a hands-off run (a job, a worker): it never meets
    a new card (the live check then runs only when Braveheart allows it and is recorded as skipped otherwise).
    `report(state, services)` is set by make_agent to the agent's `note_live_check`."""

    def __init__(self, executor, policy, toolbox, *, can_ask: bool = True, report=None):
        self.executor, self.policy, self.toolbox = executor, policy, toolbox
        self.can_ask = can_ask
        self.report = report
        self.names: list[str] = []
        self.note_added = False
        self._reset()

    def _reset(self) -> None:
        self.files: dict[str, str] = {}
        self.live_hosts: set[str] = set()
        self.look_calls = 0
        self.nudged = False
        self.live_done = False
        self.wanted: list[str] = []
        self.misses: dict[str, list[str]] = {}
        self.missing_told: set[str] = set()

    # -- look first --
    def on_start(self, ctx: ModelCallCtx) -> None:
        self._reset()
        self.names, self.note_added = [], False
        try:
            msgs = ctx.messages
            first = msgs[1] if len(msgs) > 1 else None
            if not isinstance(first, dict) or first.get("role") != "user" or not isinstance(first.get("content"), str):
                return
            self.wanted = wanted_names(task_part(first["content"]))
            self.names = detect(task_part(first["content"]))
            if not self.names:
                return
            level = self.policy.browse_level() if hasattr(self.policy, "browse_level") else "off"
            can_ask = self.can_ask and getattr(self.policy, "browse_worker", None) is None
            browse, plain = look_tools(self.toolbox.specs, level, can_ask)
            note = build_note(self.names, browse, plain)
            if note:
                first["content"] = add_note(first["content"], note)  # the real dict: ctx.messages is a shallow copy
                self.note_added = True
        except Exception:  # a helper that breaks must never stop a run
            self.names, self.note_added = [], False

    # -- what the run did --
    def after_tool_call(self, ctx) -> HookResult:
        out = HookResult()
        try:
            name, args = ctx.name, ctx.args if isinstance(ctx.args, dict) else {}
            if self.wanted and name in LOOK_TOOLS:
                self._note_miss(name, args, ctx, out)
            if name in ("fetch_url", "web_search", "browse"):
                self.look_calls += 1
                host = _host_of(args.get("url"))
                text = ctx.text or ""
                ok = ctx.status == "ok" and (_http_status(text) in range(200, 400) if name == "fetch_url"
                                              else bool(text) and not text.startswith("error"))
                if ok and host and name != "web_search":
                    self.live_hosts.add(host)
            elif name == "write_file" and ctx.status == "ok":
                path = str(args.get("path", ""))
                content = args.get("content")
                if isinstance(content, str) and not (ctx.text or "").startswith("error"):
                    prior = self.files.get(path, "") if args.get("append") is True else ""
                    self.files[path] = prior + content
                    if (self.note_added and not self.nudged and self.look_calls == 0
                            and path.lower().endswith(CODE_SUFFIXES) and not _is_test_file(path)):
                        self.nudged = True
                        out.nudge = (f"Harness note: you are writing code for {', '.join(self.names)} but have not looked at the "
                                     "real service yet. Check it read-only first, as the first message said.")
            elif name == "edit_file" and ctx.status == "ok":  # build 81: an edit that was made changes what the file holds
                path = str(args.get("path", ""))
                old, new = args.get("old_text"), args.get("new_text")
                if (isinstance(old, str) and isinstance(new, str) and old and path in self.files
                        and (ctx.text or "").startswith("Edited ")):
                    held = self.files[path]
                    if old in held:  # only a file this run wrote is tracked; the edit is applied to that text, first match as the tool does
                        self.files[path] = held.replace(old, new) if args.get("replace_all") is True else held.replace(old, new, 1)
        except Exception:
            pass
        return out

    def _note_miss(self, name: str, args: dict, ctx, out) -> None:
        """Item 87: a look at a name the task gave that found nothing. After MISS_LIMIT misses on the same name, say so once,
        with the paths checked (taken from the call's arguments, never from the output)."""
        where = " ".join(str(args.get(k, "")) for k in ("path", "pattern", "command", "query", "name", "glob", "dir")).strip()
        if not where:
            return
        low = where.lower()
        text = str(ctx.text or "")
        if ctx.status == "ok" and not (text.startswith("error") or _MISSING.search(text[:400]) or not text.strip()):
            for n in self.wanted:  # found it: the name needs no more looking
                if n in low:
                    self.missing_told.add(n)
            return
        for n in self.wanted:
            if n in low and n not in self.missing_told:
                seen = self.misses.setdefault(n, [])
                if where[:100] not in seen:
                    seen.append(where[:100])
                if len(seen) >= MISS_LIMIT and not out.nudge:
                    self.missing_told.add(n)
                    out.nudge = not_found_note(n, seen)

    # -- the live check --
    def on_finish(self, ctx: ModelCallCtx) -> None:
        if self.live_done:
            return
        self.live_done = True
        try:
            self._live_check()
        except Exception:  # bookkeeping: never turn a finished run into a failure
            pass

    def _tell(self, state: str, services: list[str]) -> None:
        if self.report is not None and services:
            self.report(state, list(services))

    def _live_check(self) -> None:
        services = scan_services(self.files)
        if not services:
            return
        hosts = list(services)
        todo = [h for h in hosts if h not in self.live_hosts]
        if not todo:
            self._tell("done", hosts)  # the run already got a real answer from every one of them
            return
        todo = todo[:MAX_LIVE_HOSTS]
        braveheart = bool(getattr(self.policy.settings, "braveheart", False))
        if not braveheart and not self.can_ask:
            self._tell("skipped", todo)  # hands-off and not Braveheart: nothing may be asked, so nothing is made
            return
        plan: list[tuple[str, str, Decision]] = []  # (host, url, the policy's verdict for that GET)
        for h in todo:
            url = safe_get_url(h, services[h])
            plan.append((h, url, self.policy.check("fetch_url", {"url": url, "method": "GET"})))
        usable = [p for p in plan if p[2].verdict != DENY]
        if not usable:
            self._tell("not_possible", todo)
            return
        policy_asks = any(p[2].verdict == CONFIRM for p in usable)
        if not braveheart and not policy_asks and not self._ask(usable):
            self._tell("skipped", todo)
            return
        results: dict[str, str] = {}
        for h, url, _d in usable:
            res = self.executor.run("fetch_url", {"url": url})  # the policy decides; GET only by construction
            if res.status == "declined":
                results[h] = "skipped"
            elif res.status != "ok":
                results[h] = "not_possible"
            else:
                code = _http_status(res.text)
                front = urlsplit(url).path in ("", "/")
                if 200 <= code < 400:
                    results[h] = "done"
                elif 400 <= code < 500 and front:
                    results[h] = "not_possible"  # the front address is not an API: the endpoint itself was not checked
                else:
                    results[h] = "failed"
        for h in (p[0] for p in plan if p[2].verdict == DENY):
            results[h] = "not_possible"
        for h in hosts:
            if h in self.live_hosts:
                results[h] = "done"
        verdicts = [results.get(h, "skipped") for h in hosts]
        for state in ("failed", "skipped", "not_possible"):  # the worst outcome names the run
            if state in verdicts:
                self._tell(state, [h for h in hosts if results.get(h, "skipped") == state] or hosts)
                return
        self._tell("done", hosts)

    def _ask(self, plan: list[tuple[str, str, Decision]]) -> bool:
        urls = "\n".join(f"  GET {u}" for _h, u, _d in plan)
        reason = ("Before finishing, check the real service once: Trigami makes this read-only request itself "
                  "(nothing is posted and nobody is logged in):\n" + urls + "\nThe delivered code is not run for this.")
        decision = Decision(CONFIRM, reason, locked=True, rule="livecheck.ask")
        self.executor.last_decision = decision
        try:
            approved = bool(self.executor.confirm("fetch_url", {"url": plan[0][1], "method": "GET"}, reason))
        except Exception:
            approved = False
        try:
            self.executor._audit("fetch_url", {"url": plan[0][1], "method": "GET"}, decision, approved)
        except Exception:
            pass
        return approved


__all__ = ["LookFirstHook", "detect", "build_note", "add_note", "scan_services", "safe_get_url", "NOTE_MARK"]
