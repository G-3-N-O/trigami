"""2.0.0 (B3): the updater falls back to the GitHub Releases mirror when trigami.dev fails, with the same size, SHA-256
and publisher-signature checks. All HTTP is mocked (httpx.MockTransport or injected fetch functions); no network."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

import httpx
import pytest

from trigami import frozen, update

ROOT = Path(__file__).resolve().parent.parent
OWNER, REPO = "G-3-N-O", "trigami"
CONTENT = b"MZ" + os.urandom(4000)
SHA = hashlib.sha256(CONTENT).hexdigest()
CUR = ("1.22.1", "101")
ASSET_URL = f"https://github.com/{OWNER}/{REPO}/releases/download/v2.0.0/Trigami-Setup-2.0.0.exe"
API_URL = f"https://api.github.com/repos/{OWNER}/{REPO}/releases/latest"


@pytest.fixture
def gh(monkeypatch):
    monkeypatch.setattr(update, "GITHUB_OWNER", OWNER)
    monkeypatch.setattr(update, "GITHUB_REPO", REPO)
    monkeypatch.delenv(update.URL_ENV, raising=False)
    monkeypatch.delenv(update.PRETEND_ENV, raising=False)
    monkeypatch.setattr(frozen, "is_frozen", lambda: False)
    return update


def release(**over) -> dict:
    rel = {
        "tag_name": "v2.0.0", "draft": False, "prerelease": False, "published_at": "2026-12-04T06:00:00Z",
        "body": "Trigami 2.0.0\r\nSafety enforced in code.\r\nBuild: 102\r\nMinimum version: 1.19.0\r\n",
        "assets": [
            {"name": "latest.json", "size": 400, "browser_download_url": "https://example.invalid/x", "state": "uploaded"},
            {"name": "Trigami-Setup-2.0.0.exe", "size": len(CONTENT), "state": "uploaded",
             "browser_download_url": ASSET_URL, "digest": "sha256:" + SHA},
        ],
    }
    rel.update(over)
    return rel


def raw(rel) -> bytes:
    return json.dumps(rel).encode()


def good_sig(**over):
    d = {"status": "Valid", "signer_cn": update.PUBLISHER, "issuer_cn": "Microsoft ID Verified CS EOC CA 03",
         "ekus": [update.IDENTITY_EKUS[0], update.CODE_SIGNING_EKU], "file_version": "2.0.0.102", "product_name": "Trigami",
         "file_description": "Trigami Setup"}
    d.update(over)
    return d


# ---- off until configured ---------------------------------------------------------------------------------------------
def test_shipped_constants():
    assert (update.GITHUB_OWNER, update.GITHUB_REPO) == (OWNER, REPO) and update.github_enabled()
    assert update.github_api_url() == API_URL


def test_mirror_off_while_owner_is_placeholder(monkeypatch, tmp_path):
    monkeypatch.setattr(frozen, "is_frozen", lambda: False)
    monkeypatch.delenv(update.URL_ENV, raising=False)
    monkeypatch.setattr(update, "GITHUB_OWNER", "OWNER")
    assert not update.github_enabled()
    called = []
    r = update.check(tmp_path, fetch_fn=lambda u, **k: (None, "unreachable"),
                     github_fetch_fn=lambda u, **k: called.append(u) or (raw(release()), "ok"), cur=CUR)
    assert r["result"] == "unreachable" and called == [] and r["source"] == "site"
    with pytest.raises(update.ManifestError):
        update.parse_github_release(raw(release()))


def test_injected_site_fetch_never_reaches_github(gh, tmp_path):
    r = update.check(tmp_path, fetch_fn=lambda u, **k: (None, "unreachable"), cur=CUR)
    assert r["result"] == "unreachable" and r["source"] == "site"


# ---- parsing the release ----------------------------------------------------------------------------------------------
def test_parse_release(gh):
    m = update.parse_github_release(raw(release()))
    assert (m.version, m.build, m.url, m.sha256, m.size, m.min_version, m.date, m.source) == (
        "2.0.0", 102, ASSET_URL, SHA, len(CONTENT), "1.19.0", "2026-12-04", "github")
    assert m.notes == "Trigami 2.0.0\nSafety enforced in code."
    assert m.to_dict()["source"] == "github"
    assert update.Manifest.from_dict(m.to_dict()) == m


def test_parse_release_sha_from_notes_when_no_digest(gh):
    rel = release(body="Build: 102\nSHA256: " + SHA.upper() + "\n")
    del rel["assets"][1]["digest"]
    assert update.parse_github_release(raw(rel)).sha256 == SHA


@pytest.mark.parametrize("change", [
    lambda r: r.update(draft=True),
    lambda r: r.update(prerelease=True),
    lambda r: r.update(tag_name="2.0"),
    lambda r: r.update(tag_name="v2.0.0-rc1"),
    lambda r: r.update(body="no build line"),
    lambda r: r.update(body="Build: 102\nBuild: 103"),
    lambda r: r.update(assets=[]),
    lambda r: r["assets"][1].update(name="Trigami-Setup-1.9.0.exe"),
    lambda r: r["assets"].append(dict(r["assets"][1])),
    lambda r: r["assets"][1].update(state="starter"),
    lambda r: r["assets"][1].pop("digest"),
    lambda r: r["assets"][1].update(digest="sha512:" + SHA),
    lambda r: r.update(body="Build: 102\nSHA256: " + "cd" * 32),  # disagrees with the digest
    lambda r: r["assets"][1].update(size=0),
    lambda r: r["assets"][1].update(size=update.INSTALLER_MAX + 1),
    lambda r: r["assets"][1].update(browser_download_url="https://evil.example/Trigami-Setup-2.0.0.exe"),
    lambda r: r["assets"][1].update(browser_download_url=ASSET_URL.replace(OWNER, "someone-else")),
    lambda r: r["assets"][1].update(browser_download_url="https://trigami.dev/download/Trigami-Setup-2.0.0.exe"),
    lambda r: r["assets"][1].update(browser_download_url=ASSET_URL.replace("v2.0.0", "v1.0.0")),
    lambda r: r["assets"][1].update(browser_download_url="http" + ASSET_URL[5:]),
])
def test_parse_release_refuses(gh, change):
    rel = release()
    change(rel)
    with pytest.raises(update.ManifestError):
        update.parse_github_release(raw(rel))


def test_parse_release_refuses_junk(gh):
    for data in (b"", b"[]", b"not json", b"x" * (update.GITHUB_MAX + 1)):
        with pytest.raises(update.ManifestError):
            update.parse_github_release(data)


def test_saved_github_manifest_rejected_once_mirror_is_off(gh, monkeypatch):
    d = update.parse_github_release(raw(release())).to_dict()
    monkeypatch.setattr(update, "GITHUB_OWNER", "OWNER")
    with pytest.raises(update.ManifestError):
        update.Manifest.from_dict(d)
    with pytest.raises(update.ManifestError):
        update.Manifest.from_dict({**d, "source": "elsewhere"})


def test_site_manifest_may_name_the_github_asset(gh):
    """trigami.dev's latest.json may point at the GitHub release asset (production only); other GitHub links are refused."""
    d = {"version": "2.0.0", "build": 102, "url": ASSET_URL, "sha256": SHA, "size": 10}
    m = update.parse_manifest(json.dumps(d).encode(), test_mode=False, manifest_url=update.PRODUCTION_URL)
    assert m.url == ASSET_URL and m.source == "site"
    assert update.Manifest.from_dict(m.to_dict(), test_mode=False, manifest_url=update.PRODUCTION_URL) == m
    with pytest.raises(update.ManifestError):  # never in test mode
        update.parse_manifest(json.dumps(d).encode(), test_mode=True, manifest_url="http://127.0.0.1:9/update/latest.json")
    for bad in (ASSET_URL.replace("2.0.0.exe", "2.0.1.exe"), ASSET_URL.replace(OWNER, "x"), ASSET_URL + "?x=1",
                "https://github.com/G-3-N-O/trigami/archive/v2.0.0.zip"):
        with pytest.raises(update.ManifestError):
            update.parse_manifest(json.dumps({**d, "url": bad}).encode(), test_mode=False, manifest_url=update.PRODUCTION_URL)
    old = {**d, "url": "https://trigami.dev/download/Trigami-Setup-2.0.0.exe"}  # the 1.x form still works
    assert update.parse_manifest(json.dumps(old).encode(), test_mode=False, manifest_url=update.PRODUCTION_URL).url == old["url"]


