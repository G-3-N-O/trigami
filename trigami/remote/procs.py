"""Remote process tracking (build 61, items 6a and 6b): the small scripts Trigami sends so a command it started on a network
machine can be ended there (not only cut off locally), and background jobs can be started, polled, read and stopped.

Quoting argument (for the security review): the ONLY caller-controlled text that reaches these scripts is the model's command
and the job/run id. The command is carried as base64 (characters A-Z a-z 0-9 + / =), never pasted into the script text, and
decoded on the machine; the id is a 12-digit hex token made by Trigami. A Windows script is sent as `-EncodedCommand`
(base64 of UTF-16), a POSIX one inside single quotes whose content has no single quote. Nothing else from the model, the
machine or the user is placed in a script."""

from __future__ import annotations

import base64
import re
import secrets

RID_RE = re.compile(r"[0-9a-f]{12}")
MAX_WINDOWS_LINE = 7800  # cmd.exe, the default Windows SSH shell, stops at 8191 characters
JOB_DIR_WIN = r"$env:TEMP\trigami-jobs"
JOB_DIR_SH = "$HOME/.trigami-jobs"


def new_id() -> str:
    return secrets.token_hex(6)


def _b64(text: str) -> str:
    return base64.b64encode(text.encode("utf-8")).decode("ascii")


def _check_id(rid: str) -> str:
    if not RID_RE.fullmatch(rid or ""):
        raise ValueError("bad id")
    return rid


def _ps_line(script: str) -> str:
    enc = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    return "powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass -EncodedCommand " + enc


# ---- the command Trigami runs in the foreground, tracked --------------------------------------------------
_WIN_PREAMBLE = r"""$ErrorActionPreference = 'Stop'
$d = Join-Path $env:TEMP 'trigami-jobs'
New-Item -ItemType Directory -Force -Path $d | Out-Null
"""

# Runs `$cmd` the way the machine's SSH server would (its configured default shell, else cmd.exe), keeping the child's
# standard streams, and records this process's id and start time so a later kill can tell it from a recycled id.
# Build 62: PowerShell, as the machine's SSH shell, flattens every failing program's exit code to 1 (robocopy 8 and 16, cmd /c
# exit 3 all arrive as 1), twice: in the shell this script starts (the line added after the command passes the program's code
# on) and in the shell sshd starts around this whole script. So the script also prints the real code as a last line,
# `#trigami-exit <id> <code>`, which `Transport.run_tracked` reads and takes off the output (see ssh.EXIT_MARK).
_WIN_RUN_BODY = r"""$self = Get-Process -Id $PID
Set-Content -LiteralPath (Join-Path $d ($rid + '.pid')) -Value ([string]$PID + ' ' + [string]$self.StartTime.Ticks) -Encoding ascii
$cmd = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($b64))
$shell = $null
try { $shell = (Get-ItemProperty -Path 'HKLM:\SOFTWARE\OpenSSH' -ErrorAction Stop).DefaultShell } catch { }
$psi = New-Object System.Diagnostics.ProcessStartInfo
if ($shell -and $shell -match '(?i)(powershell|pwsh)(\.exe)?$') {
  $psi.FileName = $shell
  $psi.Arguments = '-NoProfile -NonInteractive -EncodedCommand ' + [Convert]::ToBase64String([Text.Encoding]::Unicode.GetBytes($cmd + [Environment]::NewLine + 'if (-not $?) { if ($LASTEXITCODE) { exit $LASTEXITCODE } else { exit 1 } }'))
} elseif ($shell -and $shell -notmatch '(?i)cmd(\.exe)?$') {
  $psi.FileName = $shell
  $psi.Arguments = '-c "' + $cmd.Replace('\', '\\').Replace('"', '\"') + '"'
} else {
  $psi.FileName = Join-Path $env:WINDIR 'System32\cmd.exe'
  $psi.Arguments = '/d /s /c "' + $cmd + '"'
}
$psi.UseShellExecute = $false
$p = [System.Diagnostics.Process]::Start($psi)
$p.WaitForExit()
$code = $p.ExitCode
Remove-Item -LiteralPath (Join-Path $d ($rid + '.pid')) -ErrorAction SilentlyContinue
[Console]::Out.Write([Environment]::NewLine + '#trigami-exit ' + $rid + ' ' + $code + [Environment]::NewLine)
exit $code"""

_SH_RUN = (
    'd="$HOME/.trigami-jobs"; mkdir -p "$d"; echo $$ > "$d/{rid}.pid"; '
    'CMD=$(printf %s {b64} | (base64 -d 2>/dev/null || base64 -D)); '
    '"${{SHELL:-/bin/sh}}" -c "$CMD"; rc=$?; rm -f "$d/{rid}.pid"; exit $rc'
)


