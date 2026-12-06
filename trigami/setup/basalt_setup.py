"""One-click Basalt setup on Windows (build 38a). Basalt (github.com/jesdga/basalt, MIT) is a native inference
engine for NVIDIA Blackwell consumer cards. This module detects whether this PC can run it, plans what to fetch
and where to put it, fetches it (resumable, hash-checked), writes the engine's config and a per-user run script,
and builds the models.toml entry (wake on demand: the engine starts with the first request and stops when idle).

Everything is per user: no administrator rights, nothing written outside the folders the plan names.
Like scan.py, every outside question goes through an injectable object (`Deps`), so the tests run without a GPU,
a network, a process or a disk: the functions here are plain functions of their inputs.

Facts this module relies on (checked 2026-11-03 against a working Windows Basalt build, read only):
  * Basalt v0.1.0 and v0.2.0 have NO release assets: there are no official Windows binaries. The engine-download
    manifest (basalt_engine.json) therefore lists no files today; the working route is a local Basalt build folder
    (bin\\basalt.exe, serve\\, requirements.txt, data\\profiles).
  * basalt.exe runs `serve/` from the source folder it was BUILT in (BASALT_SOURCE_DIR is compiled in, and `basalt
    serve` changes into it), so the build folder cannot be moved after the build. `basalt serve --python PY` picks the
    interpreter (default: <source>\\.venv\\Scripts\\python.exe, else the bare name `python`); we always pass it.
  * dumpbin /dependents shows basalt.exe imports cublas64_13.dll directly, and that DLL imports cublasLt64_13.dll.
    cudart is linked statically (no cudart64_13.dll import), so only the two cuBLAS DLLs are required; the small
    cudart DLL is fetched too because it costs 0.5 MB and covers a build that links it dynamically.
    It also needs the Visual C++ runtime (MSVCP140, VCRUNTIME140, VCRUNTIME140_1), which a clean PC may lack.
  * CUDA 13 needs NVIDIA driver branch R580 or newer (CUDA Toolkit release notes, table of minimum driver versions
    for CUDA 13.x: ">= 580"; https://docs.nvidia.com/cuda/cuda-toolkit-release-notes/index.html). The archived 13.0.0
    notes (docs.nvidia.com/cuda/archive/13.0.0/cuda-toolkit-release-notes/) give Linux 580.65.06 and "N/A" for Windows,
    because from CUDA 13.0 the Windows display driver is no longer bundled with the toolkit; so the Windows check is
    the driver branch number, 580 or newer."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import zipfile
from dataclasses import dataclass, field
from importlib import resources
from pathlib import Path

from . import catalog as _catalog
from . import fit as _fit
from . import scan as _scan

GIB = 2 ** 30
FIRST_PORT = 8090
ALIAS = "qwen3.8-flash-next"
CATALOG_MODEL = "qwen3.8-flash-next-basalt"
CONTEXT = 65536
MIN_DRIVER = (580,)  # CUDA 13.x: driver branch R580 or newer (see the module docstring for the source)
MIN_DRIVER_TEXT = "580"
IDLE_MINUTES = 10
WAKE_TIMEOUT = 900

HF_REPO = "jesdga/Qwen3.8-Flash-Next-Basalt"
HF_TREE_URL = f"https://huggingface.co/api/models/{HF_REPO}/tree/main"
HF_MODEL_PAGE = f"https://huggingface.co/{HF_REPO}"
PACKS = (
    {"id": "4bit", "bits": 4, "quant": "NVFP4", "name": "4-bit (NVFP4)", "file": "Qwen3.8-FN-NVFP4-DQ6_K.basalt",
     "size": 131_681_979_197, "sha256": "177f9b70c63ecd7efd17fc705ad85a8c8253d59e4f04dd10a001b556d15fad33"},
    {"id": "3bit", "bits": 3, "quant": "IQ3_S", "name": "3-bit (IQ3_S)", "file": "Qwen3.8-FN-GSQ-RCO-IQ3_S.basalt",
     "size": 87_643_882_460, "sha256": "a09867acc927928509baca0d6ef046fae176cb7af87b9b82a8d1e3c6775ff10a"},
)
MODEL_LICENSE = ("Qwen Community License 1.0 (the model's license; read it on the model page before you download: "
                 + HF_MODEL_PAGE + ")")
NVIDIA_LICENSE = ("NVIDIA CUDA Toolkit license (the CUDA runtime and cuBLAS libraries are NVIDIA's; they are downloaded "
                  "from NVIDIA's own redistribution site, for use with Basalt on this PC only)")
DOCS_NOTE = "Help, Models"  # shipped with the app (the repo file docs/BASALT_SETUP.md is not)

CUDA_REDIST_BASE = "https://developer.download.nvidia.com/compute/cuda/redist/"
CUDA_MANIFEST = "redistrib_13.3.1.json"  # pinned to the CUDA version Basalt was tested with (v13.3.1)
CUDA_COMPONENTS = (("cuda_cudart", ("cudart64_13.dll",)), ("libcublas", ("cublas64_13.dll", "cublasLt64_13.dll")))
REQUIRED_DLLS = ("cublas64_13.dll", "cublasLt64_13.dll")
OPTIONAL_DLLS = ("cudart64_13.dll",)
VC_RUNTIME_DLLS = ("msvcp140.dll", "vcruntime140.dll", "vcruntime140_1.dll")
VC_REDIST_URL = "https://aka.ms/vs/17/release/vc_redist.x64.exe"
PIP_TIMEOUT = 1800

STEP_TEXT = {
    "space": "Checking free disk space", "cuda": "NVIDIA runtime libraries", "python": "Python environment",
    "engine": "The Basalt engine", "pack": "The model file", "config": "Writing the settings",
    "register": "Adding the model to your list", "done": "Done",
}


class SetupError(Exception):
    """A step failed in a way the user can read. The message is plain words."""


class Canceled(Exception):
    pass


class HashMismatch(SetupError):
    pass


# ---- engine manifest ---------------------------------------------------------------------------------------------
def load_engine_manifest(text: str | None = None) -> dict:
    """The engine-download manifest: {"manifest_version": 1, "version": "...", "files": [{"path", "url", "sha256",
    "size"}]}. It lists nothing for Basalt today (no official Windows release assets exist); when upstream
    publishes some, filling this file in turns the download route on without code changes."""
    if text is None:
        text = resources.files("trigami.setup").joinpath("basalt_engine.json").read_text(encoding="utf-8")
    data = json.loads(text)
    if not isinstance(data, dict) or data.get("manifest_version") != 1 or not isinstance(data.get("files"), list):
        raise SetupError("the engine manifest is malformed")
    files = []
    for f in data["files"]:
        if not isinstance(f, dict):
            raise SetupError("the engine manifest has a bad file entry")
        path, url, sha = f.get("path"), f.get("url"), str(f.get("sha256", "")).lower()
        if (not isinstance(path, str) or not path or path.startswith(("/", "\\")) or ".." in re.split(r"[\\/]", path)
                or ":" in path):
            raise SetupError("the engine manifest has an unsafe file path")
        if not isinstance(url, str) or not url.startswith("https://"):
            raise SetupError("the engine manifest needs https:// addresses")
        if not re.fullmatch(r"[0-9a-f]{64}", sha) or not isinstance(f.get("size"), int) or f["size"] <= 0:
            raise SetupError("the engine manifest needs a SHA-256 and a size for every file")
        files.append({"path": path, "url": url, "sha256": sha, "size": f["size"]})
    return {**data, "files": files}


# ---- small pure helpers ------------------------------------------------------------------------------------------
def driver_tuple(text: str | None) -> tuple:
    """'581.42' -> (581, 42); compared as numbers, never as text. Unreadable -> ()."""
    parts = re.findall(r"\d+", str(text or ""))
    return tuple(int(p) for p in parts[:3])


def blackwell_cards(scan: dict) -> list[dict]:
    """NVIDIA cards with compute capability 12.x (consumer Blackwell, sm_120). Not matched by name: datacenter
    Blackwell is 10.x and is not supported by Basalt."""
    return [g for g in scan.get("gpus", []) if g.get("vendor") == "nvidia" and int(g.get("compute_cap") or 0) == 12]


def gpu_arg(cards: list[dict]) -> str:
    idx = sorted(int(g.get("index", i)) for i, g in enumerate(cards))[:2]
    return ",".join(str(i) for i in idx) or "0"


def free_port(start: int = FIRST_PORT, is_free=None, limit: int = 200) -> int:
    """The first free local port from `start` upward (8090 may already be taken by another engine)."""
    def default(port: int) -> bool:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind(("127.0.0.1", port))
                return True
            except OSError:
                return False
    ok = is_free or default
    for port in range(start, start + limit):
        if ok(port):
            return port
    raise SetupError("no free local port was found from %d upward" % start)


def pick_drive(scan: dict, need_bytes: int) -> dict | None:
    """The fixed drive to put the big file on: one that has room, SSD before unknown before HDD, then the most free
    space. (On a PC with a big slow archive drive, free space alone would pick the slow one.)"""
    rank = {"ssd": 0, "unknown": 1, "hdd": 2}
    fits = [d for d in scan.get("disks", []) if d.get("free", 0) >= need_bytes]
    if not fits:
        return None
    return sorted(fits, key=lambda d: (rank.get(d.get("kind", "unknown"), 1), -d["free"]))[0]


def local_base(env: dict | None = None) -> Path:
    env = os.environ if env is None else env
    root = env.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(root) / "Trigami" / "basalt"


def _fwd(p: Path | str) -> str:
    return str(p).replace("\\", "/")


# ---- detection ---------------------------------------------------------------------------------------------------
def choose_pack(scan: dict, catalog: dict) -> tuple[dict | None, dict | None, list[str]]:
    """4-bit when RAM and video memory allow it, else 3-bit, judged by the same fit math as Find a model (fit.evaluate
    with native_windows=True: Basalt runs as a normal Windows program here, not inside WSL2). Returns
    (pack, fit result, notes)."""
    model = _catalog.find_model(catalog, CATALOG_MODEL)
    notes: list[str] = []
    last = None
    for pack in PACKS:
        quant = _catalog.find_quant(model, pack["quant"])
        res = _fit.evaluate(model, quant, scan, CONTEXT, kv_quant="q8_0", native_windows=True)
        last = res
        if res["fit"] in ("gpu", "offload"):
            if pack["bits"] == 3:
                notes.append("The 4-bit file would not fit this PC's memory, so the 3-bit file is chosen.")
            return pack, res, notes
    return None, last, notes


def assess(scan: dict, catalog: dict | None = None, *, vc_runtime: bool | None = None) -> dict:
    """Can this PC run Basalt? Plain-word verdict: {ok, verdict, headline, reasons[], cards[], pack, fit, driver, notes}.
    Not fitting means: no NVIDIA card, not Blackwell consumer (compute 12.x), driver older than R580, not Windows,
    or too little RAM plus video memory. The answer then points to Ollama or LM Studio."""
    catalog = catalog or _catalog.load_catalog(None)
    reasons: list[str] = []
    notes: list[str] = []
    gpus = scan.get("gpus", [])
    nv = [g for g in gpus if g.get("vendor") == "nvidia"]
    cards = blackwell_cards(scan)
    drivers = [driver_tuple(g.get("driver")) for g in cards if g.get("driver")]
    driver = min(drivers) if drivers else ()
    out: dict = {"ok": False, "pack": None, "fit": None, "cards": [], "driver": next((str(g["driver"]) for g in cards if g.get("driver")), ""),
                 "min_driver": MIN_DRIVER_TEXT, "notes": notes, "reasons": reasons, "vc_runtime": vc_runtime}
    if scan.get("os", {}).get("system") != "windows":
        reasons.append("This one-click setup is for Windows. On Linux, build Basalt from its own page.")
    if not nv:
        reasons.append("No NVIDIA graphics card was found. Basalt needs an NVIDIA RTX 50-series (Blackwell) card.")
    elif not cards:
        names = ", ".join(sorted({g["name"] for g in nv}))
        reasons.append(f"Basalt needs an NVIDIA RTX 50-series (Blackwell) card, and this PC has {names}.")
    elif not driver:
        reasons.append("The NVIDIA driver version could not be read, so it is not known whether CUDA 13 will work.")
    elif driver < MIN_DRIVER:
        reasons.append(f"The NVIDIA driver ({out['driver']}) is too old for CUDA 13, which Basalt needs. "
                       f"Update to a driver numbered {MIN_DRIVER_TEXT} or newer.")
    out["cards"] = [{"index": g.get("index"), "name": g["name"], "vram": g.get("vram_total"), "compute_cap": g.get("compute_cap")}
                    for g in cards]
    if cards and not reasons:
        pack, res, pnotes = choose_pack(scan, catalog)
        out["fit"] = res
        notes.extend(pnotes)
        if pack is None:
            reasons.append((res or {}).get("reason") or "This PC does not have enough memory for the model.")
        else:
            out["pack"] = pack
            if len(cards) > 2:
                notes.append("Basalt uses up to two cards; the first two are used.")
    ok = not reasons
    out["ok"] = ok
    out["verdict"] = "fits" if ok else "does_not_fit"
    if ok:
        p = out["pack"]
        out["headline"] = (f"This PC can run Qwen3.8-Flash-Next with Basalt: {len(cards)} Blackwell card"
                           f"{'s' if len(cards) != 1 else ''}, the {p['name']} file.")
        if vc_runtime is False:
            out["notes"].append("The Microsoft Visual C++ runtime (x64) is missing. Basalt cannot start without it; "
                                f"install it from {VC_REDIST_URL} (this one install asks for administrator approval).")
    else:
        out["headline"] = "This PC cannot run Basalt. Ollama or LM Studio are the easy way to run a model here."
        out["alternatives"] = ("Recommended models for Ollama and LM Studio are listed on the Models screen (Find a model for this PC), and the Help page 'Models' explains each engine.")
    return out


def vc_runtime_present(env: dict | None = None, exists=os.path.isfile) -> bool:
    env = os.environ if env is None else env
    sysdir = Path(env.get("SystemRoot", r"C:\Windows")) / "System32"
    return all(exists(str(sysdir / n)) for n in VC_RUNTIME_DLLS)


# ---- the local Basalt build folder -------------------------------------------------------------------------------
def check_basalt_dir(path: str | Path | None, *, exists=os.path.exists, read_bytes=None) -> dict:
    """Is this folder a usable Basalt build? It needs bin\\basalt.exe, serve\\server.py, requirements.txt and
    data\\profiles. Basalt runs from the folder it was built in, so the exe is searched for that folder's name; a
    mismatch is reported (the build was moved or copied)."""
    res = {"path": str(path or ""), "ok": False, "problems": [], "exe": "", "requirements": "", "baked_ok": None}
    if not path:
        res["problems"].append("No Basalt build folder was chosen.")
        return res
    root = Path(path)
    need = {"exe": root / "bin" / "basalt.exe", "serve": root / "serve" / "server.py",
            "requirements": root / "requirements.txt", "profiles": root / "data" / "profiles"}
    for key, p in need.items():
        if not exists(str(p)):
            res["problems"].append(f"Missing {p.relative_to(root)} in {root}.")
    if res["problems"]:
        return res
    res["exe"], res["requirements"] = str(need["exe"]), str(need["requirements"])
    try:
        data = read_bytes(str(need["exe"])) if read_bytes else need["exe"].read_bytes()
        want = _fwd(root).encode("utf-8")
        res["baked_ok"] = (b"\x00" + want.lower() + b"\x00") in data.lower()  # Windows paths ignore case
    except OSError:
        res["baked_ok"] = None
    if res["baked_ok"] is False:
        res["problems"].append("This basalt.exe was built in a different folder. Basalt runs from the folder it was "
                               "built in, so a moved or copied build will not start. Build it again here, or choose "
                               "the folder it was built in.")
    res["ok"] = not res["problems"]
    return res


# ---- CUDA libraries ----------------------------------------------------------------------------------------------
def find_cuda_dir(env: dict | None = None, extra_dirs: list[str] | None = None, isfile=os.path.isfile) -> str | None:
    """A folder that already holds the required CUDA 13 DLLs: our own, PATH, then CUDA_PATH."""
    env = os.environ if env is None else env
    dirs = list(extra_dirs or [])
    dirs += [d for d in env.get("PATH", "").split(os.pathsep) if d]
    for key, val in env.items():
        if key.upper().startswith("CUDA_PATH") and val:
            dirs += [str(Path(val) / "bin" / "x64"), str(Path(val) / "bin")]
    for d in dirs:
        if all(isfile(str(Path(d) / n)) for n in REQUIRED_DLLS):
            return d
    return None


def plan_cuda_download(manifest: dict) -> list[dict]:
    """From NVIDIA's redistrib_<version>.json: the windows-x86_64 archive (and its SHA-256) for each component."""
    out = []
    for comp, dlls in CUDA_COMPONENTS:
        info = manifest.get(comp)
        win = info.get("windows-x86_64") if isinstance(info, dict) else None
        if not isinstance(win, dict) or not win.get("relative_path") or not re.fullmatch(r"[0-9a-fA-F]{64}", str(win.get("sha256", ""))):
            raise SetupError(f"NVIDIA's list has no Windows download for {comp}.")
        rel = str(win["relative_path"])
        if ".." in rel.split("/") or rel.startswith("/"):
            raise SetupError("NVIDIA's list has an unsafe path.")
        lic = info.get("license_path")
        out.append({"component": comp, "url": CUDA_REDIST_BASE + rel, "sha256": str(win["sha256"]).lower(),
                    "size": int(win.get("size") or 0), "dlls": list(dlls), "version": str(info.get("version", "")),
                    "license_url": CUDA_REDIST_BASE + str(lic) if lic else ""})
    return out


