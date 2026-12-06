"""The planner settings, read the same way by every front end (GUI, CLI, MCP worker).

`job_planner` (local, signin or api; default local), `planner_model` and `planner_model_id` are advanced settings kept
in `gui.json` in the config home (the file the GUI already uses for `max_steps` and friends; `config.toml` is the
strict policy schema and does not carry them). A missing or damaged file means the defaults: the job's own model plans.
`planner_model` (default `claude-api`) and `planner_model_id` (default `claude-haiku-5-5`) matter only for `api`; a gui.json
that has them but no `job_planner` (every file written before build 31) means `local`.
"""

from __future__ import annotations

from pathlib import Path

from .planner import DEFAULT_JOB_PLANNER, DEFAULT_PLANNER_MODEL, DEFAULT_PLANNER_MODEL_ID, JOB_PLANNERS, Planner, choose


def planner_settings(home: str | Path) -> dict:
    """{job_planner, planner_model, planner_model_id} from gui.json in `home`, else the defaults."""
    try:
        from ..ui.store import GuiConfig
        adv = GuiConfig(Path(home)).advanced()
    except Exception:
        adv = {}
    kind = str(adv.get("job_planner") or DEFAULT_JOB_PLANNER)
    return {"job_planner": kind if kind in JOB_PLANNERS else DEFAULT_JOB_PLANNER,
            "planner_model": str(adv.get("planner_model") or DEFAULT_PLANNER_MODEL),
            "planner_model_id": str(adv.get("planner_model_id") or DEFAULT_PLANNER_MODEL_ID)}


def build_planner(registry: dict, job_entry, home: str | Path, *, private: bool, cloud_allowed: bool,
                  trust_env: bool = True, note=None, override: str | None = None) -> Planner:
    """The planner for one job, chosen by `choose` (the job's own model unless the setting or `override` says otherwise)."""
    choice = choose(registry, job_entry, planner_settings(home), private=private, cloud_allowed=cloud_allowed, override=override)
    return Planner(choice, job_entry, trust_env=trust_env, note=note)
