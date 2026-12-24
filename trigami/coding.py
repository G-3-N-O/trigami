"""Conservative prompt projection and per-run output-limit recovery. No I/O."""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass

_SCOPE = re.compile(r"(?i)\b(?:implement|write|complete|fix)\s+only\s+(?:the\s+)?(?:global\s+)?function\s+[\x60]?([a-z_]\w*)\b")
_DECL = re.compile(r"^([A-Za-z_]\w*)\(([^()\n]{0,200})\)[ \t]+(?=[a-zA-Z])")
_SHARED = re.compile(r"(?i)\b(?:acceptance|constraints?|requirements?|compatibility|all functions|"
                     r"every function|all implementations|global rules?|throughout|regardless|in all cases|"
                     r"test suite|shared|applies to|security|privacy|backwards?|user instructions?)\b")
_CODE = re.compile(r"(?i)\b(?:code|coding|implement|programming|debug|refactor|function|class|script|"
                   r"typescript|javascript|python|sql|pytest|compile|compiler|repository|codebase)\b"
                   r"|\.(?:py|[cm]?js|jsx|tsx?|rs|go|cs|java|cpp|rb|php|c|h|sql|sh|ps1)\b|[\x60]{3}")
_NO_TOOLS = re.compile(r"(?i)\b(?:do not use (?:external )?tools|no (?:external )?tools)\b")
_RAW = re.compile(r"(?i)\b(?:return|output|provide)\s+(?:only\s+)?(?:raw\s+)?(?:[\w+#-]+\s+)?(?:source|code)\b")
_TOOL = re.compile(r'(?i)<tool_call\b|"(?:tool|tool_calls|calls)"\s*:')
_MUTATION = re.compile(r'"(?:tool|name)"\s*:\s*"(write_file|edit_file)"')
_PATH = re.compile(r'"path"\s*:\s*("(?:[^"\\]|\\.)*")')


@dataclass(frozen=True)
class Scope:
    prompt: str
    target: str = ""
    raw: bool = False


def _phrases(text):
    words = re.findall(r"[a-z]{3,}", text.lower())
    return set(zip(words, words[1:], words[2:]))


def focus(task: str) -> Scope:
    """Only trim sibling contract entries in an explicitly single-function request.
    Leave introductions, examples, standalone constraints and trailing instructions intact.
    Ambiguous sections, repeated signatures and source blocks keep their original text.
    """
    if not task or len(task) > 100_000:
        return Scope(task)
    head = re.split(r"\r?\n[ \t]*\r?\n", task, maxsplit=1)[0]
    scopes = _SCOPE.findall(head)
    if len(scopes) != 1 or len(_SCOPE.findall(task)) != 1:
        return Scope(task)
    target = scopes[0]
    match = _SCOPE.search(head)
    if (re.search(r"(?i)\b(?:not|don't|never|example|quote)\s*$", head[:match.start()])
            or re.match(r"(?i)[\x60]?(?:\s+and\b|\s*[,/]\s*\w)", head[match.end():])):
        return Scope(task)
    raw = bool(_NO_TOOLS.search(head) and _RAW.search(head))
    original = Scope(task, target, raw)
    if len(task) < 700 or task.count("\n") > 2000 or '~~~' in task or chr(96) * 3 in task:
        return original
    blocks = re.split(r"(\r?\n[ \t]*\r?\n+)", task)
    # A numbered ticket heading can share a paragraph with its first signature.
    for i in range(len(blocks) - 1, 1, -2):
        match = re.match(r"(?i)^(?:#+\s*)?ticket [0-9]+\s*\r?\n(?:[=-]+\r?\n)?(?=\w+\()", blocks[i])
        if match:
            line = match[0].rstrip("\r\n")
            blocks[i:i+1] = [line, match[0][len(line):], blocks[i][match.end():]]
    entries = {}
    for i in range(2, len(blocks), 2):
        m = _DECL.match(blocks[i])
        if not m:
            continue
        if m[1] in entries or len(entries) >= 32:
            return original
        entries[m[1]] = i
    if target not in entries or len(entries) < 2:
        return original
    # Retain references transitively, including shared concepts such as a named
    # ordering rule. A relative reference needs the preceding definitions too.
    keep = {target}
    for name, i in entries.items():
        text = blocks[i]
        if _SHARED.search(text) or ("\n" in text.strip() and name != target):
            keep.add(name)
    common = "\n".join(b for i, b in enumerate(blocks) if i not in entries.values())
    phrases = {name: _phrases(blocks[i]) for name, i in entries.items()}
    while True:
        required = "\n".join(blocks[entries[name]] for name in keep)
        terms = set(re.findall(r"\w+", required))
        terms.update(re.findall(r"\b(\w+)\s*\(", common))
        terms.update(re.findall(r"(?i)\b(?:uses?|calls?|depends on|requires?|see|via)\s+[\x60]?(\w+)", common))
        shared = set().union(*(phrases[name] for name in keep))
        needed = {name for name in entries if name in terms or phrases[name] & shared}
        for name in keep:
            if re.search(r"(?i)\b(?:as above|defined above|preceding|previous function|as below|defined below)\b", blocks[entries[name]]):
                needed.update(n for n in entries if entries[n] < entries[name])
                if "below" in blocks[entries[name]].lower():
                    return original
        if needed <= keep:
            break
        keep.update(needed)
    isolated = bool(re.search(r"(?i)\b(?:other|remaining|sibling) (?:files and )?functions? "
                              r"(?:do(?:es)? not exist|are unavailable|are absent)\b", head))
    for name, i in entries.items():
        if name not in keep:
            # Keep the interface unless the user explicitly excluded all siblings.
            if isolated:
                blocks[i] = blocks[i - 1] = ""
            else:
                blocks[i] = _DECL.match(blocks[i])[0].strip()
    # Remove empty numbered headings only if all their contract text is gone.
    result = re.sub(r"(?im)^(?:#+\s*)?ticket [0-9]+[ \t]*(?:\r?\n[=-]+)?\s*\Z", "", "".join(blocks)).rstrip()
    return Scope(result, target, raw) if len(task) - len(result) >= 160 else original


