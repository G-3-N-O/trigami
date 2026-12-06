"""The only code in Trigami that talks to Microsoft. Every request, and every redirect it would follow, is checked against a fixed
host list first; redirects are never followed by the HTTP library. Timeouts on every call, a capped wait for 429 and 503 (repeated only
for a GET, an idempotent PUT of file content, and the sign-in host: never a POST or PATCH to Graph, which could be done twice), a byte cap
on every body, and error text that never carries a URL query, a header or a body.

The base addresses are constructor arguments for tests only (a fake server on this computer). Nothing reads them from the config,
the environment or a request."""

from __future__ import annotations

import time
from dataclasses import dataclass
from urllib.parse import urlsplit

import httpx

from . import GraphError

LOGIN_BASE = "https://login.microsoftonline.com"
GRAPH_BASE = "https://graph.microsoft.com/v1.0"
# Hosts a content download may be redirected to. They are pre-authenticated (the URL carries its own short-lived grant), so the
# bearer token is never sent there. Sources: Microsoft Learn "Download driveItem content" (a 302 to *.files.1drv.com) and the
# SharePoint pre-authentication notes (*.sharepoint.com .../download.aspx?...tempauth=).
DOWNLOAD_SUFFIXES = (".sharepoint.com", ".1drv.com", ".livefilestore.com", ".microsoftpersonalcontent.com")

JSON_CAP = 8_000_000          # a Graph JSON answer bigger than this is refused
RETRY_STATUS = (429, 503)
REDIRECTS = (301, 302, 303, 307, 308)


@dataclass
class Reply:
    status: int
    headers: dict
    body: bytes

    def json(self):
        import json
        try:
            return json.loads(self.body.decode("utf-8", "replace")) if self.body else {}
        except ValueError:
            raise GraphError("Microsoft sent an answer that could not be read", "bad_reply") from None


def _clean_url_problem(url: str, hosts, *, suffixes=()) -> str:
    """'' when the URL may be used, else a short fixed reason."""
    try:
        p = urlsplit(url)
        host = (p.hostname or "").lower().rstrip(".")
        port = p.port
    except ValueError:
        return "the address is not valid"
    if p.scheme != "https":
        return "only https addresses are allowed"
    if p.username or p.password:
        return "an address with a user name is refused"
    if port not in (None, 443):
        return "that port is not allowed"
    if host in hosts or any(host.endswith(s) for s in suffixes):
        return ""
    return "that host is not on the Microsoft list"


