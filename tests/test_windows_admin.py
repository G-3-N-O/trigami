"""GUI administrator policy tests. No real elevation or user account changes."""
from types import SimpleNamespace

import pytest

from trigami import frozen, uacwatch
from trigami.ui import api, launch, windows_admin as wa
from trigami.ui.store import ApiError, GuiConfig
from .test_build84_lines import as_remote, call, new_app


@pytest.fixture
def app(tmp_path, monkeypatch):
    a = new_app(tmp_path)
    a.windows_admin_control = True
    monkeypatch.setattr(wa, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(uacwatch, "running_elevated", lambda: False)
    monkeypatch.setattr(wa, "AdminStartKey", lambda: SimpleNamespace(delete=lambda name: None))
    yield a
    a.shutdown()


def change(app, enabled):
    return call(app, "PUT", "/api/windows-admin", {"enabled": enabled, "confirm": True})[1]


@pytest.mark.parametrize("bh", [True, False])
@pytest.mark.parametrize("independent", [True, False])
@pytest.mark.parametrize("elevated", [True, False])
def test_effective_mode_and_run_gate(app, monkeypatch, bh, independent, elevated):
    monkeypatch.setattr(uacwatch, "running_elevated", lambda: elevated)
    change(app, independent)
    app.set_braveheart(bh)
    state = app.snapshot()["windows_admin"]
    assert state["requested"] == (bh or independent)
    assert state["standalone"] == independent and state["elevated"] == elevated
    if elevated == (bh or independent):
        assert state["ready"]
        wa.require_ready(app, app.settings_for())
    else:
        assert not state["ready"]
        with pytest.raises(ApiError) as error:
            wa.require_ready(app, app.settings_for())
        assert error.value.status == 409
    app.set_braveheart(False)
    assert app.snapshot()["windows_admin"]["requested"] == independent


def test_independent_choice_survives_restart_without_changing_policy(app):
    prior = app.settings_for().to_dict()
    assert not wa.startup_requested(app.home)
    change(app, True)
    assert wa.startup_requested(app.home)
    assert not app.braveheart and app.settings_for().to_dict() == prior
    assert GuiConfig(app.home).load()["windows_admin"] is True
    app.set_braveheart(True)
    with pytest.raises(ApiError):
        change(app, False)
    app.set_braveheart(False)
    change(app, False)
    assert not wa.startup_requested(app.home)


@pytest.mark.parametrize("body", [{}, {"enabled": 1}, {"enabled": True}, {"enabled": True, "confirm": 1},
                                  {"enabled": True, "confirm": True, "command": "ignored"}])
def test_requires_exact_input_and_confirmation(app, body):
    with pytest.raises(ApiError) as exc:
        call(app, "PUT", "/api/windows-admin", body)
    assert exc.value.status == 400 and not app.admin_standalone


@pytest.mark.parametrize("trusted", [True, False])
def test_network_cannot_change_admin_even_with_home_trust(app, monkeypatch, trusted):
    as_remote(monkeypatch, switch=trusted)
    with pytest.raises(ApiError) as exc:
        change(app, True)
    assert exc.value.status == 403 and not app.admin_standalone


def test_running_task_blocks_switch(app):
    app.run_id = "busy"
    try:
        with pytest.raises(ApiError) as exc:
            change(app, True)
        assert exc.value.status == 409 and not app.admin_standalone
    finally:
        app.run_id = None


def test_uac_only_for_a_plain_interactive_desktop_launch(app, monkeypatch):
    calls = []
    monkeypatch.setattr(frozen, "is_frozen", lambda: True)
    monkeypatch.setattr(wa, "_request_windows_start", lambda: calls.append(True) or True)
    def offer(*args):
        return wa.offer_desktop_start(app.home, launch.build_parser().parse_args(args))
    assert not offer()
    app.set_braveheart(True)
    assert offer()
    for args in (["--no-window"], ["--admin-launch"], ["--host", "0.0.0.0"], ["--print-url"],
                 ["--port", "9000"], ["--models", "bad"], ["--workspace", "custom"], ["--model", "example"]):
        assert not offer(*args)
    monkeypatch.setattr(uacwatch, "running_elevated", lambda: True)
    assert not offer()
    assert calls == [True]


def test_no_prompt_or_block_on_other_os(app, monkeypatch):
    monkeypatch.setattr(wa, "sys", SimpleNamespace(platform="linux"))
    app.set_braveheart(True)
    wa.require_ready(app, app.settings_for())
    assert not app.snapshot()["windows_admin"]["supported"]
    assert not wa.offer_desktop_start(app.home, launch.build_parser().parse_args([]))


def test_network_launch_requires_host_consent_when_elevated(app, monkeypatch):
    decisions = []

    def box():
        decisions.append(1)
        return False, False

    def ask(dialog):
        return wa.allow_network_start(app.home, "0.0.0.0", False, registry=SimpleNamespace(), dialog=lambda details, tick: dialog())

    assert ask(box) and not decisions
    monkeypatch.setattr(uacwatch, "elevation", lambda: True)
    monkeypatch.setattr(wa, "_user_sid", lambda: "S-1-5-21-1")
    assert not ask(box) and len(decisions) == 1
    assert ask(lambda: (True, False))


def test_remote_state_marks_control_unavailable(app, monkeypatch):
    assert api.get_state(app, None)[1]["windows_admin"]["local"]
    as_remote(monkeypatch, switch=True)
    assert not api.get_state(app, None)[1]["windows_admin"]["local"]


def test_runner_checks_both_directions_even_on_loopback(app, monkeypatch):
    from trigami.ui.runner import _remote_gui_check
    change(app, True)
    with pytest.raises(ApiError, match="pending"):
        _remote_gui_check(app, app.settings_for())
    monkeypatch.setattr(uacwatch, "running_elevated", lambda: True)
    _remote_gui_check(app, app.settings_for())
    change(app, False)
    with pytest.raises(ApiError, match="reopen normally"):
        _remote_gui_check(app, app.settings_for())


def test_local_approval_and_signed_binary_required(app, tmp_path, monkeypatch):
    from trigami import update, brand, __version__
    from contextlib import nullcontext

    exe = tmp_path / "trigami.exe"
    exe.write_bytes(b"stub")
    monkeypatch.setattr(wa, "sys", SimpleNamespace(platform="win32", argv=[str(exe)]))
    monkeypatch.setenv("TRIGAMI_EXE", "unrelated.exe")
    monkeypatch.setattr(update, "_open_locked", lambda path: nullcontext())
    sig = dict(status="Valid", signer_cn=update.PUBLISHER, issuer_cn=update.ISSUER_PREFIX + " 03",
               ekus=[update.CODE_SIGNING_EKU, next(iter(update.IDENTITY_EKUS))], product_name=update.PRODUCT_NAME,
               file_version=f"{__version__}.{brand.BUILD}", file_description="Trigami, the safe-by-default local AI agent harness")
    approvals, calls = [], []
    monkeypatch.setattr(wa, "_local_confirmation", lambda msg: approvals.append(msg) or False)
    monkeypatch.setattr(wa, "_launch_signed_app", lambda path: calls.append(path) or False)
    for key in sig:
        monkeypatch.setattr(update, "authenticode_check", lambda path: {**sig, key: None})
        assert not wa._request_windows_start()
    assert not approvals and not calls
    monkeypatch.setattr(update, "authenticode_check", lambda path: sig)
    assert not wa._request_windows_start()
    assert len(approvals) == 1 and not calls
    monkeypatch.setattr(wa, "_local_confirmation", lambda msg: True)
    assert not wa._request_windows_start()  # Windows declined
    assert calls == [exe.resolve()]
    monkeypatch.setattr(wa, "_launch_signed_app", lambda path: True)
    assert wa._request_windows_start()


def test_no_prompt_from_a_project_or_bad_flag(app, monkeypatch):
    (app.workspace / "braveheart.on").write_text("{}", encoding="utf-8")
    assert not wa.startup_requested(app.home)
    (app.home / "braveheart.on").write_text("{malformed", encoding="utf-8")
    assert not wa.startup_requested(app.home)