def test_site_manifest_with_github_url_downloads(gh, tmp_path):
    m = update.Manifest("2.0.0", 102, ASSET_URL, SHA, len(CONTENT))
    path = update.download(m, tmp_path, transport=_download_transport([]))
    assert path.read_bytes() == CONTENT
    with pytest.raises(update.UpdateError):
        update.download(m, tmp_path, test_mode=True, manifest_url="http://127.0.0.1:9/update/latest.json",
                        transport=_download_transport([]))


def test_github_manifest_cannot_point_at_trigami_dev(gh):
    d = {"version": "2.0.0", "build": 102, "url": ASSET_URL, "sha256": SHA, "size": 10}
    with pytest.raises(update.ManifestError):
        update.Manifest.from_dict({**d, "url": "https://trigami.dev/download/Trigami-Setup-2.0.0.exe", "source": "github"})


# ---- check() ------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("site", [(None, "unreachable"), (None, "missing"), (b"{}", "ok"), (b"not json", "ok")])
def test_check_falls_back_to_github(gh, tmp_path, site):
    seen = []
    r = update.check(tmp_path, fetch_fn=lambda u, **k: site,
                     github_fetch_fn=lambda u, **k: seen.append((u, k["max_bytes"])) or (raw(release()), "ok"), cur=CUR)
    assert seen == [(API_URL, update.GITHUB_MAX)]
    assert r["result"] == "available" and r["source"] == "github" and r["manifest"].url == ASSET_URL
    st = update.load_state(tmp_path)
    assert st["last_result"] == "available" and st["available"]["source"] == "github"
    assert update.Manifest.from_dict(st["available"]).source == "github"


