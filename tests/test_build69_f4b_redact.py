"""Build 69, fix round F4b: the scrubber stays linear on hostile input, and the command, list and JSON spellings of a password are all removed."""
import re
import time

import pytest

from trigami import audit, cdp, fulllog, redact
from ._ci import SLOWDOWN
from ._pro import needs_pro

BIG = 200_000
LIMIT = 0.5 * SLOWDOWN

# The worst case for a pattern is its own opening text repeated, so every pattern gets these (and scrub() gets them all).
SEEDS = [
    "-eyJ", "eyJ", "eyJabcdefgh.eyJ", "eyJabcdefgh.eyJabcdefgh.", "sk-", "sk-ant-", "-sk-ant-", "AIza", "hf_", "gsk_", "glpat-", "github_pat_",
    "sk_live_", "npm_", "ghp_", "xoxb-", "AKIA", "1234567:", "bot123456:", "Bearer ", "basic ", "key ", "password=", "token: ", "auth ", "credential ",
    "http://", "https://a:", "http://u:p@", "a://b:", "FOO_PASS=", "--password ", "--pass=", "sshpass ", "sshpass -p ", "redis-cli ", "redis-cli -a ",
    "mysql ", "mysql -p", "7z ", "7z -p", "rar ", "curl ", "curl -u ", "curl -u a:", "wget ", "net use ", "net use \\\\h\\s ", "net use /u:a ",
    "sqlcmd ", "sqlcmd -P ", "zip -P ", "openssl ", "openssl -k ", "-passin ", "-passin pass:", "-passin \"pass:", "smbclient ", "smbclient -U ",
    "psexec ", "psexec -p ", "plink ", "plink -pw ", "cmdkey ", "cmdkey /pass:", "schtasks ", "schtasks /rp ", "docker login ", "docker login -p ",
    "ConvertTo-SecureString ", "\"a\" | ConvertTo-SecureString ", "['curl', '-u', ", "['curl', ", "['docker', 'login', ", "['mysql', '-p",
    "['x', '--password', ", "\"api_key\": ", "'", "\"", "ntfy.sh/", "https://ntfy.sh/", "BEGIN PRIVATE KEY",
]


def _patterns():
    out = []
    for mod in (redact, audit):
        for name, val in vars(mod).items():
            if isinstance(val, re.Pattern):
                out.append((f"{mod.__name__}.{name}", val))
            elif isinstance(val, list) and val and all(isinstance(x, re.Pattern) for x in val):
                out.extend((f"{mod.__name__}.{name}[{i}]", x) for i, x in enumerate(val))
    return out


def _timed(fn, arg):
    t = time.perf_counter()
    fn(arg)
    return time.perf_counter() - t


