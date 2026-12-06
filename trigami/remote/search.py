"""Search file contents on a network machine (build 61, item 6d).

Quoting argument (for the security review): the pattern, the folder and the file-name filter are model text. They never
appear inside a script as text: each is carried as base64 (characters A-Z a-z 0-9 + / =) and decoded on the machine. The
only other things placed in a script are numbers made here and the fixed lists of credential names from `rules`, which are
checked against a plain character set. A Windows script is sent as `-EncodedCommand`, a POSIX one inside single quotes
whose content has no single quote.

What the search never does: it matches plain text (no regular expression), follows no link out of the folder (Windows
reparse points are skipped, `grep -r` does not follow links), skips credential folders and files, `.env` files, binary
files (and, on Windows, files over 2 MB), and stops at a fixed number of matches, files and seconds. The caller filters the answer again
(`parse`) against the machine's allowed folders, so a path that slipped through is dropped before the model sees it."""

from __future__ import annotations

import base64
import re

from . import procs, rules

MAX_HITS = 100
MAX_FILES = 5000
MAX_SECONDS = 40
MAX_LINE_CHARS = 300
MAX_FILE_BYTES = 2_000_000
_SAFE = re.compile(r"[A-Za-z0-9._ -]+")


def _b64(text: str) -> str:
    return base64.b64encode(text.encode("utf-8")).decode("ascii")


def _lists() -> tuple[list[str], list[str], list[str]]:
    """Credential folder names, file names and file suffixes (lower case) from the same lists the path rules use."""
    dirs = sorted(rules._CRED_DIRS)
    names = sorted(rules._CRED_NAMES)
    sufs = sorted(rules._CRED_SUFFIXES)
    for item in dirs + names + [s.lstrip(".") for s in sufs]:
        if not _SAFE.fullmatch(item):
            raise ValueError("unexpected character in a credential name")
    return dirs, names, sufs


def _win_path(canon: str) -> str:
    """The canonical path (/E:/a/b) as a Windows path (E:\\a\\b)."""
    return canon.lstrip("/").replace("/", "\\") if re.match(r"^/[A-Za-z]:", canon) else canon


# Walks the folder without following links, skipping credential names, binary and large files; stops at the caps.
_WIN_SCAN = r"""$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)
$u8 = [Text.Encoding]::UTF8
function D($s) { if ($s -eq '') { return '' }; return $u8.GetString([Convert]::FromBase64String($s)) }
$pat = D $patB; $root = D $rootB; $inc = (D $incB).ToLower()
$cdirs = (D $cdirsB) -split "`n"; $cnames = (D $cnamesB) -split "`n"; $csuf = (D $csufB) -split "`n"
$cmp = if ($cs) { [StringComparison]::Ordinal } else { [StringComparison]::OrdinalIgnoreCase }
$sw = [Diagnostics.Stopwatch]::StartNew()
$script:hits = 0; $script:files = 0; $script:stop = ''
function Scan($f) {
  $n = $f.Name.ToLower()
  if ($n.StartsWith('.env') -or $n.EndsWith('.env') -or ($cnames -contains $n) -or ($n.StartsWith('id_') -and -not $n.EndsWith('.pub'))) { return }
  foreach ($s in $csuf) { if ($s -ne '' -and $n.EndsWith($s)) { return } }
  if ($inc -ne '' -and $n -notlike $inc) { return }
  if ($f.Length -gt @@MAXFILE@@ -or $f.Length -eq 0) { return }
  if ($script:files -ge @@MAXFILES@@) { $script:stop = 'files'; return }
  $script:files++
  $fs = $null
  try {
    $fs = [IO.File]::Open($f.FullName, [IO.FileMode]::Open, [IO.FileAccess]::Read, [IO.FileShare]::ReadWrite)
    $buf = New-Object byte[] 4096; $k = $fs.Read($buf, 0, 4096)
    for ($i = 0; $i -lt $k; $i++) { if ($buf[$i] -eq 0) { return } }
    $fs.Position = 0
    $sr = New-Object IO.StreamReader($fs, $u8, $true)
    $ln = 0
    while (($line = $sr.ReadLine()) -ne $null) {
      $ln++
      if ($line.IndexOf($pat, $cmp) -ge 0) {
        if ($line.Length -gt @@MAXLINE@@) { $line = $line.Substring(0, @@MAXLINE@@) }
        Write-Output ($f.FullName.Replace('\', '/') + ':' + $ln + ':' + $line)
        $script:hits++
        if ($script:hits -ge @@MAXHITS@@) { $script:stop = 'hits'; return }
      }
      if (($ln % 2000) -eq 0 -and $sw.Elapsed.TotalSeconds -gt @@MAXSECS@@) { $script:stop = 'time'; return }
    }
  } catch { } finally { if ($fs) { $fs.Close() } }
}
$item = Get-Item -LiteralPath $root -Force
if (-not $item.PSIsContainer) { Scan $item }
else {
  $stack = New-Object System.Collections.Generic.Stack[string]
  $stack.Push($item.FullName)
  while ($stack.Count -gt 0 -and $script:stop -eq '') {
    $dir = $stack.Pop()
    $kids = @(Get-ChildItem -LiteralPath $dir -Force -ErrorAction SilentlyContinue)
    foreach ($c in $kids) {
      if ($script:stop -ne '') { break }
      if ($sw.Elapsed.TotalSeconds -gt @@MAXSECS@@) { $script:stop = 'time'; break }
      if ($c.PSIsContainer) {
        if (($c.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) { continue }
        if ($cdirs -contains $c.Name.ToLower()) { continue }
        $stack.Push($c.FullName)
      } else {
        if (($c.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) { continue }
        Scan $c
      }
    }
  }
}
if ($script:stop -ne '') { Write-Output ('#stopped ' + $script:stop) }
Write-Output ('#files ' + $script:files)"""

