"""QuantLink scrubbing (build 104): turn one lesson into text that is safe to share, or refuse to share it.

The rule is REJECT ON DOUBT. Two stages run on this PC (the server runs its own scan as a second layer):

1. Normalize and replace. Text is normalized (NFKC, invisible characters removed, typographic punctuation made plain); anything left that is not
   plain ASCII drops the lesson (a look-alike letter would slip past every pattern). Then secrets (redact.py) become <secret>, URLs <url>,
   e-mail addresses <email>, drive, UNC and relative paths <path>, IP addresses <ip>, host names <host>, and every name this PC knows
   (Windows user and display name, computer name, LAN names, project and folder names, the M365 organization) <name>.
2. Check what is left. If a second look still finds anything suspicious (a pattern hit, a known name, a long hex or base64 run, a GUID, a phone
   number, a capitalized word that is not a known technical term, text over its size cap, a text that was mostly replaced) the whole lesson is
   dropped, never partly sent. A lesson that already contains "[redacted]" from save time is dropped too (something was cut out of it once).

`scrub_lesson(fields, names)` returns `(clean_fields_or_None, reason)`. Pure text work except `known_names(home)`, which reads this PC's names.
Nothing here raises; any error means "drop"."""

from __future__ import annotations

import os
import re
import unicodedata
from pathlib import Path

MODEL_FAMILIES = ("claude", "gpt", "gemini", "llama", "qwen", "mistral", "gemma", "deepseek", "phi", "basalt")
CAPS = {"problem": 600, "fix": 1200, "error": 400, "tags": 80, "software": 60, "version": 40}
MAX_PLACEHOLDERS = 8
MIN_NAME = 2  # a known name shorter than this would hide ordinary letters; two-letter ordinary words are excluded in known_names

_PLAIN_PUNCT = {"‘": "'", "’": "'", "“": '"', "”": '"', "–": "-", "—": "-", "…": "...", " ": " ",
                "−": "-", "→": "->"}
_PLACEHOLDER = re.compile(r"<(?:secret|url|email|path|ip|host|name)>")

_URL = re.compile(r"(?i)\b(?:[a-z][a-z0-9+.-]{1,15}://|www\.)[^\s<>\"')\]]+")
_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+")
_UNC_OR_DRIVE = re.compile(r"(?:\b[A-Za-z]:[\\/]|\\\\[A-Za-z0-9._$-]+[\\/])(?:[^\s<>\"'|?*]|\s(?=[^\s]*[\\/]))*")
# //host/share (a forward-slash UNC path) and host:/path (an NFS export); the server has the same two rules (quantlink_scan.js, scan.py)
_FWD_UNC = re.compile(r"(?<![A-Za-z0-9_.:<>/-])//[A-Za-z0-9._$-]{1,64}/[^\s<>\"']{1,200}")
_NFS = re.compile(r"(?<![A-Za-z0-9_.<>-])[A-Za-z0-9][A-Za-z0-9._-]{1,62}:/(?!/)[^\s<>\"']{1,200}")
_ENVPATH =re.compile(r"%[A-Za-z_]+%(?:[\\/][^\s<>\"'|?*]*)?")
_REL_BACK = re.compile(r"(?<![A-Za-z0-9])[A-Za-z0-9._$~-]+(?:\\[A-Za-z0-9._$~ -]+)+")
_ABS_POSIX = re.compile(r"(?<![A-Za-z0-9_.:/)<-])(?:~|\.{1,2})?(?:/[A-Za-z0-9._@%+=~-]+){2,}/?|(?<![A-Za-z0-9_.:/)<-])~/[^\s<>\"']*")
_REL_SLASH = re.compile(r"(?<![A-Za-z0-9_.:/<])[A-Za-z0-9._@%+=~-]+(?:/[A-Za-z0-9._@%+=~-]+){2,}")  # a/b/c
_REL_SLASH_EXT = re.compile(r"(?<![A-Za-z0-9_.:/<])[A-Za-z0-9_@%+=~-]+/[A-Za-z0-9._@%+=~-]*\.[A-Za-z0-9]{1,6}(?![A-Za-z0-9])")  # dir/file.ext
_DOT_SLASH = re.compile(r"(?<![A-Za-z0-9_.:/<])\.{1,2}/[A-Za-z0-9._@%+=~/-]+")
_IPV4 = re.compile(r"(?<![\d.])(?:(?:25[0-5]|2[0-4]\d|1?\d?\d)\.){3}(?:25[0-5]|2[0-4]\d|1?\d?\d)(?![\d.])")
_IPV6 = re.compile(r"(?<![0-9A-Fa-f:])(?:[0-9A-Fa-f]{0,4}:){2,7}[0-9A-Fa-f]{0,4}(?![0-9A-Fa-f:])")
_INTERNAL_TLDS = ("local", "lan", "corp", "internal", "home", "localdomain", "intranet", "private", "arpa", "test", "localhost", "invalid",
                  "example", "onion")