def extract_dlls(zip_path: Path, dest: Path, wanted: tuple | list) -> list[str]:
    """Extract only the named DLLs (by base name, anywhere under bin\\) into dest. Never extractall: other members
    are ignored, and a member is written under its base name only."""
    got = []
    dest.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(zip_path) as zf:
        by_base = {}
        for info in zf.infolist():
            if info.is_dir():
                continue
            base = info.filename.replace("\\", "/").rsplit("/", 1)[-1]
            if base in wanted and "/bin/" in "/" + info.filename.replace("\\", "/"):
                by_base[base] = info
        for base in wanted:
            info = by_base.get(base)
            if info is None:
                raise SetupError(f"{base} was not in the NVIDIA archive.")
            tmp = dest / (base + ".part")
            with zf.open(info) as src, open(tmp, "wb") as out:
                shutil.copyfileobj(src, out, 1 << 20)
            os.replace(tmp, dest / base)
            got.append(base)
    return got


# ---- Python ------------------------------------------------------------------------------------------------------
def parse_py_list(text: str) -> list[str]:
    """Paths from `py -0p` output (' -V:3.12 *   C:\\...\\python.exe')."""
    out = []
    for line in (text or "").splitlines():
        m = re.search(r"([A-Za-z]:\\.*?python[w]?\.exe)\s*$", line.strip(), re.I)
        if m and not m.group(1).lower().endswith("pythonw.exe"):
            out.append(m.group(1))
    return out


