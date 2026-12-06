"""Plain-text cards for `/rig` and `/setup` in the terminal view (ARCHITECTURE 1.15). Pure functions of
what the GUI API already returns, so the terminal and the window say the same things."""

from __future__ import annotations


def _gb(n) -> str:
    return f"{n / 1e9:.0f} GB" if n else "?"


def rig_card(rig: dict, scan_lines: list[str] | None, last: dict | None) -> str:
    lab = rig.get("labels", {})
    lines = [f"{lab.get('screen', 'My rig')}", "",
             f"  Head (model):    {rig['model']['label']}",
             f"  Heart (engine):  {rig['engine']['label']}",
             f"  Body (harness):  {rig['harness']['label']}"]
    if not rig.get("configured"):
        lines += ["", "No model is set up yet. Type /setup to find one for this PC."]
    if scan_lines:
        lines += ["", "This PC:"] + [f"  {x}" for x in scan_lines]
    else:
        lines += ["", "This PC: not scanned yet. Type /setup to scan (read-only)."]
    if last:
        lines += ["", f"Last {lab.get('score', 'Rig Score')}: Rig Score {last.get('rig_score')}, Brain {last.get('brain')}, Speed {last.get('speed')}"
                  f" ({last.get('score_version', '')}, provisional reference). Type /rig score to run it again."]
    return "\n".join(lines)


def setup_overview(scan_lines: list[str], engines: dict, picks: dict, found: dict) -> str:
    lines = ["Model & engine setup (nothing is downloaded or started by this)", "", "This PC:"] + [f"  {x}" for x in scan_lines]
    rec = next((e for e in engines["engines"] if e["id"] == engines["recommended"]), None)
    if rec:
        lines += ["", f"Best engine for this PC: {rec['name']}"] + [f"  - {r}" for r in rec["reasons"]]
    easy = next((e for e in engines["engines"] if e["id"] == engines["easiest"] and e["id"] != engines["recommended"]), None)
    if easy:
        lines.append(f"Easiest to start with: {easy['name']} ({easy['pros']})")
    lines += ["", f"Starter picks for: {picks['tier_title']}"]
    for i, p in enumerate(picks["picks"], 1):
        sp = (p.get("speed") or {}).get("text", "")
        lines.append(f"  {i}. {p['title']}: {p['name']} {p['label']}, {p['label_fit'].lower()}, {_gb(p['size_bytes'])}" + (f", {sp}" if sp else ""))
    if not picks["picks"]:
        lines.append("  Nothing in the catalog fits this PC at this context length.")
    existing = existing_list(found)
    if existing:
        lines += ["", "Already on this PC (no download needed):"] + [f"  e{i}. {kind}: {name}" for i, (kind, name) in enumerate(existing, 1)]
    elif found.get("ollama", {}).get("found") or found.get("lmstudio", {}).get("found"):
        lines += ["", "Found Ollama or LM Studio, but no downloaded models were listed."]
    lines += ["", "Next: /setup 1 shows exactly what you would download. /setup register 1 (or e1) adds a model you already have.",
              "Other: /setup rescan, /setup confirm, /setup cancel."]
    return "\n".join(lines)


def existing_list(found: dict) -> list[tuple[str, str]]:
    return ([("Ollama", m["name"]) for m in found.get("ollama", {}).get("models", [])]
            + [("LM Studio", m["name"]) for m in found.get("lmstudio", {}).get("models", [])])


def plan_text(plan: dict) -> str:
    lines = [f"What you would download: {plan['model']} ({plan['quant']}) for {plan['engine']}", "",
             f"  Source:  {plan['source']['name']}" + (f" - {plan['source']['url']}" if plan["source"]["url"] else ""),
             f"  Size:    {_gb(plan['size_bytes'])}" + (" (an estimate; check the page)" if plan["size_estimate"] else ""),
             f"  License: {plan['license']}", f"  Folder:  {plan['suggested_folder']}"]
    for d in plan["drives"]:
        lines.append(f"  Drive {d['drive']}: {d['free'] / 1e9:.0f} GB free, {'enough' if d['enough'] else 'not enough'}")
    lines += [""] + [f"  {i}. {s}" for i, s in enumerate(plan["steps"], 1)]
    if plan["commands"]:
        lines += ["", "Command to copy:"] + [f"  {c}" for c in plan["commands"]]
    lines += plan["warnings"]
    return "\n".join(lines)


