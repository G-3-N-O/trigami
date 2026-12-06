"""Fakes for the desktop-control tests: a fake screen, fake input, a fake bar, a fake card and a fake audit log. Nothing here is real."""

from __future__ import annotations

import copy

from trigami.desktop import guard
from trigami.desktop.backend import Backend
from trigami.desktop.guard import Elem, Me, Win
from trigami.desktop.indicator import Indicator
from trigami.desktop.inputs import Inputs
from trigami.desktop.session import Ctx, Deps, Session

START = 1000.0


def notepad(hwnd=10, **kw) -> Win:
    d = dict(hwnd=hwnd, pid=100 + hwnd, image="notepad", image_path="C:\\Windows\\notepad.exe", cls="Notepad", title="Untitled - Notepad",
             rect=(0, 0, 800, 600), owner=0, visible=True, cloaked=False, created=100.0, integrity=0x2000, sid="S-1-5-21-me", elevated=False,
             child_classes=(), trigami_child=False)
    d.update(kw)
    return Win(**d)


def trigami_win(hwnd=1) -> Win:
    return notepad(hwnd, image="trigami", image_path="C:\\t\\trigami.exe", cls="TrigamiWindow", title="Trigami", trigami_child=True, rect=(900, 0, 1200, 600))


def edit(eid="e1", **kw) -> Elem:
    d = dict(id=eid, role="Edit", name="Text editor", automation_id="15", enabled=True, value="hello", has_value=True, read_only=False, is_password=False,
             has_focus=True, rect=(10, 40, 700, 500), runtime_id=(42, 1))
    d.update(kw)
    return Elem(**d)


class FakeBackend(Backend):
    available = True
    uia_available = True

    def __init__(self, windows=None, elems=None):
        self.windows = windows if windows is not None else [notepad(), trigami_win()]
        self.fg = 10
        self.elems = elems if elems is not None else [edit()]
        self.focused_elem: Elem | None = self.elems[0] if self.elems else None
        self.state = ""
        self.cur = (5, 5)
        self.stamp = 1
        self.point_hwnd: int | None = None  # what is under every point; None: the foreground window
        self.invoke_ok = True
        self.focused_calls = 0
        self.invoked: list = []
        self.onfocus = None
        self.shot = b"\x89PNG fake"
        self.me_value = Me(pid=1, image="trigami", integrity=0x2000, sid="S-1-5-21-me", started=50.0)

    def list_windows(self): return [copy.copy(w) for w in self.windows]
    def window(self, hwnd): return next((copy.copy(w) for w in self.windows if w.hwnd == hwnd), None)
    def foreground(self): return self.window(self.fg)
    def at_point(self, x, y): return self.window(self.point_hwnd if self.point_hwnd is not None else self.fg)
    def desktop_state(self): return self.state
    def cursor(self): return self.cur
    def last_input(self): return self.stamp
    def me(self): return self.me_value
    def tree(self, hwnd, max_n=300, depth=8, store=True): return [copy.copy(e) for e in self.elems]
    def element(self, hwnd, eid): return next((copy.copy(e) for e in self.elems if e.id == eid), None)

    def focused(self):
        self.focused_calls += 1
        return copy.copy(self.focused_elem) if self.focused_elem is not None else None

    def focus(self, hwnd, eid):
        self.fg = hwnd
        self.focused_elem = self.element(hwnd, eid)
        if self.onfocus:
            self.onfocus()
        return True

    def invoke(self, hwnd, eid):
        self.invoked.append(eid)
        return self.invoke_ok

    def password_rects(self, hwnd): return [e.rect for e in self.elems if e.is_password]
    def screenshot(self, win, extra_rects): return self.shot


class FakeInputs(Inputs):
    def __init__(self):
        self.events: list = []
        self.hook = None
        self.released = 0
        self.ok = True

    def _ev(self, *e):
        self.events.append(e)
        if self.hook:
            self.hook(self, e)
        return self.ok

    def move(self, x, y): return self._ev("move", x, y)
    def click(self, x, y, button="left", double=False): return self._ev("click", x, y, button, double)
    def wheel(self, x, y, clicks): return self._ev("wheel", x, y, clicks)
    def type_chars(self, text): return self._ev("type", text)
    def press(self, mods, key): return self._ev("press", tuple(mods), key)
    def release_all(self): self.released += 1


class FakeBar(Indicator):
    def __init__(self, error=""):
        self.error, self.up, self.stop = error, True, False
        self.closed = False

    def start(self): return self.error
    def alive(self): return self.up and not self.closed
    def stop_requested(self): return self.stop
    def close(self): self.closed = True


class FakeAudit:
    def __init__(self):
        self.rows: list = []
        self.ok = True

    def event(self, kind, **fields):
        if not self.ok:
            return False
        self.rows.append((kind, fields))
        return True


class Clock:
    def __init__(self):
        self.t = 0.0
        self.sleeps: list = []

    def mono(self): return self.t
    def time(self): return START + self.t

    def sleep(self, s):
        self.sleeps.append(s)
        self.t += s


class Rig:
    """A session with every back end faked."""

    def __init__(self, backend=None, answers=None, settings=None, cloud=False, cloud_ok=False, run="r1", chat="c1", context="screen", extra=None,
                 scrub_registered=None, pictures=None, elevated=False, uac=False):
        self.be = backend or FakeBackend()
        self.inp = FakeInputs()
        self.bar = FakeBar()
        self.audit = FakeAudit()
        self.clock = Clock()
        self.cards: list = []
        self.answers = answers if answers is not None else (lambda shown, choices: "once")
        self.canceled = False
        self.cloud, self.cloud_ok = cloud, cloud_ok

        def ask(ctx, shown, choices):
            self.cards.append((shown, [c[0] for c in choices]))
            a = self.answers(shown, choices)
            return a

        self.deps = Deps(backend=self.be, inputs=self.inp, make_indicator=lambda chord: self.bar, ask=ask, audit=self.audit,
                         settings=settings or guard.Settings(), extra=extra, scrub=lambda t: t, scrub_registered=scrub_registered or (lambda t: t),
                         elevated=lambda: elevated, uac_prompt=lambda: uac, clock=self.clock.time, mono=self.clock.mono, sleep=self.clock.sleep,
                         pictures_dir=pictures)
        self.ctx = Ctx(chat_id=chat, run_id=run, context=context, is_canceled=lambda: self.canceled, model_cloud=lambda: self.cloud,
                       cloud_ok=lambda: self.cloud_ok)
        self.s = Session(self.ctx, self.deps)

    def start(self) -> str:
        return self.s.start()

    def go(self, **args) -> str:
        return self.s.call(args)[0]

    def ready(self):
        """Started, window list read, tree of window w1 read."""
        assert self.start() == ""
        self.go(action="windows")
        self.go(action="tree", window=self.wid())
        self.cards.clear()
        return self

    def wid(self, image="notepad") -> str:
        for k, h in self.s.wins.items():
            w = self.be.window(h)
            if w and w.image == image:
                return k
        raise KeyError(image)