def test_check_site_ok_does_not_ask_github(gh, tmp_path):
    site = {"version": "1.22.1", "build": "101", "url": "https://trigami.dev/download/Trigami-Setup-1.22.1.exe",
            "sha256": SHA, "size": 10}
    r = update.check(tmp_path, fetch_fn=lambda u, **k: (json.dumps(site).encode(), "ok"),
                     github_fetch_fn=lambda u, **k: pytest.fail("GitHub asked although trigami.dev answered"), cur=CUR)
    assert r["result"] == "current" and r["source"] == "site"


def test_check_both_fail(gh, tmp_path):
    update.save_state(tmp_path, {"available": {"keep": 1}})
    r = update.check(tmp_path, fetch_fn=lambda u, **k: (None, "unreachable"),
                     github_fetch_fn=lambda u, **k: (None, "unreachable"), cur=CUR)
    assert r["result"] == "unreachable" and r["source"] == "site" and "github" in r["reason"]
    assert update.load_state(tmp_path)["available"] == {"keep": 1}  # an unreachable check keeps the last offer
    r = update.check(tmp_path, fetch_fn=lambda u, **k: (None, "unreachable"),
                     github_fetch_fn=lambda u, **k: (b"[]", "ok"), cur=CUR)
    assert r["result"] == "unreachable"


def test_check_github_current(gh, tmp_path):
    r = update.check(tmp_path, fetch_fn=lambda u, **k: (None, "unreachable"),
                     github_fetch_fn=lambda u, **k: (raw(release()), "ok"), cur=("2.0.0", "102"))
    assert r["result"] == "current" and r["manifest"] is None