def limited(reason):
    return str(reason or "").strip().lower() in {"length", "max_tokens", "max_output_tokens", "max_completion_tokens", "token_limit"}


class Recovery:
    """A single replacement reply, never concatenated with the discarded prefix."""
    def __init__(self, task, scope):
        self.scope = scope
        self.coding = bool(scope.target or _CODE.search(task))
        self.used = self.pending = self.blocked = self.replaced_write = False
        self.format_retry = False
        self.format_tries = 0  # replies in a row the server could not read
        self.executed = {}  # finished action -> the state of the file it left (None for anything but a file change)
        self.missing = set()

    def applies(self, turn, wrote):
        return bool(self.pending or self.coding or wrote or turn.tool_calls or _TOOL.search(turn.text or "") or _CODE.search(turn.text or ""))

    def begin_format_retry(self):
        """No part of a server-rejected response is available to replay."""
        self.used = self.pending = self.format_retry = True
        self.format_tries += 1

    def begin_help(self):
        """Build 121: a help step follows a reply that could not be used. As after a server-rejected one: a finished edit is not made twice."""
        self.used = self.pending = self.format_retry = True
        self.blocked = self.replaced_write = False
        self.missing.clear()

    def begin(self, turn):
        self.used = self.pending = True
        for call in turn.tool_calls:
            if call.name in ("edit_file", "write_file"):
                args = call.arguments if isinstance(call.arguments, dict) else {}
                self.missing.add(str(args.get("path") or ""))
        if not turn.tool_calls and _MUTATION.search(turn.text or ""):
            path = _PATH.search(turn.text)
            try:
                self.missing.add(json.loads(path[1]) if path else "")
            except ValueError:
                self.missing.add("")

    @staticmethod
    def key(tool, args):
        if tool in ("read_file", "list_files", "search_files", "plan", "recall"):
            return None
        if isinstance(args, dict):
            if tool in ("edit_file", "write_file"):
                path = str(args.get("path", "")).replace("\\", "/").removeprefix("./")
                args = (path, args.get("content"), args.get("old_text"), args.get("new_text"), bool(args.get("append")))
            elif tool == "shell":
                args = str(args.get("command", "")).strip()
        data = json.dumps([tool, args], sort_keys=True, default=str, ensure_ascii=True)
        return hashlib.sha256(data.encode()).digest()

    def reject(self, tool, args, key, state=None):
        """`state`: gives the state of a file (Toolbox.file_state). A finished edit counts as a repeat only while the file is as it left it."""
        if not self.pending:
            return False
        done = key in self.executed and (self.executed[key] is None or state is None or state(args.get("path")) == self.executed[key])
        if self.format_retry:  # the whole reply was dropped, so only a finished edit is refused; a command may always run again
            return self.blocked or (done and tool in ("edit_file", "write_file"))
        if self.blocked or self.replaced_write or done:
            return True
        if self.missing:
            return (tool not in ("edit_file", "write_file") or not isinstance(args, dict)
                    or ("" not in self.missing and args.get("path") not in self.missing))
        return False

    def record(self, tool, args, key, result, state=None):
        if key and result.status == "ok" and not str(result.text).startswith("error"):
            changed = tool in ("edit_file", "write_file") and isinstance(args, dict)
            self.executed[key] = state(args.get("path")) if changed and state else None
            if self.pending and tool in ("edit_file", "write_file") and isinstance(args, dict):
                self.replaced_write = True
                self.missing.discard(str(args.get("path") or ""))
                self.missing.discard("")

    def valid_answer(self, text):
        if not text.strip():
            return False
        if self.scope.raw:
            name = re.escape(self.scope.target)
            if text.lstrip().startswith(("{", "<tool_call", chr(96) * 3)):
                return False
            if re.search(r"(?i)\bpython\b", self.scope.prompt[:400]):
                import ast
                try:
                    return any(isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == self.scope.target
                               for node in ast.parse(text).body)
                except (SyntaxError, ValueError, RecursionError):
                    return False
            if re.search(r"(?i)\b(?:javascript|js)\b", self.scope.prompt[:400]):
                from .review import _JS_LITERAL
                source = _JS_LITERAL.sub(" ", text).strip()
                # Shape check only. Do not evaluate generated code or pretend to
                # parse JS regular expressions, templates or arbitrary syntax.
                declaration = re.search(rf"\bfunction\s+{name}\s*\(", source)
                if declaration:
                    return bool(re.search(r"\)\s*\{", source[declaration.end():]) and source.rstrip("; \r\n\t").endswith("}"))
                return bool(re.search(rf"\b(?:let|const|var)\s+{name}\s*=\s*(?:function\b|[^;]*=>)", source)
                            and not source.endswith(("{", "(", "[", ",", "=", "=>", "+")))
            return bool(re.search(rf"\b{name}\s*(?:\(|=)", text))
        return True