def is_store_stub(path: str) -> bool:
    return "\\windowsapps\\" in path.lower().replace("/", "\\")


def python_rank(ver: tuple) -> tuple:
    """Prefer 3.12 and 3.13 (the pinned numpy has wheels there), then 3.11, 3.10, then newer. Lower sorts first."""
    order = {(3, 12): 0, (3, 13): 1, (3, 11): 2, (3, 10): 3}
    return (order.get(ver[:2], 4), -ver[1] if ver[:2] not in order else 0)


def find_python(deps: "Deps") -> dict | None:
    """The best Python 3.10+ on this PC: {path, version}. The Microsoft Store's alias stub is skipped."""
    paths = []
    paths += parse_py_list(deps.run_text(["py", "-0p"]) or "")
    paths += deps.registry_pythons()
    paths += deps.path_pythons()
    seen, found = set(), []
    for p in paths:
        key = p.lower()
        if key in seen or is_store_stub(p):
            continue
        seen.add(key)
        out = deps.run_text([p, "-I", "-c", "import sys;print('%d.%d.%d'%sys.version_info[:3])"])
        m = re.fullmatch(r"(\d+)\.(\d+)\.(\d+)", (out or "").strip())
        if m:
            ver = tuple(int(x) for x in m.groups())
            if ver >= (3, 10):
                found.append({"path": p, "version": ".".join(m.groups()), "_v": ver})
    if not found:
        return None
    found.sort(key=lambda f: (python_rank(f["_v"]), tuple(-x for x in f["_v"])))
    best = found[0]
    return {"path": best["path"], "version": best["version"]}