# Every country code and the common generic endings (build 104 review M3: intranet.acme.it and .jp, .ru, .in used to pass). The same lists are in
# supabase/functions/_shared/quantlink_scan.js and tools/quantlink/scan.py (tests/test_ql_tools.py keeps the three in step).
_CC_TLDS = tuple("""ac ad ae af ag ai al am ao aq ar as at au aw ax az ba bb bd be bf bg bh bi bj bm bn bo br bs bt bw by bz ca cc cd cf cg ch ci ck cl
cm cn co cr cu cv cw cx cy cz de dj dk dm do dz ec ee eg er es et eu fi fj fk fm fo fr ga gd ge gf gg gh gi gl gm gn gp gq gr gs gt gu gw gy hk hm hn hr
ht hu id ie il im in io iq ir is it je jm jo jp ke kg kh ki km kn kp kr kw ky kz la lb lc li lk lr ls lt lu lv ly ma mc md me mg mh mk ml mm mn mo mp
mq mr ms mt mu mv mw mx my mz na nc ne nf ng ni nl no np nr nu nz om pa pe pf pg ph pk pl pm pn pr ps pt pw py qa re ro rs ru rw sa sb sc sd se sg sh
si sk sl sm sn so sr ss st su sv sx sy sz tc td tf tg th tj tk tl tm tn to tr tt tv tw tz ua ug uk us uy uz va vc ve vg vi vn vu wf ws ye yt za zm zw""".split())
_GENERIC_TLDS = tuple("""com net org edu gov mil int info biz name pro mobi asia tel travel jobs museum coop aero xyz online site tech cloud dev app
store shop blog page link live news wiki top club vip work agency systems solutions services network company group digital email software tools
world today life space website zone host bank finance capital global energy health law legal media studio design city center works social team
support careers academy school university""".split())
_PUBLIC_TLDS = _CC_TLDS + _GENERIC_TLDS
# A last label that is a file ending is a file, not a host (main.py, notes.md, package.json), even where the same letters are a country code.
_FILE_EXT = tuple("""py pyc pyw md js mjs cjs ts tsx jsx json yml yaml toml txt log csv tsv xml html htm css scss sh bash ps1 psm1 bat cmd exe dll so sys ini
cfg conf env lock zip tar gz tgz bz2 xz rar pdf doc docx xls xlsx ppt pptx png jpg jpeg gif svg ico bmp webp mp3 mp4 wav mov avi java class jar c h cpp
hpp cs go rs rb php pl lua swift kt sql db sqlite bak tmp pid sln csproj gradle mk cc ps rst""".split())
# Code attributes that end in a word that is also a country code or generic ending (self.name, m.group, row.id, logger.info) are not hosts.
_CODE_OBJ = tuple("self this cls obj row user request req response res logger log m match df args config cfg ctx client server node item event err exc msg "
                  "message file doc result data e r x p f d s t".split())
_CODE_ATTR = tuple("name info group email host id at page link top".split())
_HOST = re.compile(r"(?<![A-Za-z0-9_.<-])(?!(?:" + "|".join(_CODE_OBJ) + r")\.(?:" + "|".join(_CODE_ATTR) + r")(?![A-Za-z0-9_-]|\.[A-Za-z0-9]))"
                   r"(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+(?!(?:" + "|".join(_FILE_EXT) + r")(?![A-Za-z0-9_-]))(?:" +
                   "|".join(_INTERNAL_TLDS + _GENERIC_TLDS + _CC_TLDS) + r")(?![A-Za-z0-9_-])", re.IGNORECASE)