def preview_text(prev: dict) -> str:
    lines = [f"Ready to add the model '{prev['name']}' to {prev['path']}:", ""]
    lines += [f"  {k} = {v}" for k, v in prev["entry"].items()]
    lines += ["", prev["warning"], "", "Type /setup confirm to write it, or /setup cancel."]
    return "\n".join(lines)


def _n(v, digits: int = 0) -> str:
    return "not measured" if v is None else (f"{v:.{digits}f}" if digits else str(round(v)))


def score_info_text(info: dict) -> str:
    cal = info["calibration"]
    ref = cal["reference_rig"]
    f = info["formula"]
    lines = [f"{info['name']} - {info['score_version']}", "",
             "Three numbers from public coding tasks, run in a throwaway folder:",
             f"  Rig Score: {f['rig_score']}", f"  Brain: {f['brain']}", f"  Speed: {f['speed']}", f"  Reliability: {f['reliability']}", "",
             f"Reference rig ({cal['label']}, {cal['version']}): {ref['gpu']}, {ref['ram_gb']} GB RAM, {ref['engine']}, {ref['model']} {ref['quant']}, "
             f"{ref['reasoning']}, {ref['context'] // 1024}k context. It has not been measured; the numbers are estimates.",
             f"{len(info['tasks'])} public tasks in four tiers plus long-context checks up to {info['long_context_tokens'][-1] // 1000}k tokens."]
    return "\n".join(lines)


def score_preview_text(prev: dict) -> str:
    est = prev["estimates"]
    return "\n".join([
        prev["warning"], "",
        f"  Full score ({est['full']['runs']} runs, median): {est['full']['estimate']}",
        f"  Quick run (1 run): {est['quick']['estimate']}", "",
        "Nothing has started. To go ahead type /rig score start" + (" quick" if prev.get("quick") else "") + "."])


def score_status_text(st: dict) -> str:
    state = st.get("state")
    if state in ("starting", "running"):
        n = st.get("runs", 1)
        return f"Scoring ({n} run{'s' if n != 1 else ''}): {st.get('step') or 'starting'}"
    if state == "error":
        return f"The score did not finish: {st.get('error')}"
    if state in ("done", "canceled") and st.get("result") and st["result"].get("summary"):
        return ("Stopped early. " if state == "canceled" else "") + score_result_text(st["result"])
    return "No score run is going. Type /rig score to start one."


def score_result_text(res: dict) -> str:
    if res.get("summary") is None:
        return "No result."
    sm = res["summary"]
    cal = res.get("calibration", {})
    head = ["Quick run (1 run)" if res.get("quick") else f"{sm['runs']} runs, median"]
    if res.get("unstable"):
        head.append("UNSTABLE: spread over 10 percent")
    if (res.get("rig") or {}).get("sampling", {}).get("deterministic") is False:
        head.append("nondeterministic")
    lines = [f"{res['score_version']} - {', '.join(head)}",
             f"Reference: {cal.get('label', 'provisional reference, estimated')} ({cal.get('version', '?')})", "",
             f"  Rig Score: {_n(res.get('rig_score'))}   (1000 = the reference rig)",
             f"  Brain: {_n(res.get('brain'), 1)} out of 100",
             f"  Speed (your model): {_n(res.get('speed'))}   (100 = the reference rig)",
             f"  Reliability: {_n(res.get('reliability'))} out of 100 (shown, not part of the Rig Score)"]
    rs = sm["rig_score"]
    if rs.get("n", 0) > 1:
        lines.append(f"  Spread: Rig Score {round(rs['low'])} to {round(rs['high'])} over {rs['n']} runs")
    for k, why in (sm["speed"].get("omitted") or {}).items():
        lines.append(f"  Left out of Speed: {k.replace('_', ' ')} ({why})")
    for t in sm.get("tiers", []):
        lines.append(f"  Tier {t['tier']}: {t['passed']} of {t['total']} passed")
    cv = res.get("class_view")
    if cv:
        lines += ["", "You vs your class" + (f" ({cv['label']})" if cv.get("class") else "") + ":"]
        if not cv.get("entries"):
            lines.append(f"  {cv.get('note') or 'No reference entry.'}")
        for e in cv.get("entries", []):
            lines.append(f"  [{e['basis']}] {e['title']}: Rig Score {e['rig_score']}, Brain {e['brain']}, Speed {e['speed']}")
    return "\n".join(lines)