def test_check_test_mode_never_asks_github(gh, tmp_path, monkeypatch):
    monkeypatch.setenv(update.URL_ENV, "http://127.0.0.1:9/update/latest.json")
    r = update.check(tmp_path, fetch_fn=lambda u, **k: (None, "unreachable"),
                     github_fetch_fn=lambda u, **k: pytest.fail("GitHub asked in test mode"), cur=CUR)
    assert r["result"] == "unreachable"


# ---- the real fetch path, mocked transport ------------------------------------------------------------------------------
def test_fetch_github_only_api_host(gh):
    hits = []

    def handler(req: httpx.Request):
        hits.append(str(req.url))
        if req.url.host == "api.github.com" and req.url.path.startswith("/repos/"):
            return httpx.Response(301, headers={"location": "https://api.github.com/repositories/42/releases/latest"})
        if req.url.path == "/repositories/42/releases/latest":
            return httpx.Response(200, stream=httpx.ByteStream(raw(release())))
        return httpx.Response(404)

    data, outcome = update.fetch_github(API_URL, opener=httpx.MockTransport(handler))
    assert outcome == "ok" and update.parse_github_release(data).version == "2.0.0"
    assert hits == [API_URL, "https://api.github.com/repositories/42/releases/latest"]

    def evil(req):
        return httpx.Response(302, headers={"location": "https://evil.example/latest.json"})
    assert update.fetch_github(API_URL, opener=httpx.MockTransport(evil)) == (None, "unreachable")
    assert update.fetch_github("https://evil.example/repos/x/y/releases/latest") == (None, "unreachable")


def test_fetch_github_rate_limited_is_missing(gh):
    t = httpx.MockTransport(lambda req: httpx.Response(403, json={"message": "API rate limit exceeded"}))
    assert update.fetch_github(API_URL, opener=t) == (None, "missing")


def _download_transport(hops: list, final_host="release-assets.githubusercontent.com"):
    def handler(req: httpx.Request):
        hops.append(str(req.url))
        if req.url.host == "github.com":
            return httpx.Response(302, headers={"location": f"https://{final_host}/github-production-release-asset/1?sp=r&sig=abc"})
        if req.url.host in update.GITHUB_ASSET_HOSTS:
            return httpx.Response(200, stream=httpx.ByteStream(CONTENT))
        return httpx.Response(404)
    return httpx.MockTransport(handler)


def test_download_and_verify_from_github(gh, tmp_path):
    m = update.parse_github_release(raw(release()))
    hops: list = []
    path = update.download(m, tmp_path, transport=_download_transport(hops))
    assert path.read_bytes() == CONTENT and hops[0] == ASSET_URL and "githubusercontent.com" in hops[1]
    locked = update.verify(path, m, CUR, sigcheck=lambda p: good_sig())
    try:
        assert locked.sha256 == SHA and locked.file_version == "2.0.0.102"
    finally:
        locked.close()


def test_github_download_refuses_other_hosts(gh, tmp_path):
    m = update.parse_github_release(raw(release()))
    hops: list = []
    with pytest.raises(update.UpdateError) as e:
        update.download(m, tmp_path, transport=_download_transport(hops, final_host="evil.example"))
    assert e.value.reason == update.R_UNREACHABLE and hops == [ASSET_URL]


def test_github_download_same_signature_checks(gh, tmp_path):
    m = update.parse_github_release(raw(release()))
    for sig, reason in ((good_sig(status="NotSigned"), update.R_NOT_SIGNED),
                        (good_sig(signer_cn="Someone Else"), update.R_NOT_SIGNED),
                        (good_sig(status="HashMismatch"), update.R_BAD_SIGNATURE),
                        (good_sig(file_version="2.0.0.99"), update.R_NOT_NEWER),
                        (good_sig(product_name="Other"), update.R_NOT_INSTALLER)):
        path = update.download(m, tmp_path, transport=_download_transport([]))
        with pytest.raises(update.UpdateError) as e:
            update.verify(path, m, CUR, sigcheck=lambda p, s=sig: s)
        assert e.value.reason == reason and not path.parent.exists()


