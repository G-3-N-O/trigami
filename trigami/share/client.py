"""Using a model on another computer: the provider, status, connection test and registry entry.

Pinning: the host's certificate is saved at pairing (hosts.json) and is the only certificate the
connection trusts. The device token is read from the secret store at the moment of each request;
it is never put in models.toml, a header dict that outlives the call, an error message or a log."""

from __future__ import annotations

import re
import ssl
import threading
import time
import uuid
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from .. import tokens as tkn
from ..config import config_home
from ..providers.base import ProviderError, error_text, gist
from ..providers.openai_compat import OpenAICompatProvider
from ..reasoning import MODES as REASONING_MODES
from . import certs
from .holds import RunHold
from .secret_store import default_store
from .store import ClientStore, ShareError
from .wake import one_line

ASK_S = 6.0  # a short question to the host (its state, a wake, a hold)

_secrets = None
_secrets_lock = threading.Lock()


def secret_store():
    """The process-wide secret store (probed once). Tests replace it with `use_secret_store`."""
    global _secrets
    with _secrets_lock:
        if _secrets is None:
            _secrets = default_store(config_home() / "share")
        return _secrets


def use_secret_store(store) -> None:
    global _secrets
    _secrets = store


def client_store(home: Path | None = None) -> ClientStore:
    return ClientStore(home or config_home(), secret_store())


class _Bearer(httpx.Auth):
    """Adds the device token to each request as it is sent."""

    def __init__(self, store: ClientStore, host_id: str):
        self._store, self._host_id = store, host_id

    def auth_flow(self, request):
        request.headers["Authorization"] = f"Bearer {self._store.token(self._host_id)}"
        yield request


def _cause_chain(exc: BaseException):
    seen = 0
    while exc is not None and seen < 8:
        yield exc
        exc = exc.__cause__ or exc.__context__
        seen += 1


class PairedProvider(OpenAICompatProvider):
    """OpenAI-style chat to a share host: pinned certificate, stored token, plain error words."""

    def __init__(self, entry, *, trust_env: bool = True):
        super().__init__(entry, trust_env=False)  # a paired host is never reached through a proxy
        self._client.close()
        self.store = client_store()
        self.entry_pair = entry.pair
        self.record = self.store.host(entry.pair)
        self._client = self._new_client(entry.timeout)
        self.host_name = str((self.record or {}).get("name") or "the other computer")
        self._run_hold: RunHold | None = None

    def _new_client(self, timeout: float) -> httpx.Client:
        kwargs = {}
        if self.record is not None:
            kwargs["verify"] = certs.pinned_context(self.record["cert_pem"])
            kwargs["auth"] = _Bearer(self.store, self.entry_pair)
        return httpx.Client(timeout=timeout, trust_env=False, **kwargs)

    # ---- a run in progress (build 121, see holds.py) ----------------------------------------------------------
    def hold_run(self, **timing):
        """Tell the host that a run on its model is in progress, until the returned function is called. The agent calls this at the
        start of every run. An older host answers 404 and is used as before."""
        if self.no_token_error() is not None or self.record is None:
            return lambda: None
        client = self._new_client(ASK_S)  # its own: a canceled run closes the one its requests use
        url, run = _origin(self.entry.base_url) + "/hold", uuid.uuid4().hex

        def send(on: bool) -> bool:
            try:
                status = client.post(url, json={"run": run, "on": on}).status_code
            except httpx.HTTPError:
                return True  # lost on the way: said again at the next renewal
            return status == 200 or status == 429 or status >= 500
        hold = self._run_hold = RunHold(send, client.close, **timing)
        return hold.release

    def person_waits(self, waiting: bool) -> None:
        """The run in progress waits for the person's answer (True) or goes on (False). Never blocks and never raises."""
        hold = self._run_hold
        if hold is not None:
            hold.person_waits(waiting)

    def no_token_error(self) -> ProviderError | None:
        """A pairing record with no saved token: say so before sending anything (a host may drop a
        connection with a bad bearer, which would read as "off or not reachable")."""
        if self.record is not None and not self.store.token(self.entry_pair):
            return ProviderError(f"This computer is not paired with {self.host_name} (no saved token); "
                                 "pair again on the Models screen.")
        return None

    def chat(self, messages, tools, **kw):
        if self.record is None:
            raise ProviderError("This computer is no longer paired. Pair it again on the Models screen.")
        err = self.no_token_error()
        if err is not None:
            raise err
        return super().chat(messages, tools, **kw)

    @staticmethod
    def _error_body(body: dict, status: int, text: str) -> str:
        """The host passes its engine's error on as a 502 that names the engine's status, so that status decides."""
        engine = re.match(r"the model returned HTTP (\d{3})\b", error_text(text)) if status == 502 else None
        return OpenAICompatProvider._error_body(body, int(engine[1]) if engine else status, text)

    def _http_error(self, status: int, text: str, key: str) -> ProviderError:
        if status in (401, 403):
            return ProviderError(f"This computer was unpaired from {self.host_name}. Pair it again on the Models screen.")
        detail = ""
        try:
            import json
            err = json.loads(text).get("error")
            detail = error_text(err) if isinstance(err, str) else ""  # without the reply an engine may quote
        except (ValueError, AttributeError):
            pass
        if status == 429:
            return ProviderError(f"{self.host_name} is busy answering other questions. Try again in a moment.")
        if status in (502, 503) and detail:
            return ProviderError(f"{self.host_name}: {gist(detail, 440)}")
        if detail:  # any other failure: the host's own words, so the cause is not lost behind a bare status code
            return ProviderError(f"{self.host_name} returned HTTP {status}: {gist(detail)}")
        return ProviderError(f"{self.host_name} returned HTTP {status}")

    def _transport_error(self, exc: Exception) -> ProviderError:
        return transport_error(self.host_name, exc)


