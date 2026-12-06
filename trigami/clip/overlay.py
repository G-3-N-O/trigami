"""The two small windows of Clip, drawn with tkinter (standard library) on one dedicated thread: the full-screen
region picker (a frozen, dimmed copy of the screen; drag a rectangle; Esc or right click cancels) and the
"Ask Trigami about this..." box (Enter sends, Esc cancels). Tk is imported only here, only when needed, so a
build without tkinter just reports Clip as unavailable. Nothing here blocks the web server: the service calls
`select_region` and `ask_question` from its own worker thread and waits."""

from __future__ import annotations

import base64
import concurrent.futures
import importlib.util
import queue
import sys
import threading
from typing import Callable

from ..eyes.frames import Frame, png_bytes
from . import imaging

WAIT_SECONDS = 300


def tk_available() -> bool:
    return importlib.util.find_spec("tkinter") is not None


def _dpi_aware() -> None:
    """Per-monitor DPI awareness for this thread before any window exists, so Tk reports real pixels."""
    import ctypes
    try:
        fn = ctypes.windll.user32.SetThreadDpiAwarenessContext
        fn.restype, fn.argtypes = ctypes.c_void_p, [ctypes.c_void_p]
        if fn(ctypes.c_void_p(-4)):
            return
    except (AttributeError, OSError):
        pass
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except (AttributeError, OSError):
        pass


