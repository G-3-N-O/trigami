"""Hardware scan (ARCHITECTURE 1.13, step 1). Read-only: it asks the operating system what is here
and never starts a model, an engine or a server. No admin rights are needed.

Every outside question goes through a `Probes` object, so the tests feed it recorded outputs
(tests/fixtures/setup) and nothing in the test run touches the real machine. The parsers are plain
functions of text.

Sizes are bytes everywhere in the result. The result is one JSON-ready dict (see `scan_hardware`)."""

from __future__ import annotations

import csv
import io
import json
import os
import platform as _platform
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

GIB = 2 ** 30
SCAN_VERSION = 1

# One PowerShell call (no profile, no window) for the things Python cannot read alone: the CPU name,
# which physical disk each drive letter lives on (SSD or HDD), and the video adapters.
WINDOWS_SCRIPT = r"""
$ErrorActionPreference='SilentlyContinue'
$disks=@{}
Get-PhysicalDisk | ForEach-Object { $disks[[string]$_.DeviceId]=[string]$_.MediaType }
$vols=@(Get-Partition | Where-Object DriveLetter | ForEach-Object { [pscustomobject]@{letter=[string]$_.DriveLetter; disk=[string]$_.DiskNumber; media=$disks[[string]$_.DiskNumber]} })
$cpu=Get-CimInstance Win32_Processor | Select-Object -First 1 Name,NumberOfCores,NumberOfLogicalProcessors
$os=Get-CimInstance Win32_OperatingSystem | Select-Object Caption,Version,TotalVisibleMemorySize,FreePhysicalMemory
$video=@(Get-CimInstance Win32_VideoController | Select-Object Name,AdapterRAM,DriverVersion)
[pscustomobject]@{cpu=$cpu; os=$os; volumes=$vols; video=$video} | ConvertTo-Json -Depth 4 -Compress
""".strip()

NVIDIA_QUERY = ("index,name,memory.total,memory.free,pcie.link.gen.current,pcie.link.gen.max,"
                "pcie.link.width.current,pcie.link.width.max,driver_version,compute_cap")
NVIDIA_FIELDS = NVIDIA_QUERY.split(",")

# WSL2 (when no .wslconfig sets it) may use half of the computer's RAM.
WSL_DEFAULT_FRACTION = 0.5


# ---- parsers (pure) -------------------------------------------------------------------------------
def _num(text: object) -> float | None:
    s = str(text).strip()
    if not s or s.startswith("[") or s.upper() in ("N/A", "NONE"):
        return None
    try:
        return float(s)
    except ValueError:
        return None


def _int(text: object) -> int | None:
    v = _num(text)
    return int(v) if v is not None else None


def parse_nvidia_smi(text: str) -> list[dict]:
    """The csv from `nvidia-smi --query-gpu=<NVIDIA_QUERY> --format=csv,noheader,nounits`.
    Fields that say [N/A] or [Not Supported] become None. Sizes are MiB in the text, bytes out."""
    gpus = []
    for row in csv.reader(io.StringIO(text or ""), skipinitialspace=True):
        if len(row) < len(NVIDIA_FIELDS):
            continue
        r = dict(zip(NVIDIA_FIELDS, (c.strip() for c in row)))
        total, free = _num(r["memory.total"]), _num(r["memory.free"])
        cc = _num(r["compute_cap"])
        gpus.append({
            "index": _int(r["index"]) if _int(r["index"]) is not None else len(gpus),
            "name": r["name"], "vendor": "nvidia",
            "vram_total": int(total * 1024 * 1024) if total else None,
            "vram_free": int(free * 1024 * 1024) if free is not None else None,
            # "current" often reads low on an idle card (the link power-saves); "max" is the real capability.
            "pcie_gen": _int(r["pcie.link.gen.current"]), "pcie_gen_max": _int(r["pcie.link.gen.max"]),
            "pcie_width": _int(r["pcie.link.width.current"]), "pcie_width_max": _int(r["pcie.link.width.max"]),
            "driver": r["driver_version"] if not r["driver_version"].startswith("[") else "",
            "compute_cap": cc, "unified": False,
        })
    return gpus