# ---- config, run script, registry entry --------------------------------------------------------------------------
def build_config(model_file: Path | str, port: int, gpu: str) -> dict:
    """The `basalt serve --config` file. Deliberately no control-vector keys and no paths of the author's PC."""
    return {
        "server": {"model": _fwd(model_file), "gpu": gpu, "host": "127.0.0.1", "port": int(port), "vision": "dynamic",
                   "reasoning-budget-tokens": 8192, "temperature": 0.6, "top-p": 0.95, "top-k": 20, "alias": ALIAS},
        "engine": {"max-context": CONTEXT, "kv": "int8", "expert-cache": "auto", "prefill": "auto", "resident-experts": True},
    }


def _ps(s: str | Path) -> str:
    return "'" + str(s).replace("'", "''") + "'"


def build_run_script(*, basalt_dir: Path, config: Path, python: Path, cuda_dir: str | None, log: Path) -> str:
    """The per-user PowerShell script Trigami starts (hidden window) to wake the engine. Output goes to the log file."""
    lines = [
        "# Written by Trigami (Basalt setup). Starts the Basalt engine on this PC; Trigami runs it hidden and stops it when idle.",
        "$ErrorActionPreference = 'Stop'",
    ]
    if cuda_dir:
        lines.append(f"$env:PATH = {_ps(cuda_dir)} + ';' + $env:PATH")
    lines += [
        "$env:CUDA_DEVICE_ORDER = 'PCI_BUS_ID'   # so gpu \"0,1\" in the config means the same cards nvidia-smi lists",
        f"$log = {_ps(log)}",
        "New-Item -ItemType Directory -Force -Path (Split-Path $log) | Out-Null",
        "if (Test-Path $log) { Move-Item $log ($log + '.prev') -Force }",
        f"Set-Location {_ps(basalt_dir)}",
        f"& {_ps(Path(basalt_dir) / 'bin' / 'basalt.exe')} serve --config {_ps(config)} --python {_ps(python)} *> $log",
        "",
    ]
    return "\n".join(lines)


def wake_argv(script: Path, env: dict | None = None) -> list[str]:
    env = os.environ if env is None else env
    ps = Path(env.get("SystemRoot", r"C:\Windows")) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    return [str(ps), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-WindowStyle", "Hidden",
            "-File", str(script)]


def build_registry_entry(pack: dict, port: int, script: Path, catalog: dict, *, env: dict | None = None) -> tuple[str, dict]:
    """The models.toml entry, built from the catalog entry (register.build_entry) and then set for a Basalt that
    Trigami wakes: the server's alias as the model name, this PC's free port, tool output always schema-constrained,
    no probing (the engine is asleep until the first request), and the wake fields."""
    from . import register as _register
    name, entry = _register.build_entry(
        {"source": "catalog", "model": CATALOG_MODEL, "quant": pack["quant"], "engine": "basalt", "ctx": CONTEXT,
         "name": f"qwen3.8-flash-next-{pack['bits']}bit"}, catalog)
    entry.update({
        "model": ALIAS, "base_url": f"http://127.0.0.1:{int(port)}/v1", "constrain": "always", "reasoning": "budget_tokens",
        "tool_mode": "text", "probe": False, "context_window": CONTEXT, "timeout": 900,
        "wake_start": wake_argv(script, env), "wake_idle_minutes": IDLE_MINUTES, "wake_timeout": WAKE_TIMEOUT,
    })
    return name, entry


def toml_snippet(name: str, entry: dict) -> str:
    from ..ui.store import dump_registry
    return dump_registry({"models": {name: entry}}, False)


# ---- the plan ----------------------------------------------------------------------------------------------------
@dataclass
class Deps:
    """Everything the setup asks the outside world. Tests replace the methods."""
    env: dict = field(default_factory=lambda: dict(os.environ))

    def run_text(self, argv: list[str], timeout: float = 20.0) -> str | None:
        exe = shutil.which(argv[0]) if not os.path.isabs(argv[0]) else argv[0]
        if not exe:
            return None
        try:
            res = subprocess.run([exe, *argv[1:]], capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL,
                                 creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), check=False)
        except (OSError, subprocess.SubprocessError):
            return None
        return res.stdout if res.returncode == 0 else None

    def run_stream(self, argv: list[str], on_line, cancel: threading.Event, cwd: str | None = None) -> int:
        proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                cwd=cwd, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        for line in proc.stdout:  # type: ignore[union-attr]
            on_line(line.rstrip())
            if cancel.is_set():
                proc.kill()
                raise Canceled()
        return proc.wait()

    def registry_pythons(self) -> list[str]:
        if sys.platform != "win32":
            return []
        out = []
        try:
            import winreg
            for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
                try:
                    with winreg.OpenKey(hive, r"Software\Python\PythonCore") as core:
                        for i in range(winreg.QueryInfoKey(core)[0]):
                            try:
                                with winreg.OpenKey(core, winreg.EnumKey(core, i) + r"\InstallPath") as k:
                                    exe = winreg.QueryValueEx(k, "ExecutablePath")[0]
                                    out.append(str(exe))
                            except OSError:
                                continue
                except OSError:
                    continue
        except ImportError:
            pass
        return out

    def path_pythons(self) -> list[str]:
        out = []
        for d in self.env.get("PATH", "").split(os.pathsep):
            for n in ("python.exe", "python3.exe"):
                p = Path(d) / n if d else None
                if p and p.is_file():
                    out.append(str(p))
        return out

    def free_port(self, start: int = FIRST_PORT) -> int:
        return free_port(start)

    def isfile(self, p: str) -> bool:
        return os.path.isfile(p)

    def exists(self, p: str) -> bool:
        return os.path.exists(p)

    def vc_runtime(self) -> bool:
        return vc_runtime_present(self.env)

    def disk_free(self, path: str) -> int | None:
        p = Path(path)
        while not p.exists() and p != p.parent:
            p = p.parent
        try:
            return shutil.disk_usage(str(p)).free
        except OSError:
            return None

    def fetcher(self):
        return HttpFetcher()