# second-pass detectors (run on text that already had its replacements)
_HEX_RUN = re.compile(r"(?<![A-Za-z0-9])[0-9A-Fa-f]{16,}(?![A-Za-z0-9])")
_LONG_RUN = re.compile(r"(?<![A-Za-z0-9+/=_-])[A-Za-z0-9+/_=-]{20,}(?![A-Za-z0-9+/=_-])")
_GUID = re.compile(r"(?i)\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b")
# International phone numbers (review M3): a number with a leading + (7 or more digits), or three or more groups of digits that starts with 0 (a
# domestic trunk prefix) or ( and has at least 9 digits in all, or the US form. A list of numbers (ports 8080 8081 8082) is not a phone number. A date (2026-12-05) has 8 digits and a version (10.0.19045) has a one-digit group, so neither matches. The same pattern is in
# supabase/functions/_shared/quantlink_scan.js and tools/quantlink/scan.py.
_PHONE = re.compile(r"(?<![\w.+])(?:\+(?=(?:[ .()-]*\d){7})\d{1,4}(?:[ .-]?\(?\d{1,5}\)?){1,6}"
                    r"|(?=[0(])(?=(?:[ .()-]*\d){9})\(?\d{2,5}\)?(?:[ .-]\d{2,5}){2,5})(?!\w)(?!\.\d)"
                    r"|(?<!\d)(?:\+?\d{1,3}[ .-])?\(?\d{3}\)?[ .-]\d{3}[ .-]\d{4}(?!\d)"
                    r"|(?<![\w.])\d{10,}(?!\w)"  # any run of 10 or more digits (447946095811, 07946095811) may be a phone number
                    r"|(?<![\w.])(?!\d{4}-\d{2}-\d{2}\b)(?=(?:\d[ .-]?){10})\d{2,6}(?:[ .-]\d{2,6}){1,4}(?![\w])")  # two or more groups, 10+ digits (07946 095811)
_SID = re.compile(r"\bS-1-\d+(?:-\d+){2,}\b")
_CAP_TOKEN = re.compile(r"(?<![A-Za-z0-9_])[A-Z][A-Za-z0-9]*")  # a token that starts with a capital letter
_CAMEL_PART = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|\d+")
# owner/repo and other one-slash names are paths (git clone acme/secret-repo), unless both sides are ordinary words (and/or, TCP/IP, read/write)
_SLUG = re.compile(r"(?<![A-Za-z0-9_.:/<>-])[A-Za-z][A-Za-z0-9_.-]*/[A-Za-z0-9][A-Za-z0-9_.-]*(?![A-Za-z0-9_/<>-])")