def wrap_run(windows: bool, rid: str, command: str) -> str | None:
    """The ssh command line that runs `command` tracked under `rid`; None when it would be too long for the Windows shell."""
    _check_id(rid)
    b64 = _b64(command)
    if windows:
        script = f"$rid = '{rid}'\n$b64 = '{b64}'\n" + _WIN_PREAMBLE + _WIN_RUN_BODY
        line = _ps_line(script)
        return line if len(line) <= MAX_WINDOWS_LINE else None
    return "exec sh -c '" + _SH_RUN.format(rid=rid, b64=b64) + "'"


# ---- ending it -----------------------------------------------------------------------------------------
_WIN_KILL = r"""$ErrorActionPreference = 'Stop'
$f = Join-Path (Join-Path $env:TEMP 'trigami-jobs') ($rid + '.pid')
if (-not (Test-Path -LiteralPath $f)) { Write-Output 'gone'; exit 0 }
$parts = (Get-Content -LiteralPath $f -TotalCount 1).Trim().Split(' ')
$procId = [int]$parts[0]
$p = Get-Process -Id $procId -ErrorAction SilentlyContinue
if ($p -and ([string]$p.StartTime.Ticks) -eq $parts[1]) {
  & taskkill.exe /F /T /PID $procId | Out-Null
  Start-Sleep -Milliseconds 700
  if (Get-Process -Id $procId -ErrorAction SilentlyContinue) { Write-Output ('alive ' + $procId); exit 0 }
  Remove-Item -LiteralPath $f -ErrorAction SilentlyContinue
  Write-Output ('ended ' + $procId)
} else {
  Remove-Item -LiteralPath $f -ErrorAction SilentlyContinue
  Write-Output 'gone'
}"""

_SH_KILL = (
    'f="$HOME/.trigami-jobs/{rid}.pid"; [ -f "$f" ] || {{ echo gone; exit 0; }}; p=$(cat "$f"); '
    'if ps -o command= -p "$p" 2>/dev/null | grep -q {rid}; then '
    'kill -TERM -- "-$p" 2>/dev/null; sleep 1; kill -KILL -- "-$p" 2>/dev/null; sleep 1; '
    'if kill -0 "$p" 2>/dev/null; then echo "alive $p"; else rm -f "$f"; echo "ended $p"; fi; '
    'else rm -f "$f"; echo gone; fi'
)


def kill_run(windows: bool, rid: str) -> str:
    _check_id(rid)
    if windows:
        return _ps_line(f"$rid = '{rid}'\n" + _WIN_KILL)
    return "exec sh -c '" + _SH_KILL.format(rid=rid) + "'"


def parse_end(text: str) -> str:
    """What the kill script said: "ended <pid>", "alive <pid>", "gone" (it had already finished) or "" (no answer)."""
    for line in (text or "").splitlines():
        m = re.fullmatch(r"\s*(ended|alive)\s+(\d{1,10})\s*", line) or re.fullmatch(r"\s*(gone)\s*()", line)
        if m:
            return f"{m.group(1)} {m.group(2)}".strip()
    return ""


# ---- background jobs (item 6a) -------------------------------------------------------------------------
MAX_JOB_COMMAND = 400  # the Windows wrapper carries the command inside a script inside a command line of at most 8191 characters (1000 before build 62 moved job start to WMI)
MAX_TAIL = 200

# The detached half: runs the command like _WIN_RUN_BODY does, but with its output going to files and the exit code recorded.
_WIN_JOB_INNER = r"""$ErrorActionPreference = 'Stop'
$rid = 'RID_HERE'
$d = 'DIR_HERE'
$self = Get-Process -Id $PID
Set-Content -LiteralPath (Join-Path $d ($rid + '.pid')) -Value ([string]$PID + ' ' + [string]$self.StartTime.Ticks) -Encoding ascii
$cmd = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('B64_HERE'))
$shell = $null
try { $shell = (Get-ItemProperty -Path 'HKLM:\SOFTWARE\OpenSSH' -ErrorAction Stop).DefaultShell } catch { }
if ($shell -and $shell -match '(?i)(powershell|pwsh)(\.exe)?$') { $exe = $shell; $arg = '-NoProfile -NonInteractive -EncodedCommand ' + [Convert]::ToBase64String([Text.Encoding]::Unicode.GetBytes($cmd + [Environment]::NewLine + 'if (-not $?) { if ($LASTEXITCODE) { exit $LASTEXITCODE } else { exit 1 } }')) }
elseif ($shell -and $shell -notmatch '(?i)cmd(\.exe)?$') { $exe = $shell; $arg = '-c "' + $cmd.Replace('\', '\\').Replace('"', '\"') + '"' }
else { $exe = Join-Path $env:WINDIR 'System32\cmd.exe'; $arg = '/d /s /c "' + $cmd + '"' }
$p = Start-Process -FilePath $exe -ArgumentList $arg -RedirectStandardOutput (Join-Path $d ($rid + '.out')) -RedirectStandardError (Join-Path $d ($rid + '.err')) -WindowStyle Hidden -PassThru -Wait
Set-Content -LiteralPath (Join-Path $d ($rid + '.code')) -Value ([string]$p.ExitCode) -Encoding ascii
Remove-Item -LiteralPath (Join-Path $d ($rid + '.pid')) -ErrorAction SilentlyContinue
"""

