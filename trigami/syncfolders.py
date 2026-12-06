"""OneDrive and SharePoint through the folders the OneDrive app already syncs (1.22.0). Read only: nothing here changes OneDrive.

Found the way the OneDrive app records them:
  Windows  the OneDrive, OneDriveConsumer and OneDriveCommercial environment variables, and HKCU\\Software\\SyncEngines\\Providers\\OneDrive\\*
           (values MountPoint, UrlNamespace, LibraryType: "personal" or "mysite" is a person's own OneDrive, anything else is a SharePoint or
           team library)
  Mac      ~/Library/CloudStorage/OneDrive-*  (a name with SharedLibraries is a folder of SharePoint libraries)
Every function takes its environment, registry reader and home folder as arguments so the tests use fake data and never the real profile."""

from __future__ import annotations

import os
import sys
import threading
import time
from pathlib import Path
from typing import Callable

from .places import Place, PlaceError, SaveResult, unique_name

REG_PATH = r"Software\SyncEngines\Providers\OneDrive"
PERSONAL_TYPES = ("personal", "mysite")
HYDRATE_SECONDS = 30.0
# Windows file attributes of a cloud placeholder whose content is not on this computer.
_RECALL = 0x400000 | 0x40000 | 0x1000  # RECALL_ON_DATA_ACCESS, RECALL_ON_OPEN, OFFLINE


def read_registry() -> list[dict]:
    """The sync roots under HKCU\\...\\SyncEngines\\Providers\\OneDrive as a list of {value name: data}. [] off Windows or on any problem."""
    if sys.platform != "win32":
        return []
    out: list[dict] = []
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, REG_PATH) as root:
            i = 0
            while True:
                try:
                    sub = winreg.EnumKey(root, i)
                except OSError:
                    break
                i += 1
                try:
                    with winreg.OpenKey(root, sub) as k:
                        vals, j = {}, 0
                        while True:
                            try:
                                name, data, _t = winreg.EnumValue(k, j)
                            except OSError:
                                break
                            j += 1
                            if isinstance(data, str):
                                vals[name] = data
                        out.append(vals)
                except OSError:
                    continue
    except OSError:
        return []
    return out


def _is_dir(p: str) -> bool:
    try:
        return bool(p) and Path(p).is_dir()
    except OSError:
        return False


def _norm(p: str) -> str:
    return os.path.normcase(os.path.normpath(p))


def synced_places(env: dict | None = None, registry: Callable[[], list[dict]] | None = None, home: str | Path | None = None,
                  platform: str | None = None) -> list[Place]:
    """The OneDrive and SharePoint folders synced on this computer, as Places (kind onedrive or sharepoint, backend local).
    Works when there are none: an empty list."""
    env = os.environ if env is None else env
    registry = read_registry if registry is None else registry
    platform = platform or sys.platform
    home_p = Path(home) if home is not None else Path.home()
    places: list[Place] = []
    seen: set[str] = set()

    def add(name: str, kind: str, root: str, shared: bool, detail: str = "") -> None:
        if not _is_dir(root) or _norm(root) in seen:
            return
        seen.add(_norm(root))
        names = {p.name.lower() for p in places}
        label, n = name, 2
        while label.lower() in names:
            label, n = f"{name} ({n})", n + 1
        places.append(Place(label, kind, "local", str(root), shared, detail))

    if platform == "win32":
        try:
            rows = registry() or []
        except Exception:  # noqa: BLE001
            rows = []
        for row in rows:
            mount = str(row.get("MountPoint", "")).strip()
            if not mount:
                continue
            url = str(row.get("UrlNamespace", "") or row.get("WebUrl", ""))
            ltype = str(row.get("LibraryType", "")).lower()
            personal = ltype in PERSONAL_TYPES or (not ltype and "/personal/" in url.lower())
            base = Path(mount).name
            if personal:
                add(base if base.lower().startswith("onedrive") else f"OneDrive - {base}", "onedrive", mount, False, url)
            else:
                add(f"SharePoint: {base}", "sharepoint", mount, True, url)
        for var in ("OneDriveCommercial", "OneDriveConsumer", "OneDrive"):  # the variables name personal OneDrives
            val = str(env.get(var, "")).strip()
            if val:
                base = Path(val).name
                add(base if base.lower().startswith("onedrive") else f"OneDrive - {base}", "onedrive", val, False)
    else:
        cloud = home_p / "Library" / "CloudStorage"
        try:
            entries = sorted(cloud.iterdir()) if cloud.is_dir() else []
        except OSError:
            entries = []
        for e in entries:
            if not e.name.startswith("OneDrive-") or not e.is_dir():
                continue
            rest = e.name[len("OneDrive-"):]
            if rest.startswith("SharedLibraries"):
                try:
                    libs = sorted(x for x in e.iterdir() if x.is_dir() and not x.name.startswith("."))
                except OSError:
                    libs = []
                for lib in libs:
                    add(f"SharePoint: {lib.name}", "sharepoint", str(lib), True)
            else:
                add(f"OneDrive - {rest}" if rest != "Personal" else "OneDrive", "onedrive", str(e), False)
    return places