def transport_error(host_name: str, exc: BaseException) -> ProviderError:
    for e in _cause_chain(exc):
        if isinstance(e, ssl.SSLCertVerificationError) or "CERTIFICATE_VERIFY_FAILED" in str(e):
            return ProviderError(f"{host_name}'s identity changed, so this computer will not talk to it. "
                                 "Pair with it again on the Models screen.")
    if isinstance(exc, httpx.ConnectTimeout):
        # Windows gives up a connect after about 21 s when nothing answers: the host is off, sharing is
        # not running there, or its firewall drops the port. Say that, not "slow".
        return ProviderError(f"{host_name} is off or not reachable (nothing is listening at its address). "
                             "Check that sharing is running there, or switch to another model.")
    if isinstance(exc, httpx.TimeoutException):
        return ProviderError(f"{host_name} did not answer in time.")
    return ProviderError(f"{host_name} is off or not reachable. Turn it on, or switch to another model.")


# ---- status and tests -------------------------------------------------------------------------------------
def _origin(base_url: str) -> str:
    parts = urlsplit(base_url)
    return f"{parts.scheme}://{parts.netloc}"


def status_text(name: str, state: str) -> str:
    if state == "waking":
        return f"{name}'s model is waking up..."
    if state == "off":
        return f"Using {name}'s model (it will wake up when asked)"
    return f"Using {name}'s model"


def remote_status(entry, *, wake: bool = False, select: bool = False) -> dict:
    """Ask the host how it is. Never wakes the model, unless `wake` is true (build 61: wake it ahead of the first message;
    the host starts the same wake a chat request would and answers at once). `select` (build 121, with `wake`): the person picked this
    model, so the host may unload another idle one for it. `busy` in the answer says why the model cannot be loaded now."""
    provider = PairedProvider(entry)
    try:
        if provider.record is None:
            return {"ok": False, "text": "This computer is no longer paired.", "state": "unpaired"}
        err = provider.no_token_error()
        if err is not None:
            return {"ok": False, "text": str(err), "state": "unpaired"}
        try:
            if wake:
                r = provider._client.post(_origin(entry.base_url) + "/wake", content=b'{"select": true}' if select else b"", timeout=ASK_S)
            else:
                r = provider._client.get(_origin(entry.base_url) + "/status", timeout=ASK_S)
        except httpx.HTTPError as exc:
            return {"ok": False, "text": str(transport_error(provider.host_name, exc)), "state": "unreachable"}
        if r.status_code in (401, 403):
            return {"ok": False, "text": str(provider._http_error(401, "", "")), "state": "unpaired"}
        if r.status_code != 200:
            return {"ok": False, "text": f"{provider.host_name} returned HTTP {r.status_code}", "state": "error"}
        data = r.json()
        name = str(data.get("name") or provider.host_name)[:60]
        state = data.get("state") if data.get("state") in ("ready", "waking", "off") else "ready"
        eta = data.get("eta_s")
        busy = one_line(data.get("busy")) if state == "off" else ""
        return {"ok": True, "state": state, "name": name, "text": busy or status_text(name, state), **({"busy": busy} if busy else {}),
                "eta_s": int(eta) if isinstance(eta, (int, float)) and not isinstance(eta, bool) and 0 <= eta < 86400 else 0}
    except ValueError:
        return {"ok": False, "text": f"{provider.host_name} gave an answer this program does not understand.",
                "state": "error"}
    finally:
        provider.close()