# Windows OpenSSH ends every process of an ssh session when the session closes, a Start-Process child included, so a job started
# that way died the moment the script returned (found by the real-sshd test, build 62). A process made through WMI belongs to
# the WMI service, not to the session, and lives on; Start-Process stays as the fallback where WMI is refused. (No comments
# inside the script text: the whole script travels in one command line.)
_WIN_JOB_START = r"""$ErrorActionPreference = 'Stop'
$d = Join-Path $env:TEMP 'trigami-jobs'
New-Item -ItemType Directory -Force -Path $d | Out-Null
$inner = $tpl.Replace('RID_HERE', $rid).Replace('B64_HERE', $b64).Replace('DIR_HERE', $d.Replace("'", "''"))
$enc = [Convert]::ToBase64String([Text.Encoding]::Unicode.GetBytes($inner))
$ps = Join-Path $env:WINDIR 'System32\WindowsPowerShell\v1.0\powershell.exe'
$a = '-NoProfile -NonInteractive -ExecutionPolicy Bypass -EncodedCommand ' + $enc
$n = $null
try { $r = Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments @{ CommandLine = ('"' + $ps + '" ' + $a) }; if ($r.ReturnValue -eq 0) { $n = $r.ProcessId } } catch { }
if ($null -eq $n) { $n = (Start-Process -FilePath $ps -ArgumentList $a -WindowStyle Hidden -PassThru).Id }
Write-Output ('started ' + $n)"""

_SH_JOB_START = (
    'umask 077; d="$HOME/.trigami-jobs"; mkdir -p "$d"; '
    'CMD=$(printf %s {b64} | (base64 -d 2>/dev/null || base64 -D)); export CMD d; '
    'if command -v setsid >/dev/null 2>&1; then L="setsid"; else L="perl -MPOSIX -e POSIX::setsid();exec(@ARGV)"; fi; '
    'nohup $L sh -c \'echo $$ > "$d/{rid}.pid"; "${{SHELL:-/bin/sh}}" -c "$CMD" > "$d/{rid}.out" 2> "$d/{rid}.err"; '
    'echo $? > "$d/{rid}.code"; rm -f "$d/{rid}.pid"\' </dev/null >/dev/null 2>&1 & '
    'sleep 1; echo "started $(cat "$d/{rid}.pid" 2>/dev/null)"'
)


def job_start(windows: bool, rid: str, command: str) -> str | None:
    """The ssh command line that starts `command` as a background job `rid`; None when the command is too long for a job."""
    _check_id(rid)
    if len(command) > MAX_JOB_COMMAND:
        return None
    b64 = _b64(command)
    if windows:
        tpl = _WIN_JOB_INNER
        tpl_literal = tpl.replace("'", "''")
        script = f"$rid = '{rid}'\n$b64 = '{b64}'\n$tpl = '{tpl_literal}'\n" + _WIN_JOB_START
        line = _ps_line(script)
        return line if len(line) <= MAX_WINDOWS_LINE else None
    inner = _SH_JOB_START.format(rid=rid, b64=b64)
    return "exec sh -c '" + inner.replace("'", "'\\''") + "'"


_WIN_STATUS = r"""$ErrorActionPreference = 'Stop'
$d = Join-Path $env:TEMP 'trigami-jobs'
$pf = Join-Path $d ($rid + '.pid'); $of = Join-Path $d ($rid + '.out'); $ef = Join-Path $d ($rid + '.err'); $cf = Join-Path $d ($rid + '.code')
$state = 'unknown'
if (Test-Path -LiteralPath $pf) {
  $parts = (Get-Content -LiteralPath $pf -TotalCount 1).Trim().Split(' ')
  $p = Get-Process -Id ([int]$parts[0]) -ErrorAction SilentlyContinue
  if ($p -and ([string]$p.StartTime.Ticks) -eq $parts[1]) { $state = 'running' }
}
if ($state -eq 'unknown') {
  if (Test-Path -LiteralPath $cf) { $state = 'finished ' + (Get-Content -LiteralPath $cf -TotalCount 1).Trim() }
  elseif (Test-Path -LiteralPath $of) { $state = 'stopped' }
  else { $state = 'missing' }
}
Write-Output ('state ' + $state)
Write-Output '--- output ---'
if (Test-Path -LiteralPath $of) { Get-Content -LiteralPath $of -Tail $tail }
Write-Output '--- errors ---'
if (Test-Path -LiteralPath $ef) { Get-Content -LiteralPath $ef -Tail $tail }"""