def places_text(places: list[Place]) -> str:
    """The short list for the model's tool description or a tool reply."""
    if not places:
        return "none found (OneDrive is not synced on this computer)"
    return "; ".join(f"\"{p.name}\"" + (" (shared with a team)" if p.shared else "") for p in places)


def is_placeholder(path: str | Path) -> bool:
    """True for a OneDrive online-only file whose content is not on this computer (Windows)."""
    try:
        return bool(getattr(os.stat(path), "st_file_attributes", 0) & _RECALL)
    except OSError:
        return False


def hydrate(path: str | Path, seconds: float = HYDRATE_SECONDS, *, placeholder=is_placeholder, touch=None) -> None:
    """Make an online-only file available: reading it makes OneDrive download it. Waits up to `seconds`; PlaceError with a plain
    message when it does not finish. A file that is already here returns at once."""
    if not placeholder(path):
        return
    err: list[BaseException] = []

    def pull() -> None:
        try:
            if touch is not None:
                touch(path)
                return
            with open(path, "rb") as fh:
                while fh.read(1 << 20):
                    pass
        except OSError as exc:
            err.append(exc)

    th = threading.Thread(target=pull, daemon=True)
    th.start()
    th.join(seconds)
    if th.is_alive() or err or placeholder(path):
        name = Path(path).name
        raise PlaceError(f"'{name}' is stored only online in OneDrive and did not finish downloading in {int(seconds)} seconds. "
                         "Ask the person to right-click it in File Explorer and choose \"Always keep on this device\", then try again.")


class LocalWriter:
    """Saves into a local folder (a synced OneDrive or SharePoint folder, or any folder). Never replaces an existing file: a name already
    taken, or a file that is open or locked, gives "Name (2).xlsx" and a note saying so."""

    def __init__(self, place: Place):
        self.place = place

    def save(self, filename: str, data: bytes, subfolder: str = "") -> SaveResult:
        root = Path(self.place.root)
        if not root.is_dir():
            raise PlaceError(f"the folder for '{self.place.name}' is not available right now")
        folder = (root / subfolder) if subfolder else root
        try:
            real_root, real_folder = root.resolve(), folder.resolve()
            real_folder.relative_to(real_root)
        except (OSError, ValueError):
            raise PlaceError("the folder must stay inside the place") from None
        try:
            folder.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise PlaceError(f"could not make the folder '{subfolder}' in '{self.place.name}' ({type(exc).__name__})") from None
        notes: list[str] = []
        final = unique_name(folder, filename)
        if final != filename:
            notes.append(f"'{filename}' was already there, so it was saved as '{final}' (an existing file is never replaced)")
        tmp = folder / f".{final}.trigami-tmp-{os.getpid()}"
        try:
            tmp.write_bytes(data)
            for _ in range(50):
                try:
                    os.link(tmp, folder / final)  # fails when the name is taken: never replaces
                    break
                except FileExistsError:
                    nxt = unique_name(folder, filename)
                    notes.append(f"'{final}' appeared while saving, so it was saved as '{nxt}'")
                    final = nxt
                except OSError:  # a file system without hard links: a plain exclusive create
                    with open(folder / final, "xb") as fh:
                        fh.write(data)
                    break
            else:
                raise PlaceError("could not find a free file name")
        except PermissionError:
            raise PlaceError(f"no permission to save in '{self.place.name}'") from None
        except OSError as exc:
            raise PlaceError(f"could not save in '{self.place.name}' ({type(exc).__name__})") from None
        finally:
            try:
                tmp.unlink()
            except OSError:
                pass
        if self.place.shared:
            notes.append(f"this folder is shared: everyone with access to {self.place.name} can see the file once OneDrive syncs it")
        return SaveResult(str(folder / final), final, notes)
