"""Build 76, item 163: scrubber gaps. Every secret below is a fake value built at run time."""


from trigami import audit, redact, runcard
from trigami.share.secret_store import FileSecrets


def _fake_pypi() -> str:
    return "pypi-" + "AgEIcHlwaS5vcmc" + "FAKEFAKE" * 8


def test_password_on_the_next_line_is_redacted():
    tok = _fake_pypi()
    text = f"[pypi]\nusername = __token__\npassword = {tok}\n"
    for fn in (audit.redact, redact.scrub):
        out = fn(text)
        assert tok not in out
        assert "FAKEFAKE" not in out
        assert "password = [redacted]" in out


def test_separator_stops_at_line_end():
    out = audit.redact("api_key\nhello world")
    assert "hello world" in out   # the next line is not the value of a name at the end of a line


def test_value_on_the_line_after_an_equals_or_colon_is_redacted():
    for text, secret in (("password:\n  hunter2-secret", "hunter2-secret"),
                         ('"api_key":\n  "abcdef123456"', "abcdef123456"),
                         ("token =\n  abcdef123456", "abcdef123456"),
                         ("username = __token__\npassword = abcdef123456", "abcdef123456")):
        for fn in (audit.redact, redact.scrub):
            assert secret not in fn(text), text
    # the `__token__` line does not eat the next line
    assert "next line" in audit.redact("username = __token__\nnext line")


def test_card_lines_drop_every_format_and_filler_character():
    odd = ["؜", "⁠", "⁡", "⁤", "­", "᠎", "ㅤ", "ﾠ", "ᅟ", "ᅠ",
           "︀", "️", chr(0xE0100), chr(0xE01EF), "‍"]
    for ch in odd:
        assert runcard._clean_line(f"a{ch}b") == "ab", hex(ord(ch))
    assert runcard._clean_line("plain text 100%") == "plain text 100%"


def test_bare_pypi_token_is_redacted():
    tok = _fake_pypi()
    assert audit.redact(f"upload with {tok} now") == "upload with [redacted] now"
    assert tok not in redact.scrub(f"x {tok}")
    assert audit.redact("pypi-short") == "pypi-short"   # not a token


def test_secret_store_file_values_are_scrubbed(tmp_path):
    store = FileSecrets(tmp_path / "client-secrets.json")
    fake = "Zz9-" + "fake-host-pw-" + "Q" * 6
    store.set("remote:password:lab-box", fake)
    store.set("remote:askpass:3", "lab-box")
    text = (tmp_path / "client-secrets.json").read_text(encoding="utf-8")
    assert fake in text
    for fn in (audit.redact, redact.scrub):
        out = fn(text)
        assert fake not in out
    # a plain count under a similar name is kept
    # a plain quoted count under a similar name is not touched by the quoted-name pattern
    assert audit._SECRET_QUOTED_KEY.sub(audit._quoted_key_sub, '{"remote:max_tokens:x": "100"}') == '{"remote:max_tokens:x": "100"}'


def test_existing_redactions_still_hold():
    assert "hunter22" not in audit.redact("password: hunter22")
    assert "hunter22" not in audit.redact('{"password": "hunter22"}')
    assert "abcdefghijk" not in audit.redact("token=abcdefghijk")
    assert "sk-abcdefgh1234" not in audit.redact("key sk-abcdefgh1234")
    assert audit.redact('{"max_tokens": 100}') == '{"max_tokens": 100}'


def test_card_lines_drop_invisible_and_bidi_characters():
    nasty = "Run‮ evil​.py⁦﻿ now" + "".join(chr(0xE0000 + c) for c in (0x41, 0x42, 0x7F))
    card = runcard.build_card("done", 1, 1.0, {"next_steps": [nasty], "not_verified": ["a‏b"]})
    text = runcard.card_text(card)
    for ch in ("‮", "​", "⁦", "﻿", "‏", chr(0xE0041), chr(0xE007F)):
        assert ch not in text
    assert "Run evil.py now" in text
    assert "ab" in text
    assert runcard._clean_line("​‌") == ""