def parse_windows_json(text: str) -> dict:
    """The JSON printed by WINDOWS_SCRIPT -> {cpu_name, cores, threads, os_name, os_version, ram_total,
    ram_free, drive_kinds: {"C": "ssd"}, video: [{name, vram}]}. Missing pieces stay out."""
    try:
        data = json.loads(text)
    except (ValueError, TypeError):
        return {}
    if not isinstance(data, dict):
        return {}

    def one(x):  # PowerShell prints a single object, not a one-item list
        return x if isinstance(x, dict) else {}

    def many(x):
        return [i for i in (x if isinstance(x, list) else [x]) if isinstance(i, dict)]

    out: dict = {}
    cpu, osd = one(data.get("cpu")), one(data.get("os"))
    if cpu.get("Name"):
        out["cpu_name"] = re.sub(r"\s+", " ", str(cpu["Name"])).strip()
    if isinstance(cpu.get("NumberOfCores"), int):
        out["cores"] = cpu["NumberOfCores"]
    if isinstance(cpu.get("NumberOfLogicalProcessors"), int):
        out["threads"] = cpu["NumberOfLogicalProcessors"]
    if osd.get("Caption"):
        out["os_name"] = str(osd["Caption"]).strip()
        out["os_version"] = str(osd.get("Version", "")).strip()
    if isinstance(osd.get("TotalVisibleMemorySize"), int):  # kilobytes
        out["ram_total"] = osd["TotalVisibleMemorySize"] * 1024
    if isinstance(osd.get("FreePhysicalMemory"), int):
        out["ram_free"] = osd["FreePhysicalMemory"] * 1024
    kinds = {}
    for v in many(data.get("volumes")):
        letter = str(v.get("letter", "")).upper()
        media = str(v.get("media") or "").upper()
        if len(letter) == 1:
            kinds[letter] = "ssd" if media in ("SSD", "SCM") else "hdd" if media == "HDD" else "unknown"
    out["drive_kinds"] = kinds
    out["video"] = [{"name": str(v.get("Name", "")).strip(), "vram": v.get("AdapterRAM") if isinstance(v.get("AdapterRAM"), int) else None}
                    for v in many(data.get("video")) if v.get("Name")]
    return out


def parse_wslconfig(text: str) -> dict:
    """The [wsl2] memory= cap from a .wslconfig, in bytes, or {}. Accepts 56GB, 4096MB, 512M."""
    section = ""
    for raw in (text or "").splitlines():
        line = raw.split("#", 1)[0].split(";", 1)[0].strip()
        if not line:
            continue
        if line.startswith("[") and line.endswith("]"):
            section = line[1:-1].strip().lower()
            continue
        if section == "wsl2" and "=" in line:
            key, val = (p.strip() for p in line.split("=", 1))
            if key.lower() == "memory":
                m = re.fullmatch(r"(\d+(?:\.\d+)?)\s*([KMGT]?B?)", val, re.I)
                if m:
                    unit = {"": 1, "B": 1, "K": 1024, "KB": 1024, "M": 2 ** 20, "MB": 2 ** 20,
                            "G": GIB, "GB": GIB, "T": 2 ** 40, "TB": 2 ** 40}[m.group(2).upper()]
                    return {"memory_cap_bytes": int(float(m.group(1)) * unit)}
    return {}


def parse_meminfo(text: str) -> dict:
    out = {}
    for line in (text or "").splitlines():
        m = re.match(r"(MemTotal|MemAvailable):\s+(\d+)\s*kB", line)
        if m:
            out["ram_total" if m.group(1) == "MemTotal" else "ram_free"] = int(m.group(2)) * 1024
    return out


def parse_cpuinfo(text: str) -> dict:
    """Linux /proc/cpuinfo -> model name, thread count, AVX flags."""
    out: dict = {"threads": 0}
    flags: set[str] = set()
    for line in (text or "").splitlines():
        if line.startswith("model name") and "cpu_name" not in out:
            out["cpu_name"] = re.sub(r"\s+", " ", line.split(":", 1)[1]).strip()
        elif line.startswith("processor"):
            out["threads"] += 1
        elif line.startswith("flags") and not flags:
            flags = set(line.split(":", 1)[1].split())
    out["avx2"] = "avx2" in flags
    out["avx512"] = "avx512f" in flags
    return out