class Http:
    def __init__(self, login_base: str = LOGIN_BASE, graph_base: str = GRAPH_BASE, *, transport=None,
                 download_suffixes=DOWNLOAD_SUFFIXES, sleep=time.sleep, timeout: float = 25.0, max_retries: int = 3,
                 max_wait: float = 30.0):
        self.login_base = login_base.rstrip("/")
        self.graph_base = graph_base.rstrip("/")
        self.login_host = (urlsplit(self.login_base).hostname or "").lower()
        self.graph_host = (urlsplit(self.graph_base).hostname or "").lower()
        self.hosts = frozenset({self.login_host, self.graph_host})
        self.download_suffixes = tuple(download_suffixes)
        self._transport = transport
        self._sleep = sleep
        self.timeout = httpx.Timeout(timeout, connect=10.0)
        self.max_retries = max_retries
        self.max_wait = max_wait

    def _client(self) -> httpx.Client:
        # trust_env=False: no proxy or certificate settings from the environment (fetch_url does the same); no cookies, no redirects.
        return httpx.Client(transport=self._transport, timeout=self.timeout, follow_redirects=False, trust_env=False)

    def graph_url(self, path: str) -> str:
        return self.graph_base + path

    def send(self, method: str, url: str, *, token: str = "", headers: dict | None = None, data: dict | None = None,
             json: object = None, content: bytes | None = None, max_bytes: int = JSON_CAP, retry: bool = False) -> Reply:
        """One request, with the host check first and the Retry-After wait. A redirect comes back as a reply (never followed).
        After a 429 or 503 the request is sent again only when it is safe to repeat: a GET, a call the caller marks `retry` (a PUT that
        replaces a file's content), or any request to the sign-in host (a code poll or a refresh). Anything else raises at once."""
        why = _clean_url_problem(url, self.hosts)
        if why:
            raise GraphError(f"Blocked: {why}.", "blocked_host")
        h = {"User-Agent": "Trigami", "Accept": "application/json", **(headers or {})}
        if token and (urlsplit(url).hostname or "").lower() == self.graph_host:
            h["Authorization"] = "Bearer " + token
        attempt = 0
        repeatable = method.upper() == "GET" or retry or (urlsplit(url).hostname or "").lower() == self.login_host
        while True:
            try:
                with self._client() as c:
                    req = c.build_request(method, url, headers=h, data=data, json=json, content=content)
                    resp = c.send(req, stream=True)
                    try:
                        body = bytearray()
                        for chunk in resp.iter_bytes():
                            body += chunk
                            if len(body) > max_bytes:
                                raise GraphError("Microsoft sent more data than the size limit", "too_large")
                        reply = Reply(resp.status_code, dict(resp.headers), bytes(body))
                    finally:
                        resp.close()
            except GraphError:
                raise
            except httpx.TimeoutException:
                raise GraphError("Microsoft did not answer in time", "timeout") from None
            except (httpx.HTTPError, OSError):
                raise GraphError("Could not reach Microsoft", "network") from None
            if reply.status in RETRY_STATUS and not repeatable:
                raise GraphError(f"Microsoft was busy (status {reply.status}) and Trigami did not repeat the request, because repeating it could "
                                 "do it twice. It may or may not have been done: look at the result first, then try again if it is needed.",
                                 "busy_not_repeated")
            if reply.status in RETRY_STATUS and attempt < self.max_retries:
                attempt += 1
                self._sleep(self._wait(reply, attempt))
                continue
            if reply.status in RETRY_STATUS:
                raise GraphError("Microsoft says it is busy; try again in a little while", "busy")
            return reply

    def _wait(self, reply: Reply, attempt: int) -> float:
        raw = {k.lower(): v for k, v in reply.headers.items()}.get("retry-after", "")
        try:
            secs = float(raw)
        except (TypeError, ValueError):
            secs = 2.0 * attempt
        return max(0.0, min(secs, self.max_wait))

    def download(self, url: str, fp, max_bytes: int) -> int:
        """Stream a pre-authenticated download URL into the open binary file `fp`. No Authorization header, no cookies, no redirect.
        The bytes actually received are counted (Content-Length can lie). Returns the number of bytes written."""
        why = _clean_url_problem(url, (), suffixes=self.download_suffixes)
        if why:
            raise GraphError(f"Blocked: the download address was refused ({why}).", "blocked_host")
        total = 0
        try:
            with self._client() as c:
                req = c.build_request("GET", url, headers={"User-Agent": "Trigami"})
                resp = c.send(req, stream=True)
                try:
                    if resp.status_code != 200:
                        raise GraphError(f"The download failed (status {resp.status_code})", "download_failed")
                    for chunk in resp.iter_bytes():
                        total += len(chunk)
                        if total > max_bytes:
                            raise GraphError("The file is bigger than the download size limit", "too_large")
                        fp.write(chunk)
                finally:
                    resp.close()
        except GraphError:
            raise
        except httpx.TimeoutException:
            raise GraphError("The download timed out", "timeout") from None
        except (httpx.HTTPError, OSError):
            raise GraphError("The download could not be completed", "network") from None
        return total


    def put_range(self, url: str, data: bytes, start: int, total: int) -> Reply:
        """One fragment of a large-file upload session. The upload URL is a pre-authorized grant on a second host (OneDrive or SharePoint
        file hosts): the bearer token is never sent there, nothing is followed, and the URL never appears in an error. A fragment is
        repeated after a 429 or a 5xx (the same bytes for the same range are the same as once), as Microsoft's own guidance says."""
        why = _clean_url_problem(url, (), suffixes=self.download_suffixes)
        if why:
            raise GraphError(f"Blocked: the upload address was refused ({why}).", "blocked_host")
        h = {"User-Agent": "Trigami", "Content-Type": "application/octet-stream", "Content-Range": f"bytes {start}-{start + len(data) - 1}/{total}"}
        attempt = 0
        while True:
            try:
                with self._client() as c:
                    resp = c.put(url, content=data, headers=h)
                    reply = Reply(resp.status_code, dict(resp.headers), resp.content[:JSON_CAP])
            except httpx.TimeoutException:
                raise GraphError("The upload timed out", "timeout") from None
            except (httpx.HTTPError, OSError):
                raise GraphError("The upload could not be completed", "network") from None
            if (reply.status == 429 or 500 <= reply.status < 600) and attempt < self.max_retries:
                attempt += 1
                self._sleep(self._wait(reply, attempt))
                continue
            return reply

    def abort_upload(self, url: str) -> None:
        """Best effort: tell Microsoft to drop an unfinished upload session. Never raises."""
        try:
            if not _clean_url_problem(url, (), suffixes=self.download_suffixes):
                with self._client() as c:
                    c.delete(url, headers={"User-Agent": "Trigami"})
        except Exception:  # noqa: BLE001
            pass


def redirect_location(reply: Reply) -> str:
    return {k.lower(): v for k, v in reply.headers.items()}.get("location", "")