def dimmed_ppm(frame: Frame, percent: int = 45) -> bytes:
    """A binary PPM of the frame at `percent` brightness (what the backdrop shows)."""
    d = frame.data
    rgb = bytearray(frame.width * frame.height * 3)
    rgb[0::3], rgb[1::3], rgb[2::3] = d[2::4], d[1::4], d[0::4]
    table = bytes(i * percent // 100 for i in range(256))
    return f"P6 {frame.width} {frame.height} 255\n".encode() + bytes(rgb.translate(table))


class TkOverlay:
    """`select_region(frame)` -> (left, top, right, bottom) in frame pixels, or None if canceled.
    `ask_question(default)` -> the text, or None if canceled."""

    def __init__(self) -> None:
        self._q: queue.Queue = queue.Queue()
        self._thread: threading.Thread | None = None
        self._ready = threading.Event()
        self._err = ""
        self._stopping = False
        self._lock = threading.Lock()
        self._pending: set = set()  # futures of picker or question windows that have not answered (build 51)

    # ---- thread ----
    def _ensure(self) -> None:
        with self._lock:
            if self._thread is None or not self._thread.is_alive():
                self._ready.clear()
                self._err, self._stopping = "", False
                self._thread = threading.Thread(target=self._run, name="clip-tk", daemon=True)
                self._thread.start()
        self._ready.wait(10.0)
        if self._err:
            raise RuntimeError(self._err)

    def _run(self) -> None:
        try:
            if sys.platform == "win32":
                _dpi_aware()
            import tkinter as tk
            root = tk.Tk()
            root.withdraw()
        except Exception as e:  # no tkinter, or no desktop to draw on
            self._err = f"The picture windows could not open ({e})."
            self._ready.set()
            return
        self._tk, self._root = tk, root

        def pump() -> None:
            try:
                while True:
                    job = self._q.get_nowait()
                    try:
                        job()
                    except Exception:
                        pass
            except queue.Empty:
                pass
            if self._stopping:
                root.quit()
            else:
                root.after(40, pump)

        root.after(40, pump)
        self._ready.set()
        try:
            root.mainloop()
        finally:
            self._cancel_pending()
            try:
                root.destroy()
            except Exception:
                pass

    def _cancel_pending(self) -> None:
        """Build 51: a flow waiting on a picker or question window that is being stopped gets "canceled" (None) at once, not
        after WAIT_SECONDS."""
        with self._lock:
            futs, self._pending = list(self._pending), set()
        for f in futs:
            if not f.done():
                f.set_result(None)

    def stop(self) -> None:
        t = self._thread
        self._stopping = True
        self._cancel_pending()
        if t is not None:
            t.join(3.0)
        self._thread = None

    def _run_job(self, build: Callable[[concurrent.futures.Future], None]):
        self._ensure()
        fut: concurrent.futures.Future = concurrent.futures.Future()
        with self._lock:
            self._pending.add(fut)

        def job() -> None:
            try:
                build(fut)
            except Exception as e:
                if not fut.done():
                    fut.set_exception(e)

        self._q.put(job)
        try:
            return fut.result(timeout=WAIT_SECONDS)
        finally:
            with self._lock:
                self._pending.discard(fut)

    # ---- the region picker ----
    def select_region(self, frame: Frame):
        return self._run_job(lambda fut: self._build_picker(frame, fut))

    def _build_picker(self, frame: Frame, fut: concurrent.futures.Future) -> None:
        tk, root = self._tk, self._root
        top = tk.Toplevel(root)
        top.attributes("-fullscreen", True)
        top.attributes("-topmost", True)
        top.update_idletasks()
        cw, ch = top.winfo_screenwidth(), top.winfo_screenheight()
        canvas = tk.Canvas(top, width=cw, height=ch, highlightthickness=0, bd=0, cursor="crosshair", bg="black")
        canvas.pack(fill="both", expand=True)
        try:
            photo = tk.PhotoImage(data=dimmed_ppm(frame))
        except tk.TclError:  # an older Tk without PPM data: fall back to a PNG
            photo = tk.PhotoImage(data=base64.b64encode(png_bytes(frame)).decode("ascii"))
        canvas.create_image(0, 0, image=photo, anchor="nw")
        canvas.image = photo  # keep a reference or Tk drops the picture
        canvas.create_text(cw // 2, 28, fill="white", font=("Segoe UI", 14),
                           text="Drag to choose the part of the screen to ask about. Esc cancels.")
        state = {"start": None, "box": None, "done": False}

        def finish(result) -> None:
            if state["done"]:
                return
            state["done"] = True
            try:
                top.destroy()
            except Exception:
                pass
            fut.set_result(result)

        def press(e) -> None:
            state["start"] = (e.x, e.y)
            if state["box"]:
                canvas.delete(state["box"])
            state["box"] = canvas.create_rectangle(e.x, e.y, e.x, e.y, outline="#4ea1ff", width=2)

        def drag(e) -> None:
            if state["start"] and state["box"]:
                canvas.coords(state["box"], state["start"][0], state["start"][1], e.x, e.y)

        def release(e) -> None:
            if not state["start"]:
                return
            rect = imaging.drag_to_frame_rect(state["start"], (e.x, e.y), (cw, ch), (frame.width, frame.height))
            state["start"] = None
            if rect is None:  # too small: a slip, let them try again
                if state["box"]:
                    canvas.delete(state["box"])
                    state["box"] = None
                return
            finish(rect)

        canvas.bind("<ButtonPress-1>", press)
        canvas.bind("<B1-Motion>", drag)
        canvas.bind("<ButtonRelease-1>", release)
        for w in (top, canvas):
            w.bind("<Escape>", lambda _e: finish(None))
        canvas.bind("<ButtonPress-3>", lambda _e: finish(None))
        top.protocol("WM_DELETE_WINDOW", lambda: finish(None))
        top.focus_force()
        canvas.focus_set()

    # ---- the question box ----
    def ask_question(self, default: str = ""):
        return self._run_job(lambda fut: self._build_ask(default, fut))

    def _build_ask(self, default: str, fut: concurrent.futures.Future) -> None:
        tk, root = self._tk, self._root
        top = tk.Toplevel(root)
        top.title("Trigami")
        top.attributes("-topmost", True)
        top.resizable(False, False)
        tk.Label(top, text="Ask Trigami about this...", font=("Segoe UI", 12)).pack(padx=14, pady=(14, 4), anchor="w")
        var = tk.StringVar(value=default)
        entry = tk.Entry(top, textvariable=var, width=56, font=("Segoe UI", 11))
        entry.pack(padx=14, pady=4)
        tk.Label(top, text="Enter sends it. Esc cancels. Leave it empty to send just the picture.",
                 font=("Segoe UI", 9), fg="#666666").pack(padx=14, pady=(2, 12), anchor="w")
        top.update_idletasks()
        w, h = top.winfo_reqwidth(), top.winfo_reqheight()
        x, y = (top.winfo_screenwidth() - w) // 2, max(40, top.winfo_screenheight() // 3)
        top.geometry(f"+{x}+{y}")
        state = {"done": False}

        def finish(result) -> None:
            if state["done"]:
                return
            state["done"] = True
            try:
                top.destroy()
            except Exception:
                pass
            fut.set_result(result)

        entry.bind("<Return>", lambda _e: finish(var.get().strip()))
        for w_ in (top, entry):
            w_.bind("<Escape>", lambda _e: finish(None))
        top.protocol("WM_DELETE_WINDOW", lambda: finish(None))
        top.focus_force()
        entry.focus_force()