# ---- the outside world ----------------------------------------------------------------------------
class Probes:
    """Everything the scan asks the machine. Tests replace the methods."""

    def __init__(self, home: Path | None = None) -> None:
        self.home = Path(home) if home else Path.home()

    @property
    def system(self) -> str:
        return {"Windows": "windows", "Linux": "linux", "Darwin": "mac"}.get(_platform.system(), "other")

    def run(self, args: list[str], timeout: float = 15.0) -> str | None:
        exe = shutil.which(args[0])
        if exe is None:
            return None
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)  # no console flash when the GUI has no console
        try:
            res = subprocess.run([exe, *args[1:]], capture_output=True, text=True, timeout=timeout,
                                 creationflags=flags, stdin=subprocess.DEVNULL, check=False)
        except (OSError, subprocess.SubprocessError):
            return None
        return res.stdout if res.returncode == 0 else None

    def windows_json(self) -> str | None:
        return self.run(["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                         "-Command", WINDOWS_SCRIPT], timeout=30.0)

    def nvidia_csv(self) -> str | None:
        return self.run(["nvidia-smi", f"--query-gpu={NVIDIA_QUERY}", "--format=csv,noheader,nounits"])

    def read_text(self, path: str) -> str | None:
        try:
            return Path(path).read_text(encoding="utf-8", errors="replace")
        except OSError:
            return None

    def windows_ram(self) -> dict:
        import ctypes

        class MemStatus(ctypes.Structure):
            _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                        ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                        ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                        ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                        ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]
        st = MemStatus()
        st.dwLength = ctypes.sizeof(MemStatus)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(st)):
            return {"ram_total": int(st.ullTotalPhys), "ram_free": int(st.ullAvailPhys)}
        return {}

    def windows_cpu_flags(self) -> dict:
        import ctypes
        pf = ctypes.windll.kernel32.IsProcessorFeaturePresent
        return {"avx2": bool(pf(40)), "avx512": bool(pf(41))}  # PF_AVX2_INSTRUCTIONS_AVAILABLE, PF_AVX512F_...

    def fixed_drives(self) -> list[str]:
        """Local fixed drive roots on Windows (network and removable drives are skipped on purpose:
        asking a sleeping network share for its size can hang)."""
        import ctypes
        out = []
        for root in os.listdrives():
            if ctypes.windll.kernel32.GetDriveTypeW(root) == 3:
                out.append(root)
        return out

    def disk_usage(self, path: str) -> tuple[int, int] | None:
        try:
            u = shutil.disk_usage(path)
            return u.total, u.free
        except OSError:
            return None

    def wsl_distros(self) -> list[dict]:
        """WSL distributions from the registry (no wsl.exe call, nothing is started)."""
        try:
            import winreg
            out = []
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Lxss") as root:
                for i in range(winreg.QueryInfoKey(root)[0]):
                    with winreg.OpenKey(root, winreg.EnumKey(root, i)) as k:
                        try:
                            out.append({"name": str(winreg.QueryValueEx(k, "DistributionName")[0]),
                                        "version": int(winreg.QueryValueEx(k, "Version")[0])})
                        except OSError:
                            continue
            return out
        except (ImportError, OSError):
            return []

    def wsl_installed(self) -> bool:
        return Path(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "wsl.exe").is_file()


# ---- assembling -----------------------------------------------------------------------------------
def _gpu_from_apple(brand: str, ram_total: int) -> dict:
    # Metal lets the GPU use roughly three quarters of unified memory; an estimate, said so in the notes.
    return {"index": 0, "name": brand or "Apple GPU", "vendor": "apple", "vram_total": int(ram_total * 0.75),
            "vram_free": None, "pcie_gen": None, "pcie_gen_max": None, "pcie_width": None, "pcie_width_max": None,
            "driver": "", "compute_cap": None, "unified": True}


def _try(notes: list, what: str, fn, default):
    """One probe failing must never fail the scan: it becomes a note and a default."""
    try:
        return fn()
    except Exception:
        notes.append(f"Could not read {what}.")
        return default


