"""A stand-in for `claude` and `codex` used by the fallback tests. Behavior comes from environment
variables so a test can script it. It records what it was given (argv, stdin, a few environment
variables) in the file named by FAKE_CLI_LOG. It never contacts anything."""

import json
import os
import sys
import time

argv = sys.argv[1:]
stdin = sys.stdin.read()
log = os.environ.get("FAKE_CLI_LOG")
if log:
    with open(log, "a", encoding="utf-8") as fh:
        fh.write(json.dumps({
            "argv": argv, "stdin": stdin, "cwd": os.getcwd(),
            "depth": os.environ.get("TRIGAMI_NESTED_DEPTH"),
            "anthropic_key": "ANTHROPIC_API_KEY" in os.environ,
            "openai_key": "OPENAI_API_KEY" in os.environ,
        }) + "\n")

mode = os.environ.get("FAKE_CLI_MODE", "ok")
kind = os.environ.get("FAKE_CLI_KIND", "claude")
reply = os.environ.get("FAKE_CLI_REPLY", "hello from the fake")

if mode == "sleep":
    time.sleep(60)
if argv[:2] == ["auth", "status"]:
    print(json.dumps({"loggedIn": mode != "signedout"}))
    sys.exit(0)
if argv[:2] == ["login", "status"]:
    print("Not logged in" if mode == "signedout" else "Logged in using ChatGPT")
    sys.exit(1 if mode == "signedout" else 0)
if kind == "claude":
    if mode == "oldclaude" and "--safe-mode" in argv:  # a claude program from before the flag existed
        sys.stderr.write("error: unknown option '--safe-mode'" + chr(10))
        sys.exit(1)
    if mode == "signedout":
        print(json.dumps({"type": "result", "is_error": True, "result": "Please log in first"}))
        sys.exit(1)
    print(json.dumps({"type": "result", "subtype": "success", "is_error": False, "result": reply,
                      "usage": {"input_tokens": 11, "cache_read_input_tokens": 4, "output_tokens": 7}}))
else:
    if mode == "signedout":
        print(json.dumps({"type": "error", "message": "401 not signed in"}))
        sys.exit(1)
    print(json.dumps({"type": "thread.started", "thread_id": "x"}))
    print(json.dumps({"type": "item.completed", "item": {"type": "reasoning", "text": "hmm"}}))
    print(json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": reply}}))
    print(json.dumps({"type": "turn.completed", "usage": {"input_tokens": 9, "output_tokens": 3}}))
