"""Executor: the only code path that runs tools. policy.check() runs first,
every time. There is no bypass."""

from __future__ import annotations

import copy
from dataclasses import dataclass, replace
from typing import Callable

from .browser import redact_browse_args
from . import preflight, steer, workplace
from .nextstep import add_next
from .policy import ALLOW, CONFIRM, DENY, Decision, Policy
from .projectrule import is_project_command
from .remote.gate import EDIT_CHECK, REMOTE_TOOLS, THIS_COMPUTER_NOTE, drop_local_host, local_equivalent
from .tools import Toolbox, validate_args

PREFLIGHT_TOOLS = ("shell", "remote_run", "remote_job_start")  # build 61 (9d)

# confirm(tool, args, reason) -> True to run the call. Must be interactive
# (a human decision). The default declines everything.
ConfirmFn = Callable[[str, dict, str], bool]


# Shell calls that run without a click and are therefore guarded (protect.py): they cannot change the files git,
# editors and Python run by themselves. A command the person approved, or one allowed by a blanket setting they chose
# (Braveheart, Trusted machine, "allow all"), keeps its own rule name and is not guarded.
GUARDED_RULES = frozenset({"shell.project_rule", "job.acceptance", "team.check"})

# The prompts a job's own acceptance command may skip (see Executor.run, harness_command).
HARNESS_WAIVED_RULES = frozenset({"shell.not_allowlisted", "shell.unsafe_characters", "shell.unusual_flag"})


def decline_all(tool: str, args: dict, reason: str) -> bool:
    return False


def truncate(text: str, limit: int) -> str:
    """Keep the head and tail of long output, drop the middle."""
    if limit <= 0 or len(text) <= limit:
        return text
    head = limit * 2 // 3
    tail = limit - head
    dropped = len(text) - head - tail
    return f"{text[:head]}\n[... {dropped} characters truncated ...]\n{text[-tail:]}"


@dataclass
class ToolResult:
    status: str  # ok | denied | declined | invalid
    text: str
    # For status "invalid" only: unknown_tool | bad_args | bad_name. Informational for the agent loop; it never affects a verdict.
    kind: str = ""
    # A project-relative picture the tool made for the model to see (view_page, browse); "" when none.
    image: str = ""
    # The call's arguments as they may be logged or shown (a typed browse text hidden or cut); None = show them as they are.
    shown_args: object = None
    # Build 72: every project-relative picture of the call (view_document makes several; `image` is the first), and pictures a tool
    # handed over directly as (note, data URL) (a desktop-control screenshot, a picture on a network machine: it has no project path and is
    # never saved in the project).
    images: tuple = ()
    pictures: tuple = ()


PICTURE_TOOLS = ("view_page", "browse", "view_document")  # tools whose pictures are queued for the model
DESKTOP_TOOL = "ext-trigami-desktop__desktop"
DATA_PICTURE_TOOLS = (DESKTOP_TOOL, "remote_read_file")  # tools that hand their pictures over directly: no file in the project
DESKTOP_PICTURE_NOTE = "a picture of a window on this computer's screen (untrusted screen content)"