def make_plan(scan: dict, deps: Deps | None = None, *, catalog: dict | None = None, target: str | None = None,
              basalt_dir: str | None = None, manifest: dict | None = None, cuda_manifest: dict | None = None,
              fetch_manifests: bool = True, light: bool = False) -> dict:
    """Detect, then plan: engine source, CUDA DLLs, Python, pack, target folders, disk needed per drive, and the
    problems still in the way. Reads small files and (when fetch_manifests) NVIDIA's small JSON list; downloads
    nothing big and writes nothing."""
    deps = deps or Deps()
    catalog = catalog or _catalog.load_catalog(None)
    manifest = manifest if manifest is not None else load_engine_manifest()
    vc = deps.vc_runtime()
    verdict = assess(scan, catalog, vc_runtime=vc)
    plan: dict = {"verdict": verdict, "ok": verdict["ok"], "problems": list(verdict["reasons"]), "steps": [],
                  "licenses": [MODEL_LICENSE, NVIDIA_LICENSE], "docs": DOCS_NOTE}
    if not verdict["ok"]:
        return plan
    pack = verdict["pack"]
    # engine source
    if manifest["files"]:
        engine = {"kind": "download", "files": manifest["files"], "version": manifest.get("version", ""),
                  "bytes": sum(f["size"] for f in manifest["files"])}
        plan["basalt_dir"] = ""
    else:
        chk = check_basalt_dir(basalt_dir, exists=deps.exists)
        engine = {"kind": "local", "dir": str(basalt_dir or ""), "check": chk, "bytes": 0}
        if not chk["ok"]:
            plan["problems"].extend(["Basalt has no ready-made Windows download yet, so Trigami needs a Basalt build folder "
                                     "on this PC (bin\\basalt.exe and the repo's requirements.txt)."] if not basalt_dir else [])
            plan["problems"].extend(chk["problems"] if basalt_dir else [])
    plan["engine"] = engine
    # folders
    small = local_base(deps.env)
    need_pack = pack["size"]
    drive = None
    if target:
        base = Path(target)
    else:
        drive = pick_drive(scan, need_pack + 2 * GIB)
        base = Path(drive["drive"] + "\\Trigami\\Basalt") if drive else None
    plan["small_dir"] = str(small)
    plan["target"] = str(base) if base else ""
    plan["model_path"] = str(base / "models" / pack["file"]) if base else ""
    # disk, per drive
    needs: dict[str, int] = {}
    if base:
        needs[base.drive.upper() or str(base)[:2].upper()] = need_pack + 1 * GIB
    cuda_found = find_cuda_dir(deps.env, [str(small / "cuda")], deps.isfile)
    cuda: dict = {"found": cuda_found, "download": [], "deferred": bool(light and not cuda_found)}
    if not cuda_found and light:
        pass  # viewing the screen asks NVIDIA nothing; the list is read when you check again or start
    elif not cuda_found:
        cm = cuda_manifest
        if cm is None and fetch_manifests:
            try:
                cm = json.loads(deps.fetcher().get_text(CUDA_REDIST_BASE + CUDA_MANIFEST, limit=8 << 20))
            except Exception:
                cm = None
        if not cm:
            plan["problems"].append("NVIDIA's download list could not be read (no internet?). It is needed because "
                                    "the CUDA 13 libraries were not found on this PC.")
        else:
            cuda["download"] = plan_cuda_download(cm)
            cuda["version"] = str(cm.get("release_label", ""))
            sm = small.drive.upper() or str(small)[:2].upper()
            needs[sm] = needs.get(sm, 0) + 2 * sum(c["size"] for c in cuda["download"]) + (1 << 29)
    plan["cuda"] = cuda
    py = None if light else find_python(deps)  # light: no programs are run just because the screen was opened
    sm = small.drive.upper() or str(small)[:2].upper()
    if light:
        pass
    elif py:
        needs[sm] = needs.get(sm, 0) + int(1.5 * GIB)  # the venv, numpy and the other pinned packages
    else:
        plan["problems"].append("Python 3.10 or newer was not found. Install Python from python.org (the \"Install for "
                                "me only\" choice needs no administrator), then try again.")
    plan["python"] = {"found": py, "venv": str(small / "venv"), "deferred": bool(light)}
    plan["disk"] = []
    for letter, need in needs.items():
        free = deps.disk_free(letter + "\\")
        row = {"drive": letter, "need": need, "free": free, "ok": free is None or free >= need}
        plan["disk"].append(row)
        if not row["ok"]:
            plan["problems"].append(f"Drive {letter} needs about {need / GIB:.0f} GB free and has {free / GIB:.0f} GB.")
    if base is None:
        plan["problems"].append(f"No drive has {need_pack / GIB:.0f} GB free for the model file. Free some space or choose another folder.")
    if vc is False:
        plan["problems"].append(f"The Visual C++ runtime (x64) is missing; install it from {VC_REDIST_URL}.")
    plan["pack"] = pack
    plan["pack_url"] = f"https://huggingface.co/{HF_REPO}/resolve/main/{pack['file']}"
    plan["port"] = deps.free_port(FIRST_PORT)
    plan["gpu"] = gpu_arg(blackwell_cards(scan))
    plan["wake"] = {"idle_minutes": IDLE_MINUTES}
    plan["ready"] = (not plan["problems"]) if not light else (None if not plan["problems"] else False)
    plan["light"] = bool(light)
    return plan


# ---- downloading -------------------------------------------------------------------------------------------------
class HttpFetcher:
    """Real network access (httpx). `open(url, start)` starts a ranged GET and returns an object with .status,
    .total (the whole size when the server said), iter_bytes() and close(). Each call asks the original address again,
    because the address a redirect leads to (Hugging Face's CDN) is signed and expires."""

    def __init__(self, timeout: float = 30.0) -> None:
        import httpx
        self._httpx = httpx
        self._client = httpx.Client(timeout=timeout, follow_redirects=True, headers={"User-Agent": "Trigami-basalt-setup"})

    def get_text(self, url: str, limit: int = 4 << 20) -> str:
        r = self._client.get(url)
        r.raise_for_status()
        if len(r.content) > limit:
            raise SetupError("a list from the internet was larger than expected")
        return r.text

    def open(self, url: str, start: int = 0):
        headers = {"Range": f"bytes={start}-"} if start else {}
        req = self._client.build_request("GET", url, headers=headers)
        resp = self._client.send(req, stream=True)
        return _HttpResp(resp)


class _HttpResp:
    def __init__(self, resp) -> None:
        self._r = resp
        self.status = resp.status_code

    def iter_bytes(self, chunk: int = 1 << 20):
        try:
            yield from self._r.iter_raw(chunk)
        except Exception as exc:  # a dropped connection is a retry, not a crash
            raise ConnectionError(type(exc).__name__) from None

    def close(self) -> None:
        self._r.close()


class Progress:
    """What the screen shows. Thread-safe snapshot."""

    def __init__(self, clock=time.monotonic) -> None:
        self._lock = threading.Lock()
        self._clock = clock
        self.state = "idle"  # idle running canceled error done
        self.step = ""
        self.text = ""
        self.error = ""
        self.file = ""
        self.done = 0
        self.total = 0
        self._samples: list[tuple[float, int]] = []
        self.log: list[str] = []

    def set(self, **kw) -> None:
        with self._lock:
            for k, v in kw.items():
                setattr(self, k, v)

    def add_log(self, line: str) -> None:
        with self._lock:
            self.log.append(line[:300])
            del self.log[:-40]

    def bytes_done(self, done: int, total: int) -> None:
        now = self._clock()
        with self._lock:
            self.done, self.total = done, total
            self._samples.append((now, done))
            self._samples = [s for s in self._samples if now - s[0] <= 10.0]

    def snapshot(self) -> dict:
        with self._lock:
            rate = 0.0
            if len(self._samples) >= 2:
                (t0, b0), (t1, b1) = self._samples[0], self._samples[-1]
                if t1 > t0 and b1 >= b0:
                    rate = (b1 - b0) / (t1 - t0)
            eta = int((self.total - self.done) / rate) if rate > 0 and self.total > self.done else None
            return {"state": self.state, "step": self.step, "text": self.text, "error": self.error, "file": self.file,
                    "done": self.done, "total": self.total, "rate": int(rate), "eta_s": eta, "log": list(self.log)}