def scan_hardware(probes: Probes | None = None, *, now: float | None = None) -> dict:
    """Ask the machine what it has. Returns:
    {version, scanned_at, os: {system, name, version}, cpu: {model, cores, threads, avx2, avx512},
     ram: {total, free}, gpus: [...], disks: [{drive, total, free, kind}], wsl: {...}, notes: [...]}"""
    p = probes or Probes()
    system = p.system
    notes: list[str] = []
    cpu: dict = {"model": "", "cores": None, "threads": None, "avx2": None, "avx512": None}
    ram: dict = {}
    gpus: list[dict] = []
    disks: list[dict] = []
    osd = {"system": system, "name": "", "version": ""}
    wsl = {"available": False, "installed": False, "version": None, "distros": [], "memory_cap_bytes": None, "cap_source": "none"}

    nv = parse_nvidia_smi(_try(notes, "the graphics cards", p.nvidia_csv, None) or "")
    gpus.extend(nv)

    if system == "windows":
        win = parse_windows_json(_try(notes, "Windows hardware details", p.windows_json, None) or "")
        if not win:
            notes.append("Windows details (disk type, CPU name) could not be read.")
        ram = _try(notes, "memory", p.windows_ram, {}) or {k: win[k] for k in ("ram_total", "ram_free") if k in win}
        flags = _try(notes, "processor features", p.windows_cpu_flags, {"avx2": None, "avx512": None})
        cpu.update(model=win.get("cpu_name", ""), cores=win.get("cores"), threads=win.get("threads"), **flags)
        osd.update(name=win.get("os_name") or "Windows", version=win.get("os_version", ""))
        kinds = win.get("drive_kinds", {})
        for root in _try(notes, "the drives", p.fixed_drives, []):
            u = p.disk_usage(root)
            letter = root[:1].upper()
            if u:
                disks.append({"drive": letter + ":", "total": u[0], "free": u[1], "kind": kinds.get(letter, "unknown")})
        if not nv:  # AMD, Intel or an NVIDIA card without nvidia-smi: names only, memory is unreliable here
            for i, v in enumerate(win.get("video", [])):
                gpus.append({"index": i, "name": v["name"], "vendor": "other", "vram_total": None, "vram_free": None,
                             "pcie_gen": None, "pcie_gen_max": None, "pcie_width": None, "pcie_width_max": None,
                             "driver": "", "compute_cap": None, "unified": False})
            if gpus:
                notes.append("No NVIDIA driver tools found, so video memory is unknown for these adapters.")
        distros = _try(notes, "WSL details", p.wsl_distros, [])
        v2 = [d for d in distros if d.get("version") == 2]
        cfg = parse_wslconfig(p.read_text(str(p.home / ".wslconfig")) or "")
        # wsl.exe ships with Windows 11 even when WSL was never set up, so only a registered version 2 distribution counts.
        exe = bool(_try(notes, "WSL details", p.wsl_installed, False))
        wsl = {"available": bool(v2), "installed": exe, "version": 2 if v2 else None,
               "distros": [d["name"] for d in distros], "memory_cap_bytes": None, "cap_source": "none"}
        if exe and not v2:
            notes.append("WSL is installed but has no Linux (WSL2) distribution yet. Running `wsl --install` adds one.")
        if wsl["available"] and ram.get("ram_total"):
            if cfg.get("memory_cap_bytes"):
                wsl.update(memory_cap_bytes=cfg["memory_cap_bytes"], cap_source="wslconfig")
            else:
                wsl.update(memory_cap_bytes=int(ram["ram_total"] * WSL_DEFAULT_FRACTION), cap_source="default")
    elif system == "linux":
        info = p.read_text("/proc/cpuinfo") or ""
        cpu.update({k: v for k, v in parse_cpuinfo(info).items() if k in ("avx2", "avx512", "threads")})
        cpu["model"] = parse_cpuinfo(info).get("cpu_name", "")
        ram = parse_meminfo(p.read_text("/proc/meminfo") or "")
        osd.update(name=_platform.system(), version=_platform.release())
        rel = p.read_text("/etc/os-release") or ""
        m = re.search(r'^PRETTY_NAME="?([^"\n]+)', rel, re.M)
        if m:
            osd["name"] = m.group(1)
        for path in (str(p.home), "/"):
            u = p.disk_usage(path)
            if u:
                disks.append({"drive": path, "total": u[0], "free": u[1], "kind": "unknown"})
                break
        wsl_flag = "microsoft" in (p.read_text("/proc/version") or "").lower()
        if wsl_flag:
            notes.append("Running inside WSL2.")
    elif system == "mac":
        mem = _int(p.run(["sysctl", "-n", "hw.memsize"]) or "")
        brand = (p.run(["sysctl", "-n", "machdep.cpu.brand_string"]) or "").strip()
        arm = (p.run(["sysctl", "-n", "hw.optional.arm64"]) or "").strip() == "1"
        ram = {"ram_total": mem} if mem else {}
        cpu.update(model=brand, cores=_int(p.run(["sysctl", "-n", "hw.physicalcpu"]) or ""),
                   threads=_int(p.run(["sysctl", "-n", "hw.logicalcpu"]) or ""),
                   avx2=None if arm else True, avx512=None if arm else False)
        osd.update(name="macOS", version=_platform.mac_ver()[0])
        if arm and mem:
            gpus.append(_gpu_from_apple(brand, mem))
            notes.append("Apple silicon shares memory between the CPU and the GPU; about three quarters is usable by the GPU (an estimate).")
        u = p.disk_usage(str(p.home))
        if u:
            disks.append({"drive": str(p.home), "total": u[0], "free": u[1], "kind": "ssd"})
    return {
        "version": SCAN_VERSION, "scanned_at": now if now is not None else time.time(), "os": osd, "cpu": cpu,
        "ram": {"total": ram.get("ram_total"), "free": ram.get("ram_free")}, "gpus": gpus, "disks": disks,
        "wsl": wsl, "notes": notes,
    }


