"""Clip (build 46): hotkey parsing, config, region math, clipboard bitmap reading, the service flow with fakes,
and the off-Windows answer. No real screen, hotkey, window or clipboard is touched."""

import re
import struct
import tempfile
import unittest
import zlib
from pathlib import Path
from unittest import mock

from trigami.clip import ClipHooks, ClipService, availability, config, imaging, parse_hotkey
from trigami.clip import clipboard, service
from trigami.eyes.capture import Grab
from trigami.eyes.frames import Frame
from trigami.eyes.privacy import WindowInfo


def png_size(png: bytes) -> tuple[int, int]:
    assert png[:8] == b"\x89PNG\r\n\x1a\n"
    return struct.unpack(">II", png[16:24])


def png_pixels(png: bytes) -> bytes:
    """RGB bytes of the PNG our writer makes (filter 0 on every row)."""
    w, h = png_size(png)
    i, idat = 8, b""
    while i < len(png):
        n = struct.unpack(">I", png[i:i + 4])[0]
        if png[i + 4:i + 8] == b"IDAT":
            idat += png[i + 8:i + 8 + n]
        i += 12 + n
    raw = zlib.decompress(idat)
    return b"".join(raw[y * (w * 3 + 1) + 1:(y + 1) * (w * 3 + 1)] for y in range(h))


def solid(w, h, bgra=(10, 20, 30, 255)):
    return Frame(w, h, bytes(bgra) * (w * h))