def _hash_existing(path: Path, h, progress: Progress | None, total: int, cancel: threading.Event | None, chunk: int = 8 << 20) -> int:
    n = 0
    with open(path, "rb") as f:
        while True:
            b = f.read(chunk)
            if not b:
                break
            h.update(b)
            n += len(b)
            if progress:
                progress.bytes_done(n, total)
            if cancel is not None and cancel.is_set():
                raise Canceled()
    return n


def verified_marker(final: Path) -> Path:
    return final.with_name(final.name + ".verified")


def download_file(url: str, dest: Path, *, size: int, sha256: str, fetcher, progress: Progress | None = None,
                  cancel: threading.Event | None = None, retries: int = 8, sleep=time.sleep,
                  free_bytes=None, label: str = "") -> Path:
    """Fetch `url` into `dest`: resumable (a .part file and an HTTP Range request), retried with a growing pause,
    and checked against `sha256`. A wrong hash deletes the part and raises HashMismatch. Cancel keeps the part so a
    later call resumes it. Space is checked first. If dest already exists and was verified, nothing is fetched."""
    dest = Path(dest)
    part = dest.with_name(dest.name + ".part")
    sha256 = sha256.lower()
    dest.parent.mkdir(parents=True, exist_ok=True)
    label = label or dest.name
    if progress:
        progress.set(file=label)
    marker = verified_marker(dest)
    if dest.is_file() and dest.stat().st_size == size:
        try:
            if marker.is_file() and marker.read_text().split() == [str(size), str(dest.stat().st_mtime_ns)]:
                if progress:
                    progress.bytes_done(size, size)
                return dest
        except OSError:
            pass
        if progress:
            progress.set(text=f"Checking {label} that is already on this PC")
        h = hashlib.sha256()
        _hash_existing(dest, h, progress, size, cancel)
        if h.hexdigest() == sha256:
            marker.write_text(f"{size} {dest.stat().st_mtime_ns}")
            return dest
        dest.unlink()
    have = part.stat().st_size if part.is_file() else 0
    if have > size:
        part.unlink()
        have = 0
    need = size - have
    free = free_bytes(str(dest.parent)) if free_bytes else shutil.disk_usage(dest.parent).free
    if free is not None and free < need + (256 << 20):
        raise SetupError(f"Not enough free space for {label}: about {need / GIB:.1f} GB are still needed and "
                         f"{free / GIB:.1f} GB are free on that drive.")
    h = hashlib.sha256()
    if have:
        if progress:
            progress.set(text=f"Checking the part of {label} already downloaded ({have / GIB:.1f} GB)")
        _hash_existing(part, h, progress, size, cancel)
        if progress:
            progress.set(text=f"Downloading {label}")
    elif progress:
        progress.set(text=f"Downloading {label}")
    last_err = ""
    attempt = 0
    while have < size:
        if cancel is not None and cancel.is_set():
            raise Canceled()
        had_at_start = have
        try:
            resp = fetcher.open(url, have)
        except Exception as exc:
            resp, last_err = None, type(exc).__name__
        if resp is not None:
            try:
                if resp.status in (401, 403, 404, 410):
                    raise SetupError(f"The download server refused {label} (error {resp.status}). Check the address on the model page.")
                if resp.status == 416:  # asked past the end: the part is wrong, start over
                    part.unlink(missing_ok=True)
                    have, h = 0, hashlib.sha256()
                    last_err = "range refused"
                elif resp.status in (200, 206):
                    if resp.status == 200 and have:  # the server ignored Range: start from zero
                        part.unlink(missing_ok=True)
                        have, h = 0, hashlib.sha256()
                        if progress:
                            progress.bytes_done(0, size)
                    have = _write_stream(resp, part, "ab" if have else "wb", h, have, size, progress, cancel)
                    last_err = "" if have >= size else "connection ended early"
                else:
                    last_err = f"HTTP {resp.status}"
            except Canceled:
                raise
            except (ConnectionError, OSError) as exc:
                if isinstance(exc, OSError) and not isinstance(exc, ConnectionError) and getattr(exc, "errno", None) == 28:
                    raise SetupError("The disk is full.") from None
                last_err = type(exc).__name__
                have = part.stat().st_size if part.is_file() else 0  # file and hash advance together, chunk by chunk
            finally:
                resp.close()
        if have >= size:
            break
        if have > had_at_start:
            attempt = 0  # it moved forward: a drop that recovers is not a failure (a 130 GB file sees many)
        attempt += 1
        if attempt > retries:
            raise SetupError(f"The download of {label} kept failing ({last_err}). It can be resumed later.")
        if progress:
            progress.set(text=f"Connection problem ({last_err}); retrying ({attempt} of {retries})")
        sleep(min(30, 2 ** min(attempt, 5)))
    if have > size:
        part.unlink(missing_ok=True)
        raise HashMismatch(f"{label} came back larger than expected, so it was deleted. Try again.")
    if progress:
        progress.set(text=f"Checking {label}")
    if h.hexdigest() != sha256:
        part.unlink(missing_ok=True)
        raise HashMismatch(f"{label} did not match its published SHA-256, so the partial file was deleted. Try again; "
                           "if it keeps happening the download source may have changed.")
    os.replace(part, dest)
    try:
        marker.write_text(f"{size} {dest.stat().st_mtime_ns}")
    except OSError:
        pass
    return dest


def _write_stream(resp, part: Path, mode: str, h, have: int, size: int, progress: Progress | None,
                  cancel: threading.Event | None) -> int:
    with open(part, mode) as f:
        for chunk in resp.iter_bytes():
            if cancel is not None and cancel.is_set():
                f.flush()
                raise Canceled()
            take = chunk
            if have + len(take) > size:
                take = take[: size - have]
            f.write(take)
            h.update(take)
            have += len(take)
            if progress:
                progress.bytes_done(have, size)
            if have >= size:
                break
    return have


# ---- running the plan --------------------------------------------------------------------------------------------
def write_files(plan: dict, scan: dict, *, python: Path, cuda_dir: str | None, basalt_dir: Path, out_dir: Path | None = None,
                catalog: dict | None = None, env: dict | None = None) -> dict:
    """Write the config, the run script and the models.toml snippet. With out_dir (a dry run) everything goes
    there; otherwise config and script go to the small folder. Returns {config, script, log, name, entry}."""
    catalog = catalog or _catalog.load_catalog(None)
    small = Path(out_dir) if out_dir else Path(plan["small_dir"])
    small.mkdir(parents=True, exist_ok=True)
    cfg_path, script_path, log = small / "basalt_config.json", small / "run-basalt.ps1", small / "logs" / "serve.log"
    cfg = build_config(plan["model_path"], plan["port"], plan["gpu"])
    cfg_path.write_text(json.dumps(cfg, indent=2) + "\n", encoding="utf-8")
    script_path.write_text(build_run_script(basalt_dir=basalt_dir, config=cfg_path, python=python, cuda_dir=cuda_dir, log=log),
                           encoding="utf-8")
    name, entry = build_registry_entry(plan["pack"], plan["port"], script_path, catalog, env=env)
    return {"config": str(cfg_path), "script": str(script_path), "log": str(log), "name": name, "entry": entry}


