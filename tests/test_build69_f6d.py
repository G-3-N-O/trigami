"""Build 69 F6 item 4: -p is a port for psql and redis-cli (not redacted); a few more command-line passwords are."""

from __future__ import annotations

import pytest

from trigami import redact

R = redact.PLACEHOLDER


@pytest.mark.parametrize("cmd", [
    "psql -p5432 -h localhost mydb",
    "psql -h db -p 5432 -U bob mydb",
    "redis-cli -p6380 ping",
    "redis-cli -h cache -p 6380 info",
    "['psql', '-p5432', 'mydb']",
    "['redis-cli', '-p6380', 'ping']",
])
def test_a_port_is_not_a_password(cmd):
    assert redact.scrub(cmd) == cmd


def test_real_passwords_are_still_removed():
    assert redact.scrub("redis-cli -a hunter2 ping") == "redis-cli -a " + R + " ping"
    assert redact.scrub("['redis-cli', '-a', 'hunter2']") == "['redis-cli', '-a', '" + R + "']"
    assert "hunter2" not in redact.scrub("mysql -uroot -phunter2 db")
    assert "hunter2" not in redact.scrub("['mysql', '-phunter2']")


@pytest.mark.parametrize("cmd,secret", [
    ("net user bob hunter2 /add", "hunter2"),
    ('net user "Bob Smith" hunter2 /add', "hunter2"),
    ("winrs -r:host -u:bob -p:hunter2 dir", "hunter2"),
    ("winrs /p:hunter2 -r:host dir", "hunter2"),
    ("net use \\\\host\\share /persistent:no hunter2", "hunter2"),
    ("net use Z: \\\\host\\share /persistent:no hunter2 /user:bob", "hunter2"),
    ("-pass pass:hunter2 -in a.key", "hunter2"),
    ("x\n-pass pass:hunter2", "hunter2"),
])
def test_more_command_line_passwords(cmd, secret):
    out = redact.scrub(cmd)
    assert secret not in out and R in out


@pytest.mark.parametrize("cmd", [
    "net user bob /add",
    "net user bob",
    "net use \\\\host\\share /persistent:no",
    "net use \\\\host\\share /delete",
])
def test_no_password_nothing_removed(cmd):
    assert redact.scrub(cmd) == cmd