class Executor:
    def __init__(
        self,
        policy: Policy,
        toolbox: Toolbox,
        confirm: ConfirmFn = decline_all,
        max_output_chars: int = 8000,
        audit=None,
    ):
        self.only: frozenset[str] | None = None  # build 127: the only tool names that may run; None: every tool in the toolbox
        # build 127: a team job's ideas and check turns and checker's tests put no question to anyone. What is set here answers
        # where a question would have been put, without ever showing one (an automatic yes of the person's own, or no). None: ask.
        self.silent: ConfirmFn | None = None
        self.policy = policy
        self.toolbox = toolbox
        if getattr(policy, "own_file", False) is None and hasattr(toolbox, "is_task_file"):
            policy.own_file = toolbox.is_task_file  # the Safe-project rule's "a file this task made" (deletes)
        if getattr(policy, "office_own", False) is None and hasattr(toolbox, "made_by_write_file"):
            policy.office_own = toolbox.made_by_write_file  # build 72: a file write_file made in this run opens with Office without a card
        office = getattr(toolbox, "office", None)
        if office is not None and getattr(policy, "office_place", False) is None:
            policy.office_place = office.places.resolve  # 1.22.0: make_* with a place: the saved place of that name
            policy.office_shared_ok = office.shared_ok  # shared libraries already approved this session
        if getattr(policy, "edit_result", False) is None and hasattr(toolbox, "edit_preview"):
            policy.edit_result = toolbox.edit_preview  # build 81 review H1: edit_file is judged on the whole file it would leave
        if hasattr(toolbox, "max_edit_bytes") and isinstance(getattr(policy, "max_write_bytes", None), int):
            toolbox.max_edit_bytes = min(toolbox.max_edit_bytes, policy.max_write_bytes)  # build 81: an edit never makes a file write_file would be refused
        self.confirm = confirm
        self.max_output_chars = max_output_chars
        self.audit = audit  # AuditLog or None; records every decision
        # The Decision behind the call being checked or confirmed right now. The confirm
        # callback keeps its 3-argument form; a GUI broker reads rule and locked from here.
        # The executor runs on one thread at a time, so a plain attribute is enough.
        self.last_decision = None
        # A HookList whose before_tool_call may tighten a verdict (extensions, ARCHITECTURE 1.9).
        self.pre_hooks = None
        # on_result(name, args, status, full_text): told of every call that ran, with the output BEFORE it is
        # truncated, so the verification gate (gate.py) judges what really happened, not what the model was shown.
        self.on_result = None
        # Build 65: skill_marker(tool, args) -> "<skill>/<file>" or "". Set by skills_retrieve.attach. Words only: the mark goes to
        # the audit row and the approval card's reason; it never changes a verdict.
        self.skill_marker = None

    def _skill_mark(self, name: str, args: object) -> str:
        fn = self.skill_marker
        if fn is None or name not in ("write_file", "edit_file", "shell"):
            return ""
        try:
            return str(fn(name, args) or "")
        except Exception:
            return ""

    def _tighten(self, name: str, args: object, decision: Decision) -> Decision:
        """Keep the stricter of the policy verdict and any veto from a before_tool_call hook. A hook can
        add a deny or a confirm; it can never lower a deny or a confirm, because only vetoes are read."""
        if self.pre_hooks is None or decision.verdict == DENY:
            return decision
        from .track import ToolCallCtx  # track imports this module, so import it late
        def ask(why: str) -> Decision:
            # Build 72 security review: when the policy already asks, its card keeps its own rule (and with it the broker's
            # never-answer-by-itself list, e.g. doc.office_foreign or exfil.after_read); the extension's reason is only added to it.
            if decision.verdict == CONFIRM:
                return replace(decision, reason=f"{decision.reason}; {why}" if decision.reason else why, locked=True)
            return Decision(CONFIRM, why, locked=True, rule="ext.hook_confirm")

        hook_name, hook_args = name, args
        if name == "edit_file" and isinstance(args, dict):  # build 81: hooks that watch write_file see an edit as the write it is
            edit_content = getattr(self.policy, "edit_content", None)
            whole = edit_content(args) if callable(edit_content) else args.get("new_text")  # the whole file the edit leaves, else the new text
            hook_name, hook_args = "write_file", {"path": args.get("path"), "content": whole}
        elif name == "remote_edit_file" and isinstance(args, dict):  # build 125: the same for a file on another machine (the new text: the file is there)
            hook_name, hook_args = "remote_write_file", {"host": args.get("host"), "path": args.get("path"), "content": args.get("new_text")}
        try:
            vetoes = self.pre_hooks.before_tool_call(ToolCallCtx(0, hook_name, copy.deepcopy(hook_args), "pending", ""))
        except Exception:  # a hook list that breaks must not open anything: ask the person
            return ask("an extension's check failed to run")
        for v in vetoes:
            if v.verdict == DENY:
                return Decision(DENY, f"the extension '{v.source}' blocked this call: {v.reason}", rule="ext.hook_deny")
        for v in vetoes:
            if v.verdict == CONFIRM:
                return ask(f"the extension '{v.source}' asks you first: {v.reason}")
        return decision

    def _runs_the_project(self, args: dict, decision: Decision) -> bool:
        """The check turn of a team job: a command that only runs the project's own files or tests (`is_project_command`, inside
        the sandbox) needs no question, network block or not: the milestone tests run that code unasked already."""
        s = self.policy.settings
        if not (decision.verdict == CONFIRM and not decision.locked and decision.rule in HARNESS_WAIVED_RULES and s.shell != "ask"
                and s.sandbox == "on"):
            return False
        return is_project_command(args.get("command"), self.policy.root,
                                  lambda part: self.policy._shell_allowlist_check(part).verdict == ALLOW, own_file=self.policy.own_file)

    @staticmethod
    def _nobody(decision: Decision) -> Decision:
        return replace(decision, reason=f"nobody was asked, this run puts no question: {decision.reason}")

    def _whole_veto(self, args: dict, asked: Decision, whole: str) -> str:
        """Build 125: what the extensions say to the whole file a remote edit leaves, asked just before it is written ("" = go on). A question
        that was already on the approval card is not asked again; a new one refuses the edit, because this is no moment to stop and ask."""
        got = self._tighten("remote_write_file", {"host": args.get("host"), "path": args.get("path"), "content": whole}, Decision(ALLOW, ""))
        if got.verdict == ALLOW or (got.verdict == asked.verdict == CONFIRM and got.reason and asked.reason.endswith(got.reason)):
            return ""
        self._audit("remote_edit_file", args, Decision(DENY, got.reason, rule=got.rule), None)
        return got.reason + ("" if got.verdict == DENY else ". Use remote_write_file with the whole content, so the person can be asked")

    def _shown_args(self, name: str, args: object, decision) -> object:
        """The arguments for the audit row and the UI event: a browse fill's text hidden when the field is a password
        field or the call went through the password ask, cut to 40 characters otherwise."""
        if name == "recall":  # build 64: past-chat searches log only the size of the query (the tool adds the hit count)
            q = args.get("query") if isinstance(args, dict) else None
            return {"query_chars": len(q) if isinstance(q, str) else 0}
        if name == "remember_picture":  # names only: no file path, no free text
            a = args if isinstance(args, dict) else {}
            return {k: str(a.get(k, ""))[:60] for k in ("camera", "name", "kind")}
        if name != "browse" or not isinstance(args, dict):
            return args
        hidden = decision.rule in ("browse.sensitive", "browse.ext_sensitive", "browse.ext_password", "browse.worker_sensitive")
        if not hidden and args.get("action") in ("fill", "type"):
            try:
                probe = self.policy.browse_probe
                hidden = bool(probe is not None and (probe(args) or {}).get("password"))
            except Exception:
                hidden = True  # when in doubt, hide it
        return redact_browse_args(name, args, hidden)

    def _audit(self, name: str, args: object, decision, approved: bool | None, skill: str = "") -> bool:
        if self.audit is None:
            return True
        extra = {"skill": skill} if skill else {}
        return self.audit.record(
            name, self._shown_args(name, args, decision), verdict=decision.verdict, auto_allowed=decision.auto_allowed,
            reason=decision.reason, confirmed=approved, **extra,
        )

    place: workplace.Place | None = None  # build 125: the machine this run's project is on (set by open_session); None: this computer

    def fill_host(self, name: object, args: object) -> None:
        """Build 125: the one place that names the project's machine in a remote call that names none. Done in the arguments themselves,
        before anything looks at them, so the policy, the approval card, the audit row and the page all see the machine that is used."""
        if self.place is not None and isinstance(name, str) and name in REMOTE_TOOLS and isinstance(args, dict) and not str(args.get("host") or "").strip():
            args["host"] = self.place.machine

    def refusal(self, name: object, args: object) -> str:
        """Build 125: the one place that says no to the tools of this computer in a project on a machine ("" when the call may go on),
        whoever makes the call: the model in either format, a batched call, an extension or Trigami itself."""
        if self.place is None or not isinstance(name, str):
            return ""
        if local_equivalent(name, args, getattr(self.policy, "_remote", None) or ()) is not None:
            return f"{workplace.REFUSED}{self.place.machine}. Leave host out to use it."
        return workplace.refusal(self.place, self.toolbox.root, name, args)

    def run(self, name: str, args: object, origin: str = "", harness_command: bool = False) -> ToolResult:
        """Run one tool call and end every refusal or failure with one "Next:" line (build 61, 9b)."""
        res = self._run(name, args, origin, harness_command)
        res.text = steer.neutralize(res.text)  # what a tool returned (local, remote, fetched page) cannot imitate a line Trigami adds below (review M4: no "[" gate; look-alike brackets count)
        text = add_next(res.status, res.kind, res.text)
        if name in PREFLIGHT_TOOLS and res.status == "ok" and isinstance(args, dict):  # build 61 (9d): known waits-forever patterns
            line = preflight.warning_line(args.get("command"))
            if line:
                text = f"{text}\n{steer.HARNESS_TAG} {line}"
        return res if text == res.text else replace(res, text=text)

    def _run(self, name: str, args: object, origin: str = "", harness_command: bool = False) -> ToolResult:
        """Run one tool call. `origin` is set only for a call an extension makes through its API: such a
        call also meets a protected-path check that Braveheart does not skip (Policy.extension_origin_guard).
        `harness_command` marks a shell command the job loop chose itself (a milestone's acceptance command): an
        ordinary approval prompt for it is waived, but a deny and every locked rule still apply."""
        if not isinstance(name, str):
            return ToolResult("invalid", "error: tool name must be a string", "bad_name")
        if self.only is not None and name not in self.only:  # build 127: a read-only turn of a team job: no other name runs
            return ToolResult("invalid", f"error: unknown tool '{name[:80]}'", "unknown_tool")
        self.fill_host(name, args)
        elsewhere = self.refusal(name, args) if name in self.toolbox.specs else ""
        if elsewhere:
            return ToolResult("held", elsewhere, "held")
        mapped = (local_equivalent(name, args, getattr(self.policy, "_remote", None) or ())
                  if name in self.toolbox.specs else None)  # a hidden remote tool stays unknown
        if isinstance(mapped, str):
            return ToolResult("ok", mapped)
        if mapped is not None:
            # A model gave "localhost" (or "this machine") as the host: run the same thing through the ordinary local
            # tool, so the same policy checks, deny rules and approval apply, and say where it ran.
            res = self._run(mapped[0], mapped[1], origin, harness_command)
            return replace(res, text=f"({THIS_COMPUTER_NOTE})\n{res.text}")
        spec = self.toolbox.specs.get(name)
        if spec is None:
            return ToolResult("invalid", f"error: unknown tool '{name[:80]}'", "unknown_tool")
        if name not in REMOTE_TOOLS and "host" not in spec.parameters.get("properties", {}):
            args = drop_local_host(args)  # {"host": "localhost"} on a local tool means "here"
        err = validate_args(spec, args)
        if err:
            return ToolResult("invalid", f"error: {err}", "bad_args")
        repeat = getattr(spec.func, "repeat", None)
        if name == "save_lesson" and repeat is not None and repeat(args):
            return ToolResult("ok", spec.func.repeat_text)  # build 94: the same lesson again is a no-op: no audit row, nothing stored
        guard = self.policy.extension_origin_guard(name, args, origin) if origin else None
        decision = guard if guard is not None else self.policy.check(name, args)
        decision = self._tighten(name, args, decision)
        if (harness_command and name == "shell" and decision.verdict == CONFIRM and not decision.locked
                and decision.rule in HARNESS_WAIVED_RULES and self.policy.settings.shell != "ask"):
            # Only "this program is not on the allowlist" kinds of prompt: a command the person set to be asked about
            # ("shell: ask"), a secret file, a recursive flag and every locked rule still stop for an answer.
            decision = Decision(ALLOW, decision.reason, auto_allowed=True, rule="job.acceptance")
        if self.silent is not None and name == "shell" and self._runs_the_project(args, decision):
            decision = Decision(ALLOW, "runs the project's own files or tests, inside the project folder (OS sandbox on)",
                                auto_allowed=True, rule="team.check")
        if (name in ("write_file", "edit_file", "make_spreadsheet", "make_document", "make_slides") and decision.verdict == CONFIRM
                and not decision.locked and decision.rule == "file.overwrite" and getattr(self.toolbox, "created_by_this_run", lambda _a: False)(args)):
            # Safe-project rule, files: a file this task (or an earlier run of the same job) created and that still holds
            # its own last write may be rewritten (a fix to its own new code); a file that was already there still asks.
            decision = Decision(ALLOW, decision.reason, auto_allowed=True, rule="project.own_file")
        self.last_decision = decision
        skill_mark = self._skill_mark(name, args)  # build 65: "from a skill" is a note on the audit row and the card, nothing more
        shown = self._shown_args(name, args, decision)  # decided now: the page may change once the call has run
        approved: bool | None = None
        if decision.verdict == CONFIRM and name in ("write_file", "edit_file", "make_spreadsheet", "make_document", "make_slides"):
            # Ask nothing for a write the tool is about to refuse (an existing file not read in this run; an edit whose text is not found).
            early = getattr(self.toolbox, "edit_error" if name == "edit_file" else "read_first_error", lambda _a: "")(args)
            if early:
                self._audit(name, args, Decision(DENY, "refused before asking: the file was not read first" if name == "write_file"
                                                 else "refused before asking: the edit cannot be made",
                                                 rule="file.read_first" if name == "write_file" else "file.edit_refused"), None)
                if self.on_result is not None:
                    try:
                        self.on_result(name, args, "ok", early)
                    except Exception:
                        pass
                return ToolResult("ok", truncate(early, self.max_output_chars))
        if decision.verdict == CONFIRM:
            try:
                # Build 37: the card, the phone ask and the terminal prompt show what the audit row shows: a password is
                # never written there (the call itself still gets the real text).
                card = args
                if name == "browse" and isinstance(shown, dict) and str(shown.get("text", "")).startswith("[typed text hidden"):
                    card = shown  # only the hidden form: an ordinary text that is asked about is shown in full
                reason = decision.reason
                if skill_mark:
                    from .skills_retrieve import card_line
                    reason = reason + "\n" + card_line(skill_mark)
                approved = bool((self.silent or self.confirm)(name, card, reason))
            except Exception:
                approved = False
            if self.silent is not None and not approved:
                approved = None  # nobody said no
        if name == "browse" and approved and decision.rule == "browse.ask":
            self.policy.browse_asked = True  # one yes per session: later browse calls in it do not ask again
        as_logged = self._nobody(decision) if decision.verdict == CONFIRM and approved is None else decision
        logged = self._audit(name, args, as_logged, approved, skill_mark)
        if decision.verdict == DENY:
            return ToolResult("denied", f"DENIED: {decision.reason}", shown_args=shown)
        if decision.verdict == CONFIRM and not approved:
            return ToolResult("declined", f"DECLINED: the user did not approve this call ({decision.reason})",
                              shown_args=shown)
        if decision.auto_allowed and not logged and not self.policy.settings.braveheart:
            # An automatic yes must always leave a record; no record, no run.
            return ToolResult("denied", "DENIED: the audit log could not be written, so this automatic action was not run",
                              shown_args=shown)
        if name == "shell" and hasattr(self.toolbox, "shell_guarded"):
            self.toolbox.shell_guarded = decision.verdict == ALLOW and approved is None and decision.rule in GUARDED_RULES
        if name == "view_document" and hasattr(self.toolbox, "office_approved"):
            # only the person's yes to the Office card, for this call, opens a file that is neither this run's own nor in a listed folder
            self.toolbox.office_approved = decision.verdict == CONFIRM and approved is True and decision.rule == "doc.office_foreign"
        check = EDIT_CHECK.set(lambda whole: self._whole_veto(args, decision, whole)) if name == "remote_edit_file" and self.pre_hooks is not None else None
        try:
            out = spec.func(args)
        except Exception as exc:
            out = f"error: tool failed: {type(exc).__name__}"
        finally:
            if check is not None:
                EDIT_CHECK.reset(check)
        if name == "view_document" and self.audit is not None:
            note = getattr(getattr(self.toolbox, "docview", None), "safety_note", "")
            if note:  # Braveheart "open all" opened a file the scanner failed: the audit log says so
                self.audit.record("view_document_safety_check", {"path": str(args.get("path", ""))[:300] if isinstance(args, dict) else ""},
                                  verdict="allow", auto_allowed=True, reason=note, confirmed=None)
        block = getattr(self.toolbox, "last_block", "") if name == "shell" else ""
        if block:
            out = self._sandbox_blocked(name, args, out, block)
        if self.on_result is not None:
            try:
                self.on_result(name, args, "ok", out)
            except Exception:  # evidence is bookkeeping: a break in it must never stop or change the call
                pass
        images: tuple = ()
        if name in PICTURE_TOOLS:
            if hasattr(self.toolbox, "take_images"):
                images = tuple(self.toolbox.take_images())
            else:
                one = getattr(self.toolbox, "take_image", lambda: "")()
                images = (one,) if one else ()
        pictures = tuple(getattr(self.toolbox, "take_data_pictures", lambda: [])()) if name in DATA_PICTURE_TOOLS else ()
        return ToolResult("ok", truncate(out, self.max_output_chars), image=images[0] if images else "", shown_args=shown,
                          images=images, pictures=pictures)

    def _sandbox_blocked(self, name: str, args: dict, out: str, block: str) -> str:
        """The OS sandbox refused something. Say so plainly and let the user pick: run the command once
        without the sandbox, or leave it blocked (turning the sandbox off is the card's setting link)."""
        reason = (f"{block} (Trigami read this from the command's output, so check it). Run this command once without the sandbox? "
                  "(To stop sandboxing commands, turn the sandbox off in Settings, Safety.)")
        decision = Decision(CONFIRM, reason, rule="sandbox.blocked")
        self.last_decision = decision
        try:
            approved = bool((self.silent or self.confirm)(name, args, reason))
        except Exception:
            approved = False
        if self.silent is not None and not approved:
            self._audit(name, args, self._nobody(decision), None)
        else:
            self._audit(name, args, decision, approved)
        if not approved:
            return out + chr(10) + "The user did not allow it to run without the sandbox."
        rerun = Decision(ALLOW, "run once without the sandbox, allowed by the user", auto_allowed=False,
                         rule="sandbox.allow_once")
        self._audit(name, args, rerun, True)
        try:
            return self.toolbox.shell(args, unsandboxed=True)
        except Exception as exc:
            return f"error: tool failed: {type(exc).__name__}"