def register_entry(registry_path: Path, name: str, entry: dict, *, replace: bool = True) -> None:
    """Write the entry into models.toml through the same validated writer the Models screen uses (the previous file
    is kept as .bak). This is the only way the wake fields reach a registry: the model editor cannot set them."""
    from ..ui.store import read_raw_registry, write_registry
    data = read_raw_registry(registry_path)
    if name in data["models"] and not replace:
        raise SetupError(f"A model called {name} already exists.")
    data["models"][name] = entry
    write_registry(registry_path, data)


def run_setup(plan: dict, scan: dict, deps: Deps, progress: Progress, cancel: threading.Event, *, registry_path: Path | None,
              catalog: dict | None = None, sleep=time.sleep, python_runner=None) -> dict:
    """Do the plan: libraries, Python environment, engine, model file, settings, registry. Safe to run again after a
    cancel or an error: finished steps are skipped and the model file resumes. Never starts the engine."""
    catalog = catalog or _catalog.load_catalog(None)
    fetcher = deps.fetcher()
    small = Path(plan["small_dir"])
    pack = plan["pack"]
    progress.set(state="running", error="")
    try:
        # 1 space
        progress.set(step="space", text=STEP_TEXT["space"])
        # (the exact check is in download_file, which counts the part already there)
        # 2 CUDA
        cuda_dir = plan["cuda"].get("found")
        if not cuda_dir:
            progress.set(step="cuda", text=STEP_TEXT["cuda"])
            cdir = small / "cuda"
            for item in plan["cuda"]["download"]:
                zpath = small / "cuda-download" / Path(item["url"]).name
                download_file(item["url"], zpath, size=item["size"], sha256=item["sha256"], fetcher=fetcher, progress=progress,
                              cancel=cancel, sleep=sleep, free_bytes=deps.disk_free, label=item["component"])
                progress.set(text=f"Unpacking {item['component']}")
                extract_dlls(zpath, cdir, item["dlls"])
                zpath.unlink(missing_ok=True)
                verified_marker(zpath).unlink(missing_ok=True)
            cuda_dir = str(cdir)
        # 3 Python
        engine = plan["engine"]
        if engine["kind"] != "local":
            raise SetupError("Downloading the engine is not available yet: Basalt publishes no Windows release files.")
        basalt_dir = Path(engine["dir"])
        py = plan["python"]["found"]
        venv_py = Path(plan["python"]["venv"]) / "Scripts" / "python.exe"
        progress.set(step="python", text=STEP_TEXT["python"])
        req = Path(engine["check"]["requirements"])
        stamp = Path(plan["python"]["venv"]) / ".trigami-requirements"
        req_hash = hashlib.sha256(req.read_bytes()).hexdigest()
        if not (venv_py.is_file() and stamp.is_file() and stamp.read_text().strip() == req_hash):
            runner = python_runner or deps.run_stream
            if not venv_py.is_file():
                progress.set(text="Creating the Python environment")
                rc = runner([py["path"], "-m", "venv", plan["python"]["venv"]], progress.add_log, cancel)
                if rc != 0:
                    raise SetupError("Python could not create its environment (python -m venv failed). See the log lines above.")
            progress.set(text="Installing Basalt's Python packages (a few minutes)")
            rc = runner([str(venv_py), "-m", "pip", "install", "--disable-pip-version-check", "-r", str(req)], progress.add_log, cancel)
            if rc != 0:
                raise SetupError("Installing Basalt's Python packages failed. The lines above say why; a very new "
                                 "Python may lack a package, so Python 3.12 is the safest choice.")
            stamp.write_text(req_hash)
        # 4 engine (local build folder: nothing to fetch)
        progress.set(step="engine", text=STEP_TEXT["engine"])
        # 5 the model file
        progress.set(step="pack", text=STEP_TEXT["pack"])
        download_file(plan["pack_url"], Path(plan["model_path"]), size=pack["size"], sha256=pack["sha256"], fetcher=fetcher,
                      progress=progress, cancel=cancel, sleep=sleep, free_bytes=deps.disk_free, label=pack["file"])
        # 6 settings
        progress.set(step="config", text=STEP_TEXT["config"])
        files = write_files(plan, scan, python=venv_py, cuda_dir=cuda_dir, basalt_dir=basalt_dir, catalog=catalog, env=deps.env)
        # 7 registry
        progress.set(step="register", text=STEP_TEXT["register"])
        if registry_path is not None:
            register_entry(registry_path, files["name"], files["entry"])
        progress.set(state="done", step="done", text=STEP_TEXT["done"])
        return files
    except Canceled:
        progress.set(state="canceled", text="Canceled. What is downloaded so far is kept; Resume continues from there.")
        raise
    except SetupError as exc:
        progress.set(state="error", error=str(exc), text="Stopped")
        raise
    except Exception as exc:  # never leave the screen on "running"
        msg = getattr(exc, "message", "") or ""
        progress.set(state="error", error=str(msg)[:300] or f"Unexpected problem: {type(exc).__name__}", text="Stopped")
        raise


# ---- the dry run (CLI) -------------------------------------------------------------------------------------------
def describe_plan(plan: dict) -> list[str]:
    """The plan as plain text lines (terminal and tests)."""
    v = plan["verdict"]
    lines = [v["headline"]]
    for r in v["reasons"]:
        lines.append(f"  - {r}")
    for n in v.get("notes", []):
        lines.append(f"  note: {n}")
    if not plan["ok"]:
        lines.append(v.get("alternatives", ""))
        return lines
    for c in v["cards"]:
        lines.append(f"Card {c['index']}: {c['name']}, {(c['vram'] or 0) / GIB:.0f} GB, compute {c['compute_cap']}; driver {v['driver']} (needs {v['min_driver']}+)")
    p = plan["pack"]
    lines.append(f"Model file: {p['name']}, {p['size'] / 1e9:.1f} GB, sha256 {p['sha256'][:16]}...")
    lines.append(f"  from {plan['pack_url']}")
    lines.append(f"  to   {plan['model_path'] or '(no drive has room)'}")
    eng = plan["engine"]
    if eng["kind"] == "local":
        lines.append(f"Engine: local Basalt build folder {eng['dir'] or '(none chosen)'}"
                     + ("" if not eng["dir"] else (" (ok)" if eng["check"]["ok"] else " (problems below)")))
    else:
        lines.append(f"Engine: download {len(eng['files'])} files")
    cu = plan["cuda"]
    if cu["found"]:
        lines.append(f"CUDA 13 libraries: found in {cu['found']}")
    else:
        lines.append("CUDA 13 libraries: will be downloaded from NVIDIA: " + ", ".join(
            f"{c['component']} {c['version']} ({c['size'] / 1e6:.0f} MB, sha256 {c['sha256'][:12]}...)" for c in cu["download"]))
    py = plan["python"]
    lines.append(f"Python: {py['found']['path'] + ' (' + py['found']['version'] + ')' if py['found'] else 'NOT FOUND'}; environment in {py['venv']}")
    lines.append(f"Engine port: {plan['port']} (127.0.0.1), GPUs: {plan['gpu']}; wakes on the first request, stops after "
                 f"{plan['wake']['idle_minutes']} idle minutes")
    for d in plan["disk"]:
        lines.append(f"Disk {d['drive']}: needs about {d['need'] / GIB:.0f} GB, {('%.0f GB free' % (d['free'] / GIB)) if d['free'] is not None else 'free space unknown'}")
    lines.append(f"Settings and run script go to {plan['small_dir']}")
    for pr in plan["problems"]:
        lines.append(f"PROBLEM: {pr}")
    lines.append("Licenses: " + " | ".join(plan["licenses"]))
    lines.append("Ready to start." if plan.get("ready") else "Not ready yet; fix the problems above.")
    return lines