@needs_pro
def test_every_pattern_is_linear_on_its_worst_case():
    pats = _patterns()
    assert len(pats) > 40
    slow = []
    for seed in SEEDS:
        text = (seed * (BIG // len(seed) + 1))[:BIG]
        for name, rx in pats:
            # best of three: a real backtracking pattern is slow every time, a stalled runner is slow once (one run took 1.5 s here, 14 ms alone)
            if min(_timed(lambda t: [m for m in rx.finditer(t)], text) for _ in range(3)) > LIMIT:
                slow.append((name, seed))
    assert not slow, slow


@pytest.mark.parametrize("seed", ["-eyJ", "eyJ", "-sk-ant-", "sk-", "mysql ", "curl -u ", "net use \\\\h\\s ", "password=", "['curl', ", "\"api_key\": "])
def test_scrub_and_audit_redact_are_fast_on_adversarial_input(seed):
    text = (seed * (BIG // len(seed) + 1))[:BIG]
    assert _timed(redact.scrub, text) < 1.5 * SLOWDOWN   # all patterns together, with room for a slow test machine
    assert _timed(audit.redact, text) < LIMIT


def test_jwt_still_removed_and_not_inside_a_longer_word():
    jwt = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.dBjftJeZ4CVPmB92K27uhbUJU1p1r_wW1gFWFOEjXk"
    assert jwt not in redact.scrub(f"token was {jwt} ok")
    assert jwt not in redact.scrub(f'{{"x": "{jwt}"}}')


def test_hostile_page_text_is_cut_before_scrubbing():
    text = "-eyJ" * 200_000
    t = time.perf_counter()
    ev = cdp.clean_event({"method": "Runtime.x", "params": {"text": text, "list": [text]}})
    assert time.perf_counter() - t < 1.5
    assert len(ev["params"]["text"]) < 30_000
    t = time.perf_counter()
    out = fulllog._clean(text)
    assert time.perf_counter() - t < 1.5
    assert out.endswith("more characters]") and len(out) < fulllog.MAX_FIELD + 100


def test_fulllog_still_counts_what_it_cut():
    n = fulllog.MAX_FIELD
    assert fulllog._clean("a" * (n + 100)).endswith("[100 more characters]")
    assert fulllog._clean("a" * 100) == "a" * 100


LEAKS = [
    'curl -u "bob:SECRETPW" https://h/x', "curl -u 'bob:SECRETPW' https://h/x", 'curl -u "bob:two words" https://h/x',
    r"net use \\h\s /u:bob SECRETPW", r"net use \\h\s /user:bob SECRETPW",
    "smbclient -U 'dom\\bob%SECRETPW' //h/s", 'smbclient -U "dom\\bob%two words" //h/s',
    '7z a x.7z "-ptwo words" f', "7z a x.7z '-ptwo words' f", 'openssl enc -passin "pass:two words" -in f', "openssl enc -passin 'pass:two words' -in f",
    r"psexec \\h -u a -p SECRETPW cmd", "plink -pw SECRETPW h", "pscp -pw SECRETPW a h:b", "cmdkey /add:h /user:u /pass:SECRETPW",
    'cmdkey /add:h /user:u /pass:"two words"', "schtasks /create /tn t /tr x /ru u /rp SECRETPW", "docker login -u u -p SECRETPW",
    "docker login --password SECRETPW", "openssl enc -aes-256-cbc -k SECRETPW -in f", "rar a -hpSECRETPW x f", "rar a -pSECRETPW x f",
    '$s = ConvertTo-SecureString "SECRETPW" -AsPlainText -Force', "ConvertTo-SecureString -String 'SECRETPW' -AsPlainText",
    '"SECRETPW" | ConvertTo-SecureString -AsPlainText -Force',
    "['curl', '-u', 'bob:SECRETPW', 'http://x']", "['sqlcmd', '-S', 'h', '-P', 'SECRETPW']", "['mysql', '-u', 'r', '-pSECRETPW']",
    "['docker', 'login', '-p', 'SECRETPW']", "['x', '--password', 'SECRETPW']", "['/usr/bin/sshpass', '-p', 'SECRETPW', 'ssh', 'h']",
    '{"api_key": "SECRETPW"}', "{'password': 'SECRETPW'}", '{"password":"SECRETPW","n":1}', '{"client_secret" : "SECRETPW"}',
]


@pytest.mark.parametrize("text", LEAKS)
def test_password_spellings_are_scrubbed(text):
    out = redact.scrub(text)
    assert "SECRETPW" not in out and "two words" not in out and "words" not in out.replace("[redacted]", "")
    assert redact.PLACEHOLDER in out


@pytest.mark.parametrize("text", [
    "docker -p 8080:80 img", "docker run -p 8080:80 img", "mkdir -p a/b", "ls -p", "mysql -P 3306 -h db", "mysql -u root -h db",
    "['docker', 'run', '-p', '8080:80']", "['mysql', '-P', '3306']", "['mkdir', '-p', 'a/b']", "rar a x f", '{"max_tokens": 100}',
    '{"stream": true, "tokens": null}',
])
def test_ordinary_commands_and_counts_are_untouched(text):
    assert redact.scrub(text) == text
