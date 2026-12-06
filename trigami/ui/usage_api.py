"""GUI routes for the usage dashboard (ARCHITECTURE 1.20, docs/GUI_API.md). Reading is open to any signed-in window;
changing the price table is for this computer's own window. The records and the price table are read here, never
returned raw: the model has no route to them and the hard-deny set covers both files."""

from __future__ import annotations

from datetime import datetime, timezone

from .. import apispend, usage
from ..config import audit_log_path
from .mcp_api import _local_only
from .store import ApiError


def _view(app, req) -> dict:
    q = getattr(req, "query", {}) or {}
    period = q.get("period", "week")
    slice_ = q.get("slice", "model")
    if period not in usage.PERIODS or slice_ not in usage.SLICES:
        raise ApiError(400, "period must be day, week or month, and slice model, project, caller or job.")
    return usage.build_view(app.home, period=period, slice_=slice_, audit_path=audit_log_path(app.home))


def get_usage(app, req):
    v = _view(app, req)
    v["table"] = usage.table_rows(v)
    v["api_spend"] = apispend.view(app.home)  # this month's Claude API total against its cap, whatever period is shown
    return 200, v


def get_csv(app, req):
    v = _view(app, req)
    return 200, {"filename": f"trigami-usage-{v['period']}-{v['slice']}.csv", "csv": usage.to_csv(v)}


def get_prices(app, req):
    return 200, usage.load_prices(app.home)


def put_prices(app, req, body):
    _local_only(app, "usage_prices", {})
    try:
        return 200, usage.save_prices(app.home, body)
    except usage.PriceError as exc:
        raise ApiError(400, str(exc))


def delete_prices(app, req):
    """Back to the built-in prices."""
    _local_only(app, "usage_prices", {})
    return 200, usage.save_prices(app.home, usage.DEFAULT_PRICES)


def get_projects(app, req):
    """All-time tokens per project id, for the project list (build 81, by id since build 82: a rename keeps the total)."""
    return 200, {"totals": usage.project_totals_by_id(app.home, list(app.projects.all())), "updated": datetime.now(timezone.utc).isoformat(timespec="seconds")}


def _chat_title(app):
    def title(chat_id: str):
        rec = app.chats.store.load(chat_id)
        return None if rec is None else (rec.get("title") or "Untitled chat")
    return title


def get_project(app, req):
    """One project's usage: today, the last 7 days and all time (build 81). Default: the active project."""
    q = getattr(req, "query", {}) or {}
    pid = (q.get("id") or "").strip()
    proj = app.projects.get(pid) if pid else app.projects.active()
    if pid and proj is None:
        raise ApiError(404, "No such project.")
    if proj is None:
        return 200, usage.project_summary(app.home, "")
    return 200, usage.project_summary(app.home, str(proj.get("name") or ""), chat_title=_chat_title(app), project_id=str(proj["id"]))