def make_dib(w, h, bpp, pixels_rgb, top_down=False, bitfields=False):
    """pixels_rgb: list of rows (top row first), each a list of (r, g, b)."""
    stride = ((w * bpp + 31) // 32) * 4
    rows = []
    for row in pixels_rgb:
        b = bytearray()
        for r, g, bl in row:
            b += bytes([bl, g, r]) + (b"\x00" if bpp == 32 else b"")
        b += b"\x00" * (stride - len(b))
        rows.append(bytes(b))
    if not top_down:
        rows.reverse()
    comp = 3 if bitfields else 0
    head = struct.pack("<IiiHHIIiiII", 40, w, -h if top_down else h, 1, bpp, comp, stride * h, 2835, 2835, 0, 0)
    if bitfields:
        head += struct.pack("<III", 0xFF0000, 0xFF00, 0xFF)
    return head + b"".join(rows)


class HotkeyTests(unittest.TestCase):
    def test_accepts_the_usual_forms(self):
        mods, vk, shown = parse_hotkey("Win+Alt+S")
        self.assertEqual((mods, vk, shown), (0x8 | 0x1, ord("S"), "Win+Alt+S"))
        self.assertEqual(parse_hotkey("ctrl + alt + k")[2], "Ctrl+Alt+K")
        self.assertEqual(parse_hotkey("Alt+F9")[1], 0x78)
        self.assertEqual(parse_hotkey("Win+Ctrl+Shift+1")[2], "Win+Ctrl+Shift+1")

    def test_refuses_plain_keys_and_shift_only(self):
        for bad in ("S", "", "   ", "Shift+S", "Alt", "Ctrl+Alt", "Alt+Alt+S", "Foo+S", "Alt+Enter", "Alt+F25"):
            with self.assertRaises(ValueError, msg=bad):
                parse_hotkey(bad)
        with self.assertRaises(ValueError):
            parse_hotkey(None)  # type: ignore[arg-type]

    def test_snipping_tools_key_is_refused_in_plain_words(self):
        for text in ("Win+Shift+S", "shift+win+s"):
            with self.assertRaises(ValueError) as cm:
                parse_hotkey(text)
            self.assertIn("Snipping Tool", str(cm.exception))
        parse_hotkey("Win+Shift+D")  # only that one combination


class ConfigTests(unittest.TestCase):
    def test_default_off_and_round_trip(self):
        with tempfile.TemporaryDirectory() as d:
            home = Path(d)
            cfg = config.load(home)
            self.assertFalse(cfg.enabled)
            self.assertEqual(cfg.hotkey, "Win+Alt+S")
            cfg.enabled, cfg.hotkey = True, "ctrl+alt+k"
            config.save(home, cfg)
            again = config.load(home)
            self.assertTrue(again.enabled)
            self.assertEqual(again.hotkey, "Ctrl+Alt+K")

    def test_bad_values_cannot_be_saved_and_bad_files_fall_back(self):
        with tempfile.TemporaryDirectory() as d:
            home = Path(d)
            with self.assertRaises(ValueError):
                config.save(home, config.ClipConfig(True, "Win+Shift+S"))
            self.assertFalse(config.path_for(home).exists())
            config.path_for(home).write_text('{"enabled": "yes", "hotkey": "S"}', encoding="utf-8")
            cfg = config.load(home)
            self.assertFalse(cfg.enabled)  # only a real true turns it on
            self.assertEqual(cfg.hotkey, "Win+Alt+S")
            config.path_for(home).write_text("not json", encoding="utf-8")
            self.assertFalse(config.load(home).enabled)


class RegionTests(unittest.TestCase):
    def test_drag_in_any_direction_gives_the_same_rect(self):
        a = imaging.drag_to_frame_rect((10, 20), (110, 220), (1000, 500), (1000, 500))
        self.assertEqual(a, (10, 20, 110, 220))
        for s, e in (((110, 220), (10, 20)), ((110, 20), (10, 220)), ((10, 220), (110, 20))):
            self.assertEqual(imaging.drag_to_frame_rect(s, e, (1000, 500), (1000, 500)), a)

    def test_scale_between_canvas_and_frame(self):
        # a 1.5x scaled screen drawn at 1280x720 over a 1920x1080 picture
        r = imaging.drag_to_frame_rect((100, 100), (300, 200), (1280, 720), (1920, 1080))
        self.assertEqual(r, (150, 150, 450, 300))
        # and the other way: frame smaller than the canvas
        r = imaging.drag_to_frame_rect((200, 200), (400, 400), (2000, 1000), (1000, 500))
        self.assertEqual(r, (100, 100, 200, 200))

    def test_clamped_to_the_screen_and_tiny_selection_ignored(self):
        self.assertEqual(imaging.drag_to_frame_rect((-50, -50), (5000, 5000), (800, 600), (800, 600)), (0, 0, 800, 600))
        self.assertIsNone(imaging.drag_to_frame_rect((10, 10), (14, 300), (800, 600), (800, 600)))
        self.assertIsNone(imaging.drag_to_frame_rect((10, 10), (10, 10), (800, 600), (800, 600)))

    def test_crop_takes_exactly_those_pixels(self):
        data = bytearray()
        for y in range(4):
            for x in range(6):
                data += bytes([x, y, 0, 255])
        out = imaging.crop(Frame(6, 4, bytes(data)), (2, 1, 5, 3))
        self.assertEqual((out.width, out.height), (3, 2))
        self.assertEqual(bytes(out.data[0:4]), bytes([2, 1, 0, 255]))
        self.assertEqual(bytes(out.data[-4:]), bytes([4, 2, 0, 255]))

    def test_shrink_caps_the_long_side_and_leaves_small_pictures(self):
        small = solid(100, 50)
        self.assertIs(imaging.shrink(small, 1600), small)
        big = imaging.shrink(solid(3200, 1000), 1600)
        self.assertEqual((big.width, big.height), (1600, 500))
        tall = imaging.shrink(solid(500, 4000), 1600)
        self.assertEqual((tall.width, tall.height), (200, 1600))
        self.assertEqual(png_size(imaging.to_png(solid(3200, 1000))), (1600, 500))


class DibTests(unittest.TestCase):
    ROWS = [[(255, 0, 0), (0, 255, 0), (0, 0, 255)], [(10, 20, 30), (40, 50, 60), (70, 80, 90)]]  # top row first

    def rgb_of(self, frame):
        d = frame.data
        return [tuple(d[i * 4:i * 4 + 3][::-1]) for i in range(frame.width * frame.height)]

    def test_24_bit_bottom_up(self):
        f = imaging.parse_dib(make_dib(3, 2, 24, self.ROWS))
        self.assertEqual((f.width, f.height), (3, 2))
        self.assertEqual(self.rgb_of(f), [p for row in self.ROWS for p in row])

    def test_32_bit_bottom_up_and_top_down(self):
        expected = [p for row in self.ROWS for p in row]
        for td in (False, True):
            f = imaging.parse_dib(make_dib(3, 2, 32, self.ROWS, top_down=td))
            self.assertEqual(self.rgb_of(f), expected)
            self.assertTrue(all(f.data[i] == 255 for i in range(3, len(f.data), 4)))  # opaque

    def test_32_bit_with_bit_masks(self):
        f = imaging.parse_dib(make_dib(3, 2, 32, self.ROWS, bitfields=True))
        self.assertEqual(self.rgb_of(f), [p for row in self.ROWS for p in row])

    def test_becomes_a_png_with_the_same_pixels(self):
        png = imaging.to_png(imaging.parse_dib(make_dib(3, 2, 24, self.ROWS)))
        self.assertEqual(png_size(png), (3, 2))
        self.assertEqual(png_pixels(png), bytes(c for row in self.ROWS for p in row for c in p))

    def test_bad_input_is_a_plain_error(self):
        good = make_dib(3, 2, 24, self.ROWS)
        for bad in (b"", good[:30], good[:-4], make_dib(3, 2, 24, self.ROWS)[:40] + b"", ):
            with self.assertRaises(ValueError):
                imaging.parse_dib(bad)
        with self.assertRaises(ValueError):
            imaging.parse_dib(struct.pack("<IiiHHIIiiII", 40, 3, 2, 1, 8, 0, 0, 0, 0, 0, 0) + b"\0" * 64)

    def test_formats_prefer_the_bitmap_then_the_png(self):
        dib = make_dib(3, 2, 24, self.ROWS)
        fake_png = imaging.to_png(solid(5, 5))
        self.assertEqual(png_size(clipboard.png_from_formats(dib, fake_png)), (3, 2))
        self.assertEqual(clipboard.png_from_formats(None, fake_png), fake_png)
        self.assertEqual(clipboard.png_from_formats(b"junk", fake_png), fake_png)
        with self.assertRaises(clipboard.ClipboardError) as cm:
            clipboard.png_from_formats(None, None)
        self.assertIn("no picture", str(cm.exception))


class FakeCapturer:
    def __init__(self, frame=None, windows=()):
        self.frame = frame or solid(200, 100)
        self.windows = list(windows)
        self.grabs = 0

    def grab_full(self):
        self.grabs += 1
        return Grab(self.frame, (0, 0), 1.0)

    def scan_windows(self):
        return self.windows


class FakeOverlay:
    def __init__(self, rect=(20, 10, 120, 60), question="what is this?"):
        self.rect, self.question, self.stopped, self.asked = rect, question, False, 0

    def select_region(self, frame):
        return self.rect

    def ask_question(self, default=""):
        self.asked += 1
        return self.question

    def stop(self):
        self.stopped = True


class FakeKey:
    result = (True, "")
    instances = []

    def __init__(self, on_press):
        self.on_press, self.started, self.stopped = on_press, None, False
        FakeKey.instances.append(self)

    def start(self, hotkey):
        self.started = hotkey
        return FakeKey.result

    def stop(self):
        self.stopped = True


class ServiceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        self.sent, self.said = [], []
        FakeKey.result, FakeKey.instances = (True, ""), []

    def tearDown(self):
        self.tmp.cleanup()

    def make(self, **kw):
        hooks = ClipHooks(deliver=lambda png, q: self.sent.append((png, q)), home=self.home,
                          notify=self.said.append, capturer=kw.pop("capturer", FakeCapturer()),
                          overlay=kw.pop("overlay", FakeOverlay()), key_factory=FakeKey,
                          run_async=lambda fn: fn(), **kw)
        return ClipService(hooks)

    def test_off_by_default_registers_nothing(self):
        svc = self.make()
        st = svc.start()
        self.assertTrue(st["available"])
        self.assertFalse(st["enabled"])
        self.assertFalse(st["registered"])
        self.assertEqual(FakeKey.instances, [])

    def test_turning_on_registers_the_saved_shortcut_and_off_removes_it(self):
        svc = self.make()
        st = svc.configure(enabled=True, hotkey="ctrl+alt+k")
        self.assertTrue(st["enabled"] and st["registered"])
        self.assertEqual(FakeKey.instances[-1].started, "Ctrl+Alt+K")
        st = svc.configure(enabled=False)
        self.assertFalse(st["registered"])
        self.assertTrue(FakeKey.instances[-1].stopped)
        with self.assertRaises(ValueError):
            svc.configure(hotkey="Win+Shift+S")
        svc.stop()

    def test_a_taken_shortcut_is_reported_in_words(self):
        FakeKey.result = (False, "Windows says another program already uses Win+Alt+S. Choose a different shortcut.")
        st = self.make().configure(enabled=True)
        self.assertTrue(st["enabled"])
        self.assertFalse(st["registered"])
        self.assertIn("already uses", st["message"])

    def test_full_flow_sends_the_cropped_picture_and_question(self):
        cap = FakeCapturer(solid(200, 100))
        svc = self.make(capturer=cap)
        svc.configure(enabled=True)
        FakeKey.instances[-1].on_press()  # the hotkey
        self.assertEqual(cap.grabs, 1)
        self.assertEqual(len(self.sent), 1)
        png, q = self.sent[0]
        self.assertEqual(png_size(png), (100, 50))
        self.assertEqual(q, "what is this?")

    def test_empty_question_gets_a_default_and_cancel_sends_nothing(self):
        svc = self.make(overlay=FakeOverlay(question=""))
        svc.capture_flow()
        self.assertEqual(self.sent[0][1], service.DEFAULT_QUESTION)
        self.sent.clear()
        self.make(overlay=FakeOverlay(rect=None)).capture_flow()
        self.make(overlay=FakeOverlay(question=None)).capture_flow()
        self.assertEqual(self.sent, [])

    def test_a_private_window_in_the_region_blocks_the_send(self):
        bank = WindowInfo(hwnd=1, title="Sign in to your bank", process="chrome.exe", rect=(100, 0, 200, 100))
        svc = self.make(capturer=FakeCapturer(windows=[bank]), overlay=FakeOverlay(rect=(20, 10, 120, 60)))
        svc.capture_flow()
        self.assertEqual(self.sent, [])
        self.assertIn("private window", self.said[-1])
        # a region that misses it is fine
        self.make(capturer=FakeCapturer(windows=[bank]), overlay=FakeOverlay(rect=(0, 0, 90, 60))).capture_flow()
        self.assertEqual(len(self.sent), 1)

    def test_a_second_press_while_busy_is_ignored(self):
        svc = self.make()
        self.assertTrue(svc._busy.acquire(blocking=False))
        svc.capture_flow()
        self.assertEqual(self.sent, [])
        svc._busy.release()

    def test_deliver_failure_is_reported_not_raised(self):
        def boom(png, q):
            raise RuntimeError("no chat")
        hooks = ClipHooks(deliver=boom, home=self.home, notify=self.said.append, capturer=FakeCapturer(),
                          overlay=FakeOverlay(), key_factory=FakeKey, run_async=lambda fn: fn())
        ClipService(hooks).capture_flow()
        self.assertIn("no chat", self.said[-1])

    def test_last_clipboard_with_and_without_a_question(self):
        png = imaging.to_png(solid(4, 4))
        svc = self.make(read_clipboard=lambda: png)
        r = svc.send_last_clipboard(question="read this")
        self.assertTrue(r["ok"])
        self.assertEqual(self.sent[-1], (png, "read this"))
        r = svc.send_last_clipboard()  # opens the question box (fake)
        self.assertTrue(r["ok"])
        self.assertEqual(self.sent[-1], (png, "what is this?"))

    def test_last_clipboard_empty_is_a_plain_answer(self):
        def none():
            raise clipboard.ClipboardError("There is no picture on the clipboard. Take a clip first.")
        r = self.make(read_clipboard=none).send_last_clipboard()
        self.assertFalse(r["ok"])
        self.assertIn("no picture", r["message"])
        self.assertEqual(self.sent, [])


class OffWindowsTests(unittest.TestCase):
    def test_unavailable_with_a_plain_reason_and_nothing_started(self):
        with tempfile.TemporaryDirectory() as d, mock.patch("sys.platform", "linux"):
            ok, why = availability()
            self.assertFalse(ok)
            self.assertIn("Windows", why)
            made = []
            hooks = ClipHooks(deliver=lambda p, q: None, home=Path(d), key_factory=lambda cb: made.append(cb))
            svc = ClipService(hooks)
            config.save(Path(d), config.ClipConfig(True, "Win+Alt+S"))
            st = svc.start()
            self.assertFalse(st["available"])
            self.assertFalse(st["enabled"])
            self.assertFalse(st["registered"])
            self.assertEqual(made, [])
            self.assertFalse(svc.send_last_clipboard()["ok"])
            svc.capture_flow()  # no crash
            from trigami.clip.hotkeys import ClipKey
            self.assertFalse(ClipKey(lambda: None).start("Win+Alt+S")[0])
            self.assertFalse(clipboard_ok())


def clipboard_ok():
    try:
        clipboard.read_image()
        return True
    except clipboard.ClipboardError:
        return False


class CodeShapeTests(unittest.TestCase):
    def test_package_sends_no_input_and_imports_tk_lazily(self):
        root = Path(__file__).resolve().parent.parent / "trigami" / "clip"
        bad = re.compile(r"SendInput|mouse_event|keybd_event|SetCursorPos|PostMessage|SendMessage|"
                         r"SetWindowsHook|keyboard\b|pyautogui|pynput|SendKeys", re.I)
        files = list(root.glob("*.py"))
        self.assertGreaterEqual(len(files), 7)
        for f in files:
            text = f.read_text(encoding="utf-8")
            self.assertIsNone(bad.search(text), f.name)
            for line in text.splitlines():
                if re.match(r"(import tkinter|from tkinter)", line):
                    self.fail(f"{f.name}: tkinter imported at the top level")


if __name__ == "__main__":
    unittest.main()
