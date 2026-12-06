"""Saved Rig Score runs: one JSON file per run in `<config home>/rigscore/`, with the full rig details.
Local only. Scores of different versions or different conditions are flagged, never merged."""

from __future__ import annotations

import json
import re
from pathlib import Path

from .interface import version_family

_ID = re.compile(r"[a-f0-9]{12}")


def folder(home: Path) -> Path:
    return Path(home) / "rigscore"


def save_result(home: Path, result: dict) -> None:
    if not _ID.fullmatch(str(result.get("id", ""))):
        raise ValueError("bad result id")
    d = folder(home)
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{result['id']}.json").write_text(json.dumps(result, indent=1), encoding="utf-8")


def load_result(home: Path, rid: str) -> dict | None:
    if not _ID.fullmatch(rid or ""):
        return None
    try:
        data = json.loads((folder(home) / f"{rid}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def delete_result(home: Path, rid: str) -> bool:
    if not _ID.fullmatch(rid or ""):
        return False
    try:
        (folder(home) / f"{rid}.json").unlink()
        return True
    except OSError:
        return False


def history(home: Path, limit: int = 100, family: str | None = None) -> list[dict]:
    """Newest first. A short row per run: id, date, headline numbers and the rig's main details. `family`
    ('v1' or 'v2') keeps only that score version; the versions are never mixed in one list."""
    rows = []
    d = folder(home)
    if not d.is_dir():
        return rows
    for p in d.glob("*.json"):
        r = load_result(home, p.stem)
        if not r:
            continue
        fam = version_family(r)
        if family and fam != family:
            continue
        rig = r.get("rig", {})
        rows.append({"id": r.get("id"), "finished": r.get("finished"), "total": r.get("total"), "sub_scores": r.get("sub_scores"),
                     "rig_score": r.get("rig_score"), "brain": r.get("brain"), "speed": r.get("speed"), "reliability": r.get("reliability"),
                     "unstable": bool(r.get("unstable")), "quick": bool(r.get("quick")), "partial": bool(r.get("partial")),
                     "family": fam, "score_version": r.get("score_version"), "model": rig.get("model"), "quant": rig.get("quant"),
                     "engine": rig.get("engine"), "context": rig.get("context"), "gpus": [g.get("name") for g in rig.get("gpus", [])]})
    rows.sort(key=lambda r: r.get("finished") or 0, reverse=True)
    return rows[:limit]


def comparable(a: dict, b: dict) -> str:
    """'' when two results may be compared; otherwise the reason they must not be."""
    if a.get("score_version") != b.get("score_version"):
        return "These results come from different score versions (for example v1 and v2). They are never compared."
    if a.get("suite") != b.get("suite"):
        return "These results come from different suites. They are never compared."
    ca, cb = (a.get("calibration") or {}).get("version"), (b.get("calibration") or {}).get("version")
    if ca != cb:
        return "These results use different reference calibrations, so their numbers are on different scales. They are not compared."
    return ""


def differences(a: dict, b: dict) -> list[str]:
    """Plain-language flags for conditions that differ between two runs."""
    out = []
    why = comparable(a, b)
    if why:
        out.append(why + " These numbers must not be compared.")
    ra, rb = a.get("rig", {}), b.get("rig", {})
    for key, text in (("context", "different context length"), ("engine", "different engine"), ("engine_version", "different engine version"),
                      ("model", "different model"), ("quant", "different quant"), ("reasoning", "different reasoning level"), ("harness", "different Trigami version"),
                      ("sampling_tag", "different sampling (deterministic or not)")):
        if ra.get(key) != rb.get(key):
            out.append(f"Conditions differ: {text} ({ra.get(key) or 'unknown'} vs {rb.get(key) or 'unknown'}).")
    ga = sorted(str(g.get("name")) for g in ra.get("gpus", []))
    gb = sorted(str(g.get("name")) for g in rb.get("gpus", []))
    if ga != gb:
        out.append("Conditions differ: different graphics cards.")
    return out