def test_github_download_wrong_bytes(gh, tmp_path):
    rel = release()
    rel["assets"][1]["digest"] = "sha256:" + "00" * 32
    m = update.parse_github_release(raw(rel))
    with pytest.raises(update.UpdateError) as e:
        update.download(m, tmp_path, transport=_download_transport([]))
    assert e.value.reason == update.R_CHECKSUM


def test_site_manifest_may_redirect_to_github_in_production(gh, tmp_path):
    """trigami.dev (Cloudflare Pages) sends the large installer on to GitHub Releases; hash from trigami.dev."""
    m = update.Manifest("2.0.0", 102, "https://trigami.dev/download/Trigami-Setup-2.0.0.exe", SHA, len(CONTENT))
    hops: list = []

    def handler(req: httpx.Request):
        hops.append(req.url.host)
        if req.url.host == "trigami.dev":
            return httpx.Response(302, headers={"location": ASSET_URL})
        return _download_transport([]).handle_request(req)

    path = update.download(m, tmp_path, transport=httpx.MockTransport(handler))
    assert path.read_bytes() == CONTENT and hops == ["trigami.dev", "github.com", "release-assets.githubusercontent.com"]
    assert not update.download_hop_allowed(ASSET_URL, m, True, "http://127.0.0.1:9/update/latest.json")
    assert not update.download_hop_allowed(ASSET_URL.replace(OWNER, "x"), m, False, update.PRODUCTION_URL)
    assert not update.download_hop_allowed("https://github.com/" + OWNER + "/" + REPO + "/archive/x.zip", m, False,
                                           update.PRODUCTION_URL)


def test_site_manifest_no_github_redirect_while_mirror_off(monkeypatch):
    monkeypatch.setattr(frozen, "is_frozen", lambda: False)
    monkeypatch.setattr(update, "GITHUB_OWNER", "OWNER")
    m = update.Manifest("2.0.0", 102, "https://trigami.dev/download/Trigami-Setup-2.0.0.exe", SHA, 10)
    url = "https://github.com/OWNER/trigami/releases/download/v2.0.0/Trigami-Setup-2.0.0.exe"
    assert not update.download_hop_allowed(url, m, False, update.PRODUCTION_URL)


# ---- the site's latest.json is in the format the updater expects -------------------------------------------------------
def test_site_latest_json_format(gh):
    path = ROOT / "site" / "update" / "latest.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    # form A (trigami.dev/download, so 1.x copies update themselves) or form B (the GitHub asset); docs/RELEASE_READINESS.md
    version, build = update.current_version()
    assert (data["version"], str(data["build"])) == (version, build)
    filename = f"Trigami-Setup-{version}.exe"
    assert data["url"] in (f"https://github.com/{OWNER}/{REPO}/releases/download/v{version}/{filename}",
                           f"https://trigami.dev/download/{filename}")
    assert set(data) == {"version", "build", "url", "sha256", "size", "notes", "min_version", "date"}
    if len(str(data["sha256"])) == 64:  # filled in for a release: it must parse
        m = update.parse_manifest(path.read_bytes(), test_mode=False, manifest_url=update.PRODUCTION_URL)
        assert (m.version, m.build) == (version, int(build))
    else:  # the placeholders make the file invalid on purpose until the release fills them in
        with pytest.raises(update.ManifestError):
            update.parse_manifest(path.read_bytes(), test_mode=False, manifest_url=update.PRODUCTION_URL)
    filled = {**data, "sha256": SHA, "size": 123456}
    m = update.parse_manifest(json.dumps(filled).encode(), test_mode=False, manifest_url=update.PRODUCTION_URL)
    assert (m.version, m.build, m.min_version) == (version, int(build), "1.19.0")