_SH_SCAN = (
    'dec() {{ printf %s "$1" | (base64 -d 2>/dev/null || base64 -D); }}; '
    'PAT=$(dec {pat}); ROOT=$(dec {root}); INC=$(dec {inc}); '
    '[ -e "$ROOT" ] || {{ echo "#missing"; exit 0; }}; '
    # build 62: a start folder (or file) that is itself a link is not followed; the real place of the start is reported
    # (#root) and the caller checks it against the machine's folders and the credential rules again
    '[ -L "$ROOT" ] && {{ echo "#symlink"; exit 0; }}; '
    'if [ -d "$ROOT" ]; then REAL=$(cd -P -- "$ROOT" 2>/dev/null && pwd -P); '
    'else REAL=$(cd -P -- "$(dirname -- "$ROOT")" 2>/dev/null && pwd -P)/$(basename -- "$ROOT"); fi; '
    'if [ "$(printf %s "$REAL" | wc -l | tr -d " ")" != 0 ]; then echo "#symlink"; exit 0; fi; '
    'echo "#root $REAL"; '
    # a time limit that also works on macOS (no `timeout` there): perl's alarm survives exec and ends grep
    'lim() {{ if command -v timeout >/dev/null 2>&1; then timeout {secs} "$@"; '
    'elif command -v perl >/dev/null 2>&1; then perl -e "alarm shift; exec @ARGV" {secs} "$@"; else "$@"; fi; }}; '
    # --null: the file name ends in a NUL byte, so a colon in a path can never be taken for the end of the name (build 62);
    # -H: a name even for a single file; -D skip: a FIFO or device given as the start can not hang grep
    'set -- -rIHn --null -D skip {ci}-m 20; '
    'if [ -n "$INC" ]; then set -- "$@" "--include=$INC"; fi; '  # first: with --include after an --exclude, grep would still take every other file
    'set -- "$@" {excl}; '
    # the group reports how grep ended (#rc) so a stop by the time limit (124 from timeout, 142 from perl's alarm) can be said
    '{{ lim grep "$@" -F -e "$PAT" -- "$ROOT" 2>/dev/null; echo "#rc $?"; }} | head -n {hits} | cut -c1-{linemax}; '
    'echo "#files-unknown"'
)


_WIN_LOADER = procs._ps_line("$ProgressPreference = 'SilentlyContinue'; & ([scriptblock]::Create([Console]::In.ReadToEnd()))")