# Capitalized words that are technology, not a person, place or company.
_TECH = frozenset("""python windows powershell cmd git github gitlab pip npm node nodejs java javascript typescript rust go golang ruby php perl linux ubuntu debian
macos mac android ios docker kubernetes sql sqlite postgres mysql json yaml toml xml html css http https tcp udp ip dns ssl tls ssh ftp smtp
imap url uri api cli gui ui utf ascii unicode pytest unittest django flask fastapi numpy pandas pip pipx venv conda wsl wsl2 vs code visual studio
excel word powerpoint outlook onenote pdf csv zip tar gzip curl wget bash zsh sh cmdlet get set new remove invoke start stop test select where
foreach object path env home temp true false none null nan error exception warning fatal info debug trace ok fail failed passed todo note
readme makefile dockerfile gradle maven cmake make msbuild nuget cargo clang gcc mingw ninja pytest tox ruff black mypy eslint prettier webpack
vite react vue angular svelte jest vitest mocha chrome edge firefox safari openai anthropic claude gpt llama qwen mistral gemma deepseek
trigami wisdom braveheart basalt ollama lmstudio llamacpp gguf cuda rocm vulkan nvidia amd intel arm x86 x64 utf8 bom crlf lf eof
unicodeencodeerror unicodedecodeerror enoent eacces eexist eperm econnrefused etimedout enospc eaddrinuse
ipv4 ipv6 pid cpu gpu ram usb bios uac acl sid guid uuid utc os io ide sdk jdk jre msi exe dll lan wan vpn vm ci cd pr qa ssd hdd gb mb kb tb ms gmt
est pst ux na ok ie azure microsoft aws google apple oauth ctrl alt shift enter esc f1 f2 f3 f4 f5 f6 f7 f8 f9 f10 f11 f12 stripe supabase telegram codex
chatgpt tailscale mcp sse qr sha md5 post put patch head options opus sonnet haiku nuitka smartscreen xcode chromium brave office onedrive sharepoint teams
slack gmail graph copilot bing duckduckgo wikipedia docker kubernetes terraform ansible jenkins github gitlab bitbucket jira confluence figma notion
pc pcs ai ml llm gpu cpu id ids""".split())
# Ordinary English words and programming nouns. A capital letter anywhere (sentence start, after a quote or colon, inside CamelCase) is judged by
# these two lists only, never by its position and never by an "...Error" ending: a word in neither list may be a person, place or company, so the
# lesson is dropped (reject on doubt). A CamelCase word passes only when every part of it is listed (ModuleNotFoundError yes, ContosoBillingError no).
_COMMON = frozenset("""the a an and or but if then else when while for to of in on at by with from as into onto over under after before until since because so
this that these those it its they them their there here where which who what why how not no yes all any each every some none both either neither
is are was were be been being am do does did done has have had can could may might must shall should will would let make makes made need needs
use uses used using add adds added run runs ran running open opens close closes read reads write writes save saves load loads call calls called
try tries tried check checks checked find finds found fix fixes fixed change changes changed update updates updated create creates created
delete deletes deleted rename move copy paste install installs installed uninstall build builds built compile compiles deploy deploys
import imports export exports send sends sent receive receives return returns returned raise raises raised catch catches throw throws
starts started stops stopped wait waits restart reload retry enable enables disable disables choose click press type
first second third last next previous old current latest default custom main root parent child top bottom left right up down off
file files folder folders directory directories drive name names text string strings number numbers value values key keys list lists
dict map tuple array item items entry entries line lines words field fields column columns row rows table tables page pages
module modules package packages library libraries function functions method methods class classes objects types variable variables
argument arguments parameter parameters option options flag flags setting settings config configuration environment version versions
errors exceptions warnings failure failures pass tests testing unit integration suite case cases
command commands script scripts program programs process processes thread threads task tasks job jobs service services server servers
client clients request requests response responses session sessions user users account accounts login logout password permission permissions
access denied allowed refused blocked timeout timed connection connections connect disconnect network host port address socket pipe broken
reset aborted closed invalid missing unknown unexpected expected index range attribute attributes lookup syntax
indentation tab tabs space spaces zero division overflow underflow arithmetic assertion runtime iteration memory recursion system exit
keyboard interrupt buffer unbound local global floating point implemented decode encode decoder encoder translate blocking
data database db query queries schema record records result results output input log logs logging message messages
code source target release setup installer upgrade patch bug bugs issue issues problem problems solution solutions step steps tip tips
example examples usage help docs doc documentation guide license
web browser site app apps application applications tool tools plugin extension extensions
disk cpu gpu ram size length width height limit limits cap max min minimum maximum empty full large small big long short
yes okay ready busy idle running success succeeded complete completed incomplete pending
end begin finish continue skip ignore again also only just still even more most less least many much few other another same different such like
about above below between within without through during across against among around
mon tue wed thu fri sat sun jan feb mar apr jun jul aug sep oct nov dec monday tuesday wednesday thursday friday saturday sunday
january february march april june july august september october november december
we you i he she me my your our his her us dont doesnt didnt cant wont isnt arent
subtract multiply divide sum count total average sort filter group join merge split strip trim format parse validate verify
sign signed unsigned hash token tokens cache caches clear flush sync syncs lock locks unlock queue stack heap
upload download uploads downloads stream streams chunk chunks block blocks packet packets header headers body cookie cookies
image images picture pictures photo photos video audio sound screen window dialog button menu icon label theme color colors font
commit commits branch branches pull push clone checkout stash tags diff repo repos repository
sure ensure confirm
execution execute executes executed policy scope bypass otherwise always never usually sometimes often mock mocks patch clock second seconds minute minutes
hour hours day days week weeks month months year years time times date now today yesterday tomorrow pragma busy zone wait attempt attempts
please thanks thank note notes warning important tip hint reason cause causes caused effect effects behavior behaviour symptom symptoms
before after because instead rather unless although however therefore thus hence meanwhile finally later earlier soon already yet ever
need needed want wanted wants require requires required requirement requirements support supports supported supporting allow allows prevent
prevents avoid avoids keep keeps kept hold holds held show shows shown display displays print prints printed report reports reported
see sees seen look looks looked get gets got give gives gave take takes took put puts go goes went going come comes came become becomes became
know knows known think thinks work works worked working fail fails failed failing break breaks broke broken crash crashes crashed hang hangs
stuck slow slowly fast quickly quick easy easily hard harder simple simply complex correct correctly wrong right fine good bad better best worse
well badly clean clear clearly exact exactly proper properly valid special specific specifically general generally common commonly rare
public private internal external shared single double multiple several certain whole part parts partial entire
one two three four five six seven eight nine ten hundred thousand million zero
person people someone anyone everyone nobody something anything everything nothing somewhere anywhere everywhere
person machine computer device laptop phone mobile desktop host virtual remote local online offline
list lists add remove insert append prepend replace swap rename resolve resolved resolution revert undo redo
reboot boot startup shutdown login sleep wake lock
upgrade downgrade migrate migration rollback backup restore archive archived
long term short term high low higher lower highest lowest
case insensitive sensitive upper lower mixed
step steps phase stage level layer tier
test tests tested testing check checks verify verified assert asserts asserted
bypass allowlist denylist whitelist blacklist
temporary permanent persistent
model measure cancel turn safety register consider whether security lesson content real pair pairing community terminal kind project event change free
pay payment trust activity candidate gate fallback reproduce raw likely decide replay agent search advanced chat office eyes back read
reading turning changing record report review approve approval decline accept reject allow deny block unblock confirm prompt question answer reply
ask asks asked tell tells told say says said mean means meant explain describe define defined defines support unsupported available unavailable
enabled disabled active inactive visible hidden shown missing present absent exists exist existing created removed added updated installed
apply applies applied reset resets revert reverted undo discard keep kept save saved store stored cache cached sync synced share shared
send received sender receiver notify notification notifications alert alerts warn warns confirm verified verification validation
hello hi hey welcome sorry oops done finished started stopped running paused resumed waiting loading loaded loading
mode modes state states status type kind class group groups category categories label labels title titles subtitle summary details detail
overview intro introduction conclusion appendix section sections chapter chapters part parts item items
screen screens view views panel panels tab tabs pane window windows popup toolbar sidebar footer header navigation
feature features function functionality capability capabilities limitation limitations requirement requirements dependency dependencies
developer developers engineer engineers admin admins owner owners member members team teams manager managers
click double right left drag drop scroll hover focus select copy cut paste
key keys shortcut shortcuts hotkey hotkeys keyboard mouse touch
fast faster slow slower quick quickly smooth smoothly stable unstable reliable
local remote cloud offline online sync network wifi wireless ethernet bluetooth
print printing printer scan scanner camera microphone speaker audio video
artifact link pause browse resend editor medium optional classic silent protect plan follow safe fill secure per besides native auto resume rule
unlimited easiest assistant moving payload residual contract temperature executor secret secrets static product logo toolkit flash pieces
tz utc""".split())