def dry_run(out_dir: Path, *, basalt_dir: str | None, target: str | None, deps: Deps | None = None, scan: dict | None = None,
            catalog: dict | None = None) -> tuple[dict, list[str]]:
    """Detect and plan; write the config, the run script and a models.toml snippet only into out_dir. No download,
    no engine start, no change to the real models.toml or to Trigami's own folders."""
    deps = deps or Deps()
    scan = scan if scan is not None else _scan.scan_hardware()  # not get_scan: that caches into the real home
    plan = make_plan(scan, deps, target=target, basalt_dir=basalt_dir, catalog=catalog)
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "scan.json").write_text(json.dumps(scan, indent=1), encoding="utf-8")
    lines = describe_plan(plan)
    if plan["ok"] and plan["engine"]["kind"] == "local":
        py = plan["python"]["found"]
        venv_py = Path(plan["python"]["venv"]) / "Scripts" / "python.exe"
        files = write_files(plan, scan, python=venv_py, cuda_dir=plan["cuda"]["found"] or str(Path(plan["small_dir"]) / "cuda"),
                            basalt_dir=Path(plan["engine"]["dir"] or "C:/Basalt"), out_dir=out_dir, catalog=catalog, env=deps.env)
        (out_dir / "models-snippet.toml").write_text(toml_snippet(files["name"], files["entry"]), encoding="utf-8")
        lines.append(f"Dry run wrote basalt_config.json, run-basalt.ps1 and models-snippet.toml to {out_dir}.")
    (out_dir / "plan.json").write_text(json.dumps(plan, indent=1, default=str), encoding="utf-8")
    (out_dir / "plan.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return plan, lines



def real_run(a, *, deps: Deps | None = None, scan: dict | None = None, catalog: dict | None = None, ask=None,
             registry_path: Path | None = None, out=print, poll_s: float = 2.0) -> int:
    """`trigami basalt-setup` without --dry-run: print the plan, ask once (with the licenses), then do it in the
    foreground. Ctrl+C cancels and keeps the partly downloaded file; running the same command again resumes."""
    deps = deps or Deps()
    catalog = catalog or _catalog.load_catalog(None)
    scan = scan if scan is not None else _scan.scan_hardware()
    cm = None
    try:
        cm = json.loads(deps.fetcher().get_text(CUDA_REDIST_BASE + CUDA_MANIFEST, limit=8 << 20))
    except Exception:
        cm = None
    plan = make_plan(scan, deps, catalog=catalog, target=a.target, basalt_dir=a.basalt_dir, cuda_manifest=cm, fetch_manifests=False)
    for line in describe_plan(plan):
        out(line)
    if not plan.get("ready"):
        return 1
    if registry_path is None:
        from ..registry import RegistryError, default_registry_path, find_registry_path
        try:
            registry_path = find_registry_path(None)
        except RegistryError:
            registry_path = default_registry_path()
    if registry_path.is_file():
        from ..registry import RegistryError, load_registry
        try:
            load_registry(registry_path)
        except RegistryError as exc:
            out(f"error: your models file has a problem, so the model could not be added to it: {exc}")
            return 1
    p = plan["pack"]
    question = (f"This downloads about {p['size'] / 1e9:.0f} GB to {plan['target']}, sets up a Python environment, and adds a model "
                f"to {registry_path}. It runs as you, with no administrator rights. By continuing you accept: "
                + " | ".join(plan["licenses"]))
    if ask is None:
        from ..cli import tty_ask_ok
        ask = tty_ask_ok
    if not ask(question):
        out("Nothing was changed.")
        return 1
    progress, cancel = Progress(), threading.Event()
    result: dict = {}

    def work() -> None:
        try:
            result["files"] = run_setup(plan, scan, deps, progress, cancel, registry_path=registry_path, catalog=catalog)
        except Exception:
            pass  # the progress object holds the plain-words state

    t = threading.Thread(target=work, daemon=True, name="basalt-setup")
    t.start()
    last = ""
    try:
        while t.is_alive():
            t.join(poll_s)
            line = progress_line(progress.snapshot())
            if line != last:
                out(line)
                last = line
    except KeyboardInterrupt:
        cancel.set()
        t.join(30)
        out("Canceled. What is downloaded so far is kept; run the same command again to resume.")
        return 130
    snap = progress.snapshot()
    if snap["state"] == "done":
        out(f"Done. The model {result['files']['name']} was added to {registry_path}. Basalt starts on your first message "
            f"and stops after {IDLE_MINUTES} idle minutes.")
        return 0
    out(f"Stopped: {snap['error'] or snap['text']}")
    return 1


def progress_line(snap: dict) -> str:
    t = snap["text"] or snap["step"]
    if snap["total"]:
        t += f" - {snap['done'] / 1e9:.1f} of {snap['total'] / 1e9:.1f} GB"
        if snap["rate"]:
            t += f" at {snap['rate'] / 1e6:.0f} MB/s"
        if snap["eta_s"] is not None:
            t += f", about {snap['eta_s'] // 60} min left"
    return t


def main(argv: list[str], **kw) -> int:
    """trigami basalt-setup [--dry-run --out DIR] [--basalt-dir DIR] [--target DIR]"""
    import argparse
    ap = argparse.ArgumentParser(prog="trigami basalt-setup", description="Run Qwen3.8-Flash-Next on this PC with Basalt.")
    ap.add_argument("--dry-run", action="store_true", help="detect and plan only; write files into --out, download nothing")
    ap.add_argument("--out", help="folder for the dry run's files")
    ap.add_argument("--basalt-dir", help="a local Basalt build folder (bin\\basalt.exe, serve\\, requirements.txt)")
    ap.add_argument("--target", help="folder for the big model file (default: the best fixed drive, <drive>:\\Trigami\\Basalt)")
    a = ap.parse_args(argv)
    if a.dry_run:
        if not a.out:
            print("error: --dry-run needs --out DIR (a folder for the files it writes)", file=sys.stderr)
            return 2
        plan, lines = dry_run(Path(a.out), basalt_dir=a.basalt_dir, target=a.target, deps=kw.get("deps"), scan=kw.get("scan"),
                              catalog=kw.get("catalog"))
        print("\n".join(lines))
        return 0 if plan["ok"] else 1
    if a.out:
        print("error: --out is only for --dry-run", file=sys.stderr)
        return 2
    return real_run(a, **kw)