def script(windows: bool, canon: str, pattern: str, include: str = "", case_sensitive: bool = False) -> tuple[str, bytes | None]:
    """(the ssh command line, what to send on its standard input or None) that searches `canon` for `pattern` on the machine.
    Inputs are validated by the caller (`gate`)."""
    dirs, names, sufs = _lists()
    if windows:
        body = (f"$patB = '{_b64(pattern)}'\n$rootB = '{_b64(_win_path(canon))}'\n$incB = '{_b64(include)}'\n"
                f"$cdirsB = '{_b64(chr(10).join(dirs))}'\n$cnamesB = '{_b64(chr(10).join(names))}'\n"
                f"$csufB = '{_b64(chr(10).join(sufs))}'\n$cs = {'$true' if case_sensitive else '$false'}\n")
        text = (_WIN_SCAN.replace("@@MAXFILE@@", str(MAX_FILE_BYTES)).replace("@@MAXFILES@@", str(MAX_FILES))
                .replace("@@MAXLINE@@", str(MAX_LINE_CHARS)).replace("@@MAXHITS@@", str(MAX_HITS)).replace("@@MAXSECS@@", str(MAX_SECONDS)))
        # Too long for a command line (cmd.exe stops at 8191 characters): the script goes in through standard input and a short
        # fixed loader reads and runs it. The script is plain ASCII (everything model-written inside it is base64).
        text = body + text
        text.encode("ascii")
        return _WIN_LOADER, (text + "\n").encode("ascii")
    excl = []
    for d in dirs:
        excl.append(f'"--exclude-dir={d}"')
    for n in names:
        excl.append(f'"--exclude={n}"')
    for s in sufs:
        excl.append(f'"--exclude=*{s}"')
    excl += ['"--exclude=.env*"', '"--exclude=*.env"', '"--exclude=id_*"']
    inner = _SH_SCAN.format(pat=_b64(pattern), root=_b64(canon), inc=_b64(include), secs=MAX_SECONDS, ci="" if case_sensitive else "-i ",
                            excl=" ".join(excl), hits=MAX_HITS + 1, linemax=MAX_LINE_CHARS + 60)
    if "'" in inner:
        raise ValueError("a single quote in the search script")
    return "exec sh -c '" + inner + "'", None


_HIT = re.compile(r"^([A-Za-z]:/.*?|/.*?):(\d{1,9}):(.*)$")
_HIT_NUL = re.compile(r"^(/[^\x00]*)\x00(\d{1,9}):(.*)$")  # POSIX: name, NUL, line number, colon, text
_TIME_CODES = ("124", "142")  # timeout's own exit code; the shell's code for a program ended by SIGALRM (the perl fallback)


def symlink_start(text: str) -> bool:
    """True when the POSIX script refused a start folder (or file) that is a symbolic link."""
    return "#symlink" in (text or "").replace("\r", "").split("\n")


def real_start(text: str) -> str:
    """The real place (links resolved) the POSIX script started from, or "" when it did not say."""
    for raw in (text or "").replace("\r", "").split("\n"):
        if raw.startswith("#root "):
            return raw[6:].strip()
    return ""


def parse(text: str, windows: bool, roots: list[str], under: str) -> tuple[list[tuple[str, int, str]], str, int]:
    """(hits, why the search stopped early or "", number of lines dropped). Every hit is checked again here: it must be a path
    the machine allows (inside one of its folders and inside the folder that was searched), not a credential store and not a
    .env file, otherwise it is dropped and counted."""
    hits: list[tuple[str, int, str]] = []
    stopped, dropped = "", 0
    for raw in (text or "").replace("\r", "").split("\n"):
        if not raw.strip() or raw.startswith(("#files", "#root ", "#symlink", "#missing")):
            continue
        if raw.startswith("#stopped "):
            stopped = raw.split(" ", 1)[1].strip()
            continue
        if raw.startswith("#rc "):
            if raw[4:].strip() in _TIME_CODES and not stopped:
                stopped = "time"
            continue
        m = None if windows else _HIT_NUL.match(raw)
        if m is None:
            m = _HIT.match(raw)
        if not m:
            continue
        path = m.group(1)
        if windows:
            path = "/" + path
        canon, why = rules.normalize_path(path, windows)
        if (not canon or rules.credential_path(canon) or rules.env_file(canon) or not rules.inside(canon, under, windows)
                or not any(rules.inside(canon, r, windows) for r in roots)):
            dropped += 1
            continue
        hits.append((canon, int(m.group(2)), m.group(3)))
    if len(hits) > MAX_HITS:
        hits, stopped = hits[:MAX_HITS], stopped or "hits"
    return hits, stopped, dropped