_SH_STATUS = (
    'd="$HOME/.trigami-jobs"; f="$d/{rid}"; st=unknown; '
    'if [ -f "$f.pid" ]; then p=$(cat "$f.pid"); if ps -o command= -p "$p" 2>/dev/null | grep -q {rid}; then st=running; fi; fi; '
    'if [ "$st" = unknown ]; then if [ -f "$f.code" ]; then st="finished $(cat "$f.code")"; elif [ -f "$f.out" ]; then st=stopped; else st=missing; fi; fi; '
    'echo "state $st"; echo "--- output ---"; [ -f "$f.out" ] && tail -n {tail} "$f.out"; '
    'echo "--- errors ---"; [ -f "$f.err" ] && tail -n {tail} "$f.err"; true'
)


def job_status(windows: bool, rid: str, tail: int = 50) -> str:
    _check_id(rid)
    tail = max(1, min(int(tail), MAX_TAIL))
    if windows:
        return _ps_line(f"$rid = '{rid}'\n$tail = {tail}\n" + _WIN_STATUS)
    return "exec sh -c '" + _SH_STATUS.format(rid=rid, tail=tail) + "'"


def parse_status(text: str) -> tuple[str, str]:
    """(state words, the rest). State: "running", "finished <exit code>", "stopped", "missing" or "unknown"."""
    lines = (text or "").replace("\r", "").split("\n")
    state = "unknown"
    for i, line in enumerate(lines):
        m = re.fullmatch(r"state (running|finished -?\d{1,10}|stopped|missing|unknown)\s*", line)
        if m:
            state = m.group(1)
            return state, "\n".join(lines[i + 1:]).strip("\n")
    return state, ""


def job_stop(windows: bool, rid: str) -> str:
    return kill_run(windows, rid)


# ---- removing a finished job's files (item 7e) ---------------------------------------------------------------------
_WIN_JOB_CLEAN = r"""$ErrorActionPreference = 'Stop'
$d = Join-Path $env:TEMP 'trigami-jobs'
$pf = Join-Path $d ($rid + '.pid')
if (Test-Path -LiteralPath $pf) {
  $parts = (Get-Content -LiteralPath $pf -TotalCount 1).Trim().Split(' ')
  $p = Get-Process -Id ([int]$parts[0]) -ErrorAction SilentlyContinue
  if ($p -and ([string]$p.StartTime.Ticks) -eq $parts[1]) { Write-Output 'busy'; exit 0 }
}
$n = 0
foreach ($e in 'pid', 'out', 'err', 'code') {
  $f = Join-Path $d ($rid + '.' + $e)
  if (Test-Path -LiteralPath $f) { Remove-Item -LiteralPath $f -Force; $n++ }
}
Write-Output ('removed ' + $n)"""

_SH_JOB_CLEAN = (
    'd="$HOME/.trigami-jobs"; f="$d/{rid}"; '
    'if [ -f "$f.pid" ]; then p=$(cat "$f.pid"); if ps -o command= -p "$p" 2>/dev/null | grep -q {rid}; then echo busy; exit 0; fi; fi; '
    'n=0; for e in pid out err code; do if [ -f "$f.$e" ]; then rm -f "$f.$e"; n=$((n+1)); fi; done; echo "removed $n"'
)


def job_clean(windows: bool, rid: str) -> str:
    """The ssh command line that removes the files of job `rid` (only those four names, only in Trigami's own folder) unless it is still running."""
    _check_id(rid)
    if windows:
        return _ps_line(f"$rid = '{rid}'\n" + _WIN_JOB_CLEAN)
    return "exec sh -c '" + _SH_JOB_CLEAN.format(rid=rid) + "'"


def parse_clean(text: str) -> str:
    """"busy", "removed <n>" or "" (no answer)."""
    for line in (text or "").splitlines():
        m = re.fullmatch(r"\s*(busy)\s*()", line) or re.fullmatch(r"\s*(removed)\s+(\d{1,3})\s*", line)
        if m:
            return f"{m.group(1)} {m.group(2)}".strip()
    return ""