def test_connection(entry, *, clock=time.monotonic) -> dict:
    """One short question to the shared model; reports tokens per second (wake time included)."""
    provider = PairedProvider(entry)
    try:
        if provider.record is None:
            return {"ok": False, "detail": "This computer is no longer paired."}
        err = provider.no_token_error()
        if err is not None:
            return {"ok": False, "detail": str(err)}
        body = {"model": entry.model, "max_tokens": 48, "temperature": 0,
                "messages": [{"role": "user", "content": "Count from 1 to 20, separated by commas."}]}
        t0 = clock()
        try:
            r = provider._client.post(entry.base_url + "/chat/completions", json=body)
        except httpx.HTTPError as exc:
            return {"ok": False, "ms": round((clock() - t0) * 1000), "detail": str(transport_error(provider.host_name, exc))}
        ms = round((clock() - t0) * 1000)
        if r.status_code != 200:
            return {"ok": False, "ms": ms, "detail": str(provider._http_error(r.status_code, r.text, ""))}
        try:
            data = r.json()
            text = data["choices"][0]["message"].get("content") or ""
            usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
        except (ValueError, KeyError, IndexError, TypeError, AttributeError):
            return {"ok": False, "ms": ms, "detail": f"{provider.host_name} returned an unexpected answer."}
        n = usage.get("completion_tokens")
        if isinstance(n, bool) or not isinstance(n, int) or n <= 0:
            n = max(1, tkn.floor(len(text)))
        tps = round(n / max((clock() - t0), 0.001), 1)
        return {"ok": True, "ms": ms, "tokens": n, "tps": tps,
                "detail": f"{provider.host_name} answered at about {tps} tokens per second."}
    finally:
        provider.close()


# ---- pairing: save everything and add the registry entry ----------------------------------------------------
def _model_key(host_name: str, model: str) -> str:
    raw = f"{host_name}-{model}"
    cleaned = "".join(c if (c.isalnum() or c in "_.-") else "-" for c in raw).strip("-")
    return (cleaned or "remote-model")[:64]


def _free_key(key: str, taken) -> str:
    """`key`, or with the first number that makes it one nobody has."""
    free, n = key, 2
    while free in taken:
        free, n = f"{key[:64 - len(str(n)) - 1]}-{n}", n + 1
    return free


def register_pairing(result, *, host: str, port: int, models_path: Path | None, name: str | None = None,
                     home: Path | None = None) -> str:
    """Save the pinned certificate and token, and add a registry entry for the shared model (one for each name when the host's
    engine answers to several). Returns the registry name of the host's default model. Nothing secret is written to the registry."""
    from ..registry import TOOL_MODES, default_registry_path
    from ..ui.store import ApiError, read_raw_registry, valid_model_name, write_registry
    store = client_store(home)
    host_id = store.new_id(result.host_name)
    record = {"name": result.host_name, "address": host, "port": port, "device_id": result.device_id,
              "cert_pem": result.cert_pem, "fingerprint": result.fingerprint.hex(),
              "model": result.model, "paired": int(time.time())}
    model_name = name or _model_key(result.host_name, result.model)
    if not valid_model_name(model_name):
        raise ShareError("model names use letters, digits, dot, dash and underscore (up to 64)")
    shown = f"[{host.strip('[]')}]" if ":" in host else host
    entry = {"base_url": f"https://{shown}:{port}/v1", "protocol": "openai", "model": result.model or "model",
             "pair": host_id, "probe": False, "engine": "none", "timeout": 600}
    if result.context_window:
        entry["context_window"] = result.context_window
    if getattr(result, "reasoning", "none") in REASONING_MODES[1:]:
        entry["reasoning"] = result.reasoning  # the Reasoning picker then works for this shared model too
    if getattr(result, "constrain", False):
        entry["constrain"] = "always"  # tool calls are then held to the format by the host's engine
    if getattr(result, "tool_mode", "") in TOOL_MODES:
        entry["tool_mode"] = result.tool_mode  # the format this model was set up with on its own computer
    path = models_path or default_registry_path()
    try:
        data = read_raw_registry(path)
        if model_name in data["models"]:
            raise ShareError(f"A model named '{model_name}' already exists. Pick another name.")
        entries = {model_name: entry}
        for m in getattr(result, "models", None) or []:
            # Two names of the host can give the same key, and an earlier pairing may have it: the later one gets a number.
            key = model_name if m["name"] == entry["model"] else _free_key(_model_key(result.host_name, m["name"]), {*data["models"], *entries})
            entries[key] = {**entry, "model": m["name"], **({"label": m["label"]} if m.get("label") else {})}
        store.save(host_id, record, result.token)
        data["models"].update(entries)
        write_registry(path, data)
    except ApiError as exc:
        store.forget(host_id)
        raise ShareError(exc.message) from None
    except ShareError:
        store.forget(host_id)
        raise
    return model_name


def unpair_host(host_id: str, home: Path | None = None) -> None:
    """Forget a host on this computer (the registry entries that use it stop working)."""
    client_store(home).forget(host_id)
