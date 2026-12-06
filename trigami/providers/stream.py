"""Streaming support shared by the OpenAI-compatible and Anthropic adapters.

The wire formats are Server-Sent Events. Each adapter turns the events into the same
dict its non-streaming reply would have had, then runs its existing `_parse`, so a
streamed turn and a non-streamed turn are identical to everything above the provider
(tool-call validation, `parse_error`, usage, timings).

Rules this module and the adapters keep:

* Fall back to a normal request only BEFORE the first piece of text reached the caller.
  After that the stream is the answer, and a failure is a ProviderError.
* Never fall back after a cancel, and never on 401 or 403 (that would send the key again).
* A server that answers a stream request with a plain JSON body is read in place, with no
  second request.
* Cancel works from another thread: `StreamCancel.set()` shuts the socket down, which
  unblocks a read that is waiting for the next chunk.
"""

from __future__ import annotations

import json
import threading
from typing import Callable, Iterator

import httpx

from . import cancelctl
from .base import ProviderError

# on_delta(text): called with each new piece of the reply text, on the calling thread.
DeltaFn = Callable[[str], None]


class StreamCancel:
    """A cancel flag that can also break a blocked read. One per agent."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._event = threading.Event()
        self._response: httpx.Response | None = None

    def is_set(self) -> bool:
        return self._event.is_set()

    def clear(self) -> None:
        self._event.clear()

    def attach(self, response: httpx.Response | None) -> None:
        with self._lock:
            self._response = response
        if response is not None and self._event.is_set():
            self._break(response)

    def set(self) -> None:
        self._event.set()
        with self._lock:
            response = self._response
        if response is not None:
            self._break(response)

    @staticmethod
    def _break(response: httpx.Response) -> None:
        """Shut the socket down (unblocks a waiting recv on every platform), then close."""
        try:
            net = response.extensions.get("network_stream")
            sock = net.get_extra_info("socket") if net is not None else None
            if sock is not None:
                import socket
                sock.shutdown(socket.SHUT_RDWR)
        except Exception:
            pass
        try:
            response.close()
        except Exception:
            pass


class StreamFallback(Exception):
    """Nothing was shown yet: retry without streaming."""

    def __init__(self, permanent: bool = False):
        super().__init__("stream unavailable")
        self.permanent = permanent  # stop trying to stream with this provider


class StreamCanceled(Exception):
    """The caller canceled while the stream was open."""


def iter_raw_lines(response: httpx.Response) -> Iterator[str]:
    """Yield the body's lines, ending a line at LF only (a trailing CR is dropped).

    Build 94: `response.iter_lines()` splits wherever `str.splitlines()` does, which includes U+2028,
    U+2029, U+0085, VT, FF and FS/GS/RS. A JSON string written with ensure_ascii=False may hold those
    raw, so an event was cut in two. SSE and NDJSON end a line at CR or LF only. Bytes are buffered and
    only complete lines are decoded, so a multi-byte character split across chunks survives."""
    buf = bytearray()
    for chunk in response.iter_bytes():
        buf += chunk
        start = 0
        while True:
            end = buf.find(b"\n", start)
            if end < 0:
                break
            line = buf[start:end]
            if line.endswith(b"\r"):
                line = line[:-1]
            yield bytes(line).decode("utf-8", "replace")
            start = end + 1
        if start:
            del buf[:start]
    if buf:  # the stream ended without a final newline
        if buf.endswith(b"\r"):
            del buf[-1:]
        yield bytes(buf).decode("utf-8", "replace")


def sse_events(response: httpx.Response) -> Iterator[tuple[str, str]]:
    """Yield (event name, data) for each SSE frame. Comments and ids are ignored."""
    event, data = "", []
    for line in iter_raw_lines(response):
        if line == "":
            if data:
                yield event, "\n".join(data)
            event, data = "", []
        elif line.startswith(":"):
            continue
        elif line.startswith("event:"):
            event = line[6:].strip()
        elif line.startswith("data:"):
            data.append(line[5:][1:] if line[5:6] == " " else line[5:])
    if data:
        yield event, "\n".join(data)


def open_stream(client: httpx.Client, url: str, body: dict, headers: dict, cancel: StreamCancel | None):
    """Context manager for the streaming POST; registers the response with `cancel`."""
    return _Stream(client, url, body, headers, cancel)


class _Stream:
    def __init__(self, client, url, body, headers, cancel):
        self._cm = client.stream("POST", url, json=body, headers=headers)
        self._cancel = cancel
        self._watch = None
        self.response: httpx.Response | None = None

    def _close_late(self, _response) -> None:
        """The call was abandoned before the server answered: close the stream when it finally opens."""
        try:
            self._cm.__exit__(None, None, None)
        except Exception:
            pass

    def __enter__(self) -> httpx.Response:
        # Build 69: opening the stream waits for the server's first answer; a canceled run must not wait for that.
        watched = cancelctl.pick(self._cancel)
        self.response = cancelctl.run_cancellable(self._cm.__enter__, watched, discard=self._close_late)
        if self._cancel is not None and hasattr(self._cancel, "attach"):
            self._cancel.attach(self.response)
        elif watched is not None:  # a plain flag (the run's own): a thread breaks the read when it is set
            resp = self.response
            self._watch = cancelctl.Watch(watched, lambda: StreamCancel._break(resp)).__enter__()
        return self.response

    def __exit__(self, *exc):
        if self._watch is not None:
            self._watch.__exit__(*exc)
        if self._cancel is not None and hasattr(self._cancel, "attach"):
            self._cancel.attach(None)
        try:
            return self._cm.__exit__(*exc)
        except Exception:
            return False


def run_stream(response: httpx.Response, handle: Callable[[str, dict], None], cancel: StreamCancel | None,
               delivered: Callable[[], bool], name: str,
               complete: Callable[[], bool] | None = None) -> None:
    """Feed every JSON event to `handle(event_name, obj)`.

    `complete` says whether the stream reached its proper end (a finish reason, message_stop). A
    stream that just stops without it was cut off: that is ProviderError when text was already
    delivered, else StreamFallback. A `[DONE]` marker always counts as the end.

    Raises StreamCanceled after a cancel, StreamFallback when the body is not usable and
    nothing was delivered, ProviderError when it breaks after text was delivered."""
    try:
        for event, data in sse_events(response):
            if cancel is not None and cancel.is_set():
                raise StreamCanceled()
            if not data.strip():
                continue  # an empty data frame carries nothing
            if data.strip() == "[DONE]":
                return
            try:
                obj = json.loads(data)
            except ValueError:
                raise ProviderError(f"{name} sent a stream event that is not JSON") from None
            if not isinstance(obj, dict):
                continue
            handle(event, obj)
        if cancel is not None and cancel.is_set():
            raise StreamCanceled()
        if complete is not None and not complete():
            if delivered():
                raise ProviderError(f"the stream from {name} was interrupted")
            raise StreamFallback()
    except (StreamCanceled, ProviderError, StreamFallback):
        raise
    except httpx.TimeoutException:
        if cancel is not None and cancel.is_set():
            raise StreamCanceled() from None
        if delivered():
            raise ProviderError(f"the stream from {name} was interrupted") from None
        raise  # no word for the whole timeout: the caller reports it (a second try would only double the wait)
    except (httpx.HTTPError, OSError, ValueError, RuntimeError):
        if cancel is not None and cancel.is_set():
            raise StreamCanceled() from None
        if delivered():
            raise ProviderError(f"the stream from {name} was interrupted") from None
        raise StreamFallback() from None