def _normalize(text: str) -> str | None:
    """NFKC, plain punctuation, no invisible or control characters. None when anything non-ASCII is left."""
    s = unicodedata.normalize("NFKC", str(text or ""))
    s = "".join(_PLAIN_PUNCT.get(c, c) for c in s)
    out = []
    for c in s:
        cat = unicodedata.category(c)
        if cat in ("Cf", "Cc", "Cs", "Co", "Cn", "Zl", "Zp") and c not in "\n\t":
            if c == "\r":
                continue
            if cat == "Cf":
                continue  # zero-width and other format characters vanish
            out.append(" ")
            continue
        out.append(c)
    s = "".join(out)
    if any(ord(c) > 126 for c in s):
        return None
    return " ".join(s.split()) if "\n" not in s else "\n".join(" ".join(line.split()) for line in s.split("\n")).strip()


def _license_names(home) -> list[str]:
    """The license holder's name, organization and e-mail name as far as this PC's license.json holds them (the file is missing on Free and the
    fields may not exist; the answer is then just empty and never an error). The license e-mail itself is also caught by the "@" rule."""
    out: list[str] = []
    if home is None:
        return out
    try:
        import base64
        import json
        data = json.loads((Path(home) / "license.json").read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return out
        wanted = ("name", "holder", "owner", "customer", "org", "organization", "organisation", "company", "business", "email", "contact")

        def walk(d: object, depth: int = 0) -> None:
            if depth > 3:
                return
            if isinstance(d, dict):
                for k, v in d.items():
                    if isinstance(v, str) and str(k).lower() in wanted:
                        out.append(v.split("@")[0] if "@" in v and str(k).lower() in ("email", "contact") else v)
                    elif isinstance(v, (dict, list)) and str(k).lower() not in ("machines",):
                        walk(v, depth + 1)
            elif isinstance(d, list):
                for v in d[:20]:
                    walk(v, depth + 1)

        walk(data)
        for t in (data.get("token"), data.get("key")):  # the signed token carries its own fields (not verified here: it is only read for names)
            if isinstance(t, str) and t.count(".") >= 2:
                try:
                    mid = t.split(".")[1]
                    walk(json.loads(base64.urlsafe_b64decode(mid + "=" * (-len(mid) % 4))))
                except Exception:
                    pass
    except Exception:
        return []
    return [w for w in out if isinstance(w, str) and 0 < len(w) <= 120]


def known_names(home: Path | str | None = None, *, strict: bool = False) -> set[str]:
    """Every name this PC knows that must never appear in a shared lesson: Windows user and display name, computer and host names, LAN host
    names this app knows, project and workspace folder names, the Microsoft 365 organization. Lower-cased words of at least MIN_NAME characters.
    `strict=True` lets a failure while reading the home's own lists (projects, Wisdom) raise, so the caller can refuse to send (a missing file is fine)."""
    raw: list[str] = []

    def add(v: object) -> None:
        if isinstance(v, str) and v.strip():
            raw.append(v.strip())
            for part in re.split(r"[\s\\/._@-]+", v):
                raw.append(part)

    for k in ("USERNAME", "USER", "LOGNAME", "COMPUTERNAME", "USERDOMAIN", "USERDOMAIN_ROAMINGPROFILE"):
        add(os.environ.get(k))
    try:
        import getpass
        add(getpass.getuser())
    except Exception:
        pass
    try:
        import socket
        add(socket.gethostname())
        add(socket.getfqdn())
    except Exception:
        pass
    try:
        add(Path.home().name)
    except Exception:
        pass
    try:  # the display name ("Jane Doe") from Windows
        import ctypes
        buf = ctypes.create_unicode_buffer(256)
        size = ctypes.c_ulong(256)
        if ctypes.windll.secur32.GetUserNameExW(3, buf, ctypes.byref(size)):  # NameDisplay
            add(buf.value)
    except Exception:
        pass
    if home is not None:
        h = Path(home)
        try:
            from .config import remote_host_modes
            for name, _mode in remote_host_modes(h):
                add(name)
        except Exception:
            pass
        try:  # the projects the person added (name and folder), from projects.json in the home
            from .ui.projects import ProjectStore
            for pr in ProjectStore(h).all():
                add(pr.get("name"))
                add(pr.get("path"))
        except Exception:
            if strict:
                raise
        try:  # folder names and project words Wisdom has seen (the project key is a hash; the lessons' own text is checked by the scrubber)
            import sqlite3
            from .wisdom_db import db_path
            p = db_path(h)
            if p.exists():
                conn = sqlite3.connect(f"file:{p}?mode=ro", uri=True, timeout=5)
                try:
                    for (trig,) in conn.execute("SELECT trig FROM lessons LIMIT 2000"):
                        m = re.search(r'"learned_in":\s*"project:([^"]*)"', str(trig or ""))
                        if m and not re.fullmatch(r"[0-9a-f]{20}", m.group(1)):
                            add(m.group(1))
                finally:
                    conn.close()
        except Exception:
            if strict:
                raise
        try:  # the Microsoft 365 organization (tenant domain) when one is set
            from .graph import config as gcfg
            c = gcfg.load() if hasattr(gcfg, "load") else None
            t = getattr(c, "tenant", "") if c is not None else ""
            if t and t not in gcfg.TENANT_WORDS:
                add(t)
        except Exception:
            pass
    for w in _license_names(home):
        add(w)
    out = {w.lower() for w in raw if isinstance(w, str) and len(w) >= MIN_NAME and not w.isdigit()}
    out -= {"is", "it", "in", "on", "or", "no", "so", "to", "we", "be", "by", "do", "go", "my", "an", "as", "at", "up", "us", "of", "if", "he", "me", "hi",
            "ok", "id", "pc"}  # two-letter names count (Al, Bo), but not the two-letter words of ordinary text
    out -= _TECH | {"the", "and", "for", "you", "app", "src", "bin", "lib", "tmp", "temp", "test", "tests", "user", "users", "home", "data", "main",
                    "default", "public", "local", "system", "windows", "program", "files", "project", "projects", "work", "claude"}
    return out


def _name_pattern(names) -> re.Pattern | None:
    clean = sorted({n for n in names if isinstance(n, str) and len(n.strip()) >= MIN_NAME}, key=lambda n: (-len(n), n.lower()))
    if not clean:
        return None
    return re.compile(r"(?<![A-Za-z0-9])(?:" + "|".join(re.escape(n) for n in clean) + r")(?![A-Za-z0-9])", re.IGNORECASE)


def _replace_all(s: str, names_re) -> str:
    # secrets first, so a key inside a URL or path is gone before those patterns look at it
    try:
        from .redact import scrub as secret_scrub
        s = secret_scrub(s).replace("[redacted]", "<secret>")
    except Exception:
        raise
    for pat, tag in ((_URL, "<url>"), (_EMAIL, "<email>"), (_UNC_OR_DRIVE, "<path>"), (_FWD_UNC, "<path>"), (_NFS, "<path>"), (_ENVPATH, "<path>"), (_REL_BACK, "<path>"),
                     (_ABS_POSIX, "<path>"), (_DOT_SLASH, "<path>"), (_REL_SLASH, "<path>"), (_REL_SLASH_EXT, "<path>"),
                     (_IPV4, "<ip>"), (_HOST, "<host>")):
        s = pat.sub(tag, s)
    s = _DOTTED.sub(lambda m: "<host>" if _is_unknown_host(m.group(0)) else m.group(0), s)
    s = _SLUG.sub(_slug_replace, s)
    s = _IPV6.sub(lambda m: "<ip>" if m.group(0).count(":") >= 2 and any(c.isalnum() for c in m.group(0)) else m.group(0), s)
    if names_re is not None:
        s = names_re.sub("<name>", s)
    return s


def _suspicious(s: str, names, names_re) -> str:
    """The reason a text must be dropped even after replacement, or ''."""
    bare = _PLACEHOLDER.sub(" ", s)
    for pat, why in ((_HEX_RUN, "long hex run"), (_LONG_RUN, "long key-like run"), (_GUID, "id"), (_PHONE, "phone number"), (_SID, "security id"),
                     (_URL, "url"), (_EMAIL, "email"), (_UNC_OR_DRIVE, "path"), (_FWD_UNC, "path"), (_NFS, "path"), (_IPV4, "address"),
                     (_HOST, "host name")):
        if pat.search(bare):
            return why
    for m in _DOTTED.finditer(bare):
        if _is_unknown_host(m.group(0)):
            return "host name"
    if "@" in bare:
        return "at sign"
    for ph in _IPV6.finditer(bare):
        if ph.group(0).count(":") >= 2 and any(c.isalnum() for c in ph.group(0)):
            return "address"
    low = bare.lower()
    for n in names:
        if len(n) >= 4 and n in low:
            return "known name"
    if names_re is not None and names_re.search(bare):
        return "known name"
    for m in _SLUG.finditer(bare):
        if not _slug_ok(m.group(0)):
            return "path"
    for m in _IDENT.finditer(bare):
        tok = m.group(0)
        if not any(c.isupper() for c in tok):
            continue  # plain lowercase identifiers are not judged (a documented limit: a bare lowercase name is invisible)
        parts = _ident_parts(tok)
        if any(p.lower() in names for p in parts if len(p) >= MIN_NAME):
            return "known name"  # a known name inside CamelCase or snake_case (getLiOrders with the name "li")
        if not all(_word_ok(seg) or all(_word_ok(p) for p in _CAMEL_PART.findall(seg)) for seg in tok.split("_") if seg):
            return "capitalized word"  # wherever it sits, and whatever it is glued to: fetchContosoOrders, v2Contoso, config_Contoso
    return ""


_IDENT = re.compile(r"(?<![A-Za-z0-9_])[A-Za-z][A-Za-z0-9_]*")


def _ident_parts(tok: str) -> list[str]:
    """An identifier as its words: split at underscores and at every CamelCase boundary (HTTPError -> HTTP, Error; v2Contoso -> v, 2, Contoso)."""
    out: list[str] = []
    for seg in tok.split("_"):
        out.extend(_CAMEL_PART.findall(seg))
    return out


# word.word (review round 2): a dotted name whose last label has 3 or more letters is a host (jenkins.contoso) unless that label is a file ending,
# or an ordinary word of the lists (os.path.join, self.assertEqual, np.array); attributes that are also country codes (logger.info, self.name) stay
# exempt through the _CODE_OBJ/_CODE_ATTR rule above.
# Client only: the server has no word lists, and a server stricter than the app would throw lessons away for good.
_DOTTED = re.compile(r"(?<![A-Za-z0-9_.<-])[A-Za-z][A-Za-z0-9_-]*(?:\.[A-Za-z0-9_-]+)*\.[A-Za-z]{3,}(?![A-Za-z0-9_-])")


def _is_unknown_host(dotted: str) -> bool:
    labels = dotted.split(".")
    if labels[-1].lower() in _FILE_EXT:
        return False
    return not all(_word_ok(p) for p in _ident_parts(labels[-1]))


def _word_ok(w: str) -> bool:
    w = w.lower()
    if w in _TECH or w in _COMMON or w.isdigit() or len(w) == 1:
        return True
    # a plain inflection of a listed word (models, changed, reading, ...); never of a short word, so a name is not let through by chance
    for suf, add in (("s", ""), ("es", ""), ("ed", ""), ("ed", "e"), ("d", ""), ("ing", ""), ("ing", "e"), ("ly", ""), ("er", ""), ("ers", "")):
        if len(w) > len(suf) + 3 and w.endswith(suf):
            base = w[:-len(suf)] + add
            if base in _TECH or base in _COMMON:
                return True
    return False


def _slug_ok(slug: str) -> bool:
    return all(_word_ok(p) or (len(p) <= 2 and p.isalpha()) for p in slug.split("/"))


def _slug_replace(m: re.Match) -> str:
    return m.group(0) if _slug_ok(m.group(0)) else "<path>"


def scrub_text(text: object, names=(), *, cap: int = 0) -> tuple[str | None, str]:
    """One field. Returns (clean_text, "") or (None, reason)."""
    try:
        raw = str(text or "")
        if "[redacted]" in raw.lower():
            return None, "already redacted at save time"
        s = _normalize(raw)
        if s is None:
            return None, "non-ascii text"
        if cap and len(s) > cap:
            return None, "over the size cap"
        names = {n.lower() for n in names if isinstance(n, str) and len(n) >= MIN_NAME}
        names_re = _name_pattern(names)
        out = _replace_all(s, names_re)
        if len(_PLACEHOLDER.findall(out)) > MAX_PLACEHOLDERS:
            return None, "mostly replaced"
        why = _suspicious(out, names, names_re)
        if why:
            return None, why
        return out, ""
    except Exception:
        return None, "scrub error"


def family_of(model: object) -> str:
    """A model name as one of a fixed list of families, or "other". A custom local model name can identify a person or a company."""
    m = str(model or "").lower()
    for f in MODEL_FAMILIES:
        if f in m:
            return f
    return "other"


MAX_TAGS = 8
MAX_TAG_LEN = 40


def _tag_list(text: str) -> list[str]:
    """A scrubbed tags string ("a, b c") as a list of at most MAX_TAGS tags of at most MAX_TAG_LEN characters (the server's own limits)."""
    out: list[str] = []
    for t in re.split(r"[,;\s]+", str(text or "")):
        t = t.strip()
        if t and len(t) <= MAX_TAG_LEN and t not in out:
            out.append(t)
        if len(out) >= MAX_TAGS:
            break
    return out


def scrub_lesson(lesson: dict, names=None, *, home: Path | str | None = None) -> tuple[dict | None, str]:
    """A Wisdom lesson row -> the fields QuantLink sends, or (None, reason). Every field is scrubbed; one failure drops the lesson.
    `names` defaults to `known_names(home)`."""
    try:
        if names is None:
            names = known_names(home)
        out: dict = {}
        for key, src in (("problem", "problem"), ("fix", "fix"), ("error", "error"), ("tags", "tags"), ("software", "software"), ("version", "version")):
            val, why = scrub_text(lesson.get(src, ""), names, cap=CAPS[key])
            if val is None:
                return None, f"{key}: {why}"
            out[key] = val
        out["tags"] = _tag_list(out["tags"])  # the server wants an array (build 104 review H2); every tag was scrubbed as part of the string
        if len(out["problem"]) < 12 or len(out["fix"]) < 12:
            return None, "too short to help"
        if _PLACEHOLDER.sub("", out["fix"]).strip() == "" or _PLACEHOLDER.sub("", out["problem"]).strip() == "":
            return None, "nothing left"
        out["model_family"] = family_of(lesson.get("model"))
        out["kind"] = "coding"
        return out, ""
    except Exception:
        return None, "scrub error"


__all__ = ["CAPS", "MODEL_FAMILIES", "family_of", "known_names", "scrub_lesson", "scrub_text"]