# ---- cache ----------------------------------------------------------------------------------------
def cache_path(home: Path) -> Path:
    return Path(home) / "hardware.json"


def load_cached(home: Path) -> dict | None:
    try:
        data = json.loads(cache_path(home).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) and data.get("version") == SCAN_VERSION and "ram" in data else None


def save_cached(home: Path, scan: dict) -> None:
    try:
        p = cache_path(home)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(scan, indent=1), encoding="utf-8")
    except OSError:
        pass


def get_scan(home: Path, *, rescan: bool = False, probes: Probes | None = None) -> dict:
    """The cached scan, or a fresh one (rescan=True, or nothing cached yet). Saves what it scans."""
    if not rescan:
        cached = load_cached(home)
        if cached:
            return cached
    scan = scan_hardware(probes)
    save_cached(home, scan)
    return scan


def describe(scan: dict) -> list[str]:
    """The spec card as plain text lines (used by the terminal view and the tests)."""
    def gib(n):
        return f"{n / GIB:.1f} GiB" if n else "unknown"

    cpu, ram, osd = scan.get("cpu", {}), scan.get("ram", {}), scan.get("os", {})
    lines = [f"System: {osd.get('name', '')} {osd.get('version', '')}".strip(),
             f"CPU: {cpu.get('model') or 'unknown'} ({cpu.get('cores') or '?'} cores, {cpu.get('threads') or '?'} threads; "
             f"AVX2 {_yn(cpu.get('avx2'))}, AVX-512 {_yn(cpu.get('avx512'))})",
             f"Memory: {gib(ram.get('total'))} total, {gib(ram.get('free'))} free right now"]
    for g in scan.get("gpus", []):
        link = ""
        if g.get("pcie_width_max"):
            link = f", PCIe up to gen {g.get('pcie_gen_max') or '?'} x{g['pcie_width_max']}, now x{g.get('pcie_width') or '?'}"
        lines.append(f"GPU {g.get('index', 0)}: {g['name']}, {gib(g.get('vram_total'))}{link}")
    if not scan.get("gpus"):
        lines.append("GPU: none found (models would run on the CPU)")
    for d in scan.get("disks", []):
        lines.append(f"Drive {d['drive']}: {gib(d['free'])} free of {gib(d['total'])} ({d['kind'].upper() if d['kind'] != 'unknown' else 'type unknown'})")
    w = scan.get("wsl", {})
    if w.get("available"):
        cap = f", memory cap {gib(w['memory_cap_bytes'])} ({'from .wslconfig' if w.get('cap_source') == 'wslconfig' else 'default: half of RAM'})" if w.get("memory_cap_bytes") else ""
        lines.append(f"WSL2: available{cap}")
    elif scan.get("os", {}).get("system") == "windows":
        lines.append("WSL2: not set up yet" if w.get("installed") else "WSL2: not found")
    lines += list(scan.get("notes", []))
    return lines


def _yn(v):
    return "yes" if v else "no" if v is False else "unknown"


if __name__ == "__main__":  # python -m trigami.setup.scan
    sc = scan_hardware()
    print("\n".join(describe(sc)))
    print()
    print(json.dumps(sc, indent=1))
    sys.exit(0)
