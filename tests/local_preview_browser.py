"""Exercise the local previews with the real GUI and an isolated loopback model."""
import os
import unittest

from .ui_harness import GuiCase
from .stub_server import OPENAI_PATH, oa_stream_text


class PreviewBrowser(GuiCase):
    @unittest.skipUnless(os.environ.get("TRIGAMI_BROWSER"), "set TRIGAMI_BROWSER")
    def test_shared_setting_and_back_button(self):
        from playwright.sync_api import sync_playwright, expect

        self.c.put("/api/ui", {"tour_done": True, "advanced": True})
        with sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=os.environ["TRIGAMI_BROWSER"], headless=True)
            desktop = browser.new_page(viewport={"width": 1490, "height": 700})
            phone = browser.new_page(viewport={"width": 390, "height": 844})
            for page in (desktop, phone):
                page.set_default_timeout(6500)
                page.add_init_script("localStorage.setItem('trigami.localPreviews','on')")
                page.goto(self.inst.url)
                page.locator('#nav [data-screen="chat"]').first.evaluate("e=>e.click()")
                page.keyboard.press("Control+k")
                page.fill("#top-search", "Local answer previews")
                page.keyboard.press("Enter")
                back = page.locator(".qs-back button")
                back.scroll_into_view_if_needed()
                # The opaque sticky shadow must not paint over the button or its focus ring.
                assert page.evaluate("""() => {
                    const tabs = document.querySelector(".settings-tabs");
                    const btn = document.querySelector(".qs-back button").getBoundingClientRect();
                    const shadow = getComputedStyle(tabs).boxShadow.match(/-?[0-9.]+px/g);
                    const offset = shadow ? parseFloat(shadow[1]) : 0;
                    return !tabs.offsetHeight || tabs.getBoundingClientRect().top + offset >= btn.bottom + 2;
                }""")
                back.click()
                expect(page.locator(".qs-head")).to_be_visible()
                page.locator(".qs-fold summary").filter(has_text="General").first.click()
                page.get_by_role("button", name="Appearance and startup", exact=True).click()
                expect(page.locator('[data-setting="general.previews"] input')).not_to_be_checked()
                page.keyboard.press("F1")
                page.locator('#help-topics-select option[value="settings"]').wait_for(state="attached")
                if page.locator("#help-topics-select").is_visible():
                    page.select_option("#help-topics-select", "settings")
                else:
                    page.locator('.help-nav button[data-slug="settings"]').click()
                expect(page.locator(".help-main")).to_contain_text("Local answer previews")
                page.keyboard.press("Escape")
            phone.locator('#nav [data-screen="chat"]').first.evaluate("e=>e.click()")
            phone.fill("#task-input", "2+2")
            result = phone.locator("#local-result")
            expect(result).to_be_hidden()
            desktop.keyboard.press("Control+k")
            desktop.fill("#top-search", "Local answer previews")
            desktop.keyboard.press("Enter")
            toggle = desktop.locator('[data-setting="general.previews"] input')
            expect(toggle).not_to_be_checked()
            toggle.evaluate("e=>e.click()")
            expect(result).to_have_text("Local calculator = 4")
            phone.evaluate("localStorage.clear()")
            phone.reload()
            phone.locator('#nav [data-screen="chat"]').first.evaluate("e=>e.click()")
            phone.fill("#task-input", "2+2")
            expect(result).to_be_visible()
            self.c.put("/api/ui", {"local_previews": False})
            expect(result).to_be_hidden()
            expect(toggle).not_to_be_checked()
            desktop.route("**/api/ui", lambda route: route.fulfill(status=503, json={"error": "test failure"}))
            toggle.evaluate("e=>e.click()")
            expect(toggle).to_be_enabled()
            expect(toggle).not_to_be_checked()
            assert self.c.get("/api/ui")[2]["local_previews"] is False
            browser.close()

    @unittest.skipUnless(os.environ.get("TRIGAMI_BROWSER"), "set TRIGAMI_BROWSER")
    def test_preview_and_send(self):
        from playwright.sync_api import sync_playwright, expect

        with sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=os.environ["TRIGAMI_BROWSER"], headless=True)
            for width in (1280, 390):
                self.c.put("/api/ui", {"local_previews": False})
                pg = browser.new_page(viewport={"width": width, "height": 844})
                pg.set_default_timeout(5000)
                errors, runs = [], []
                pg.on("pageerror", lambda e: errors.append(str(e)))
                pg.on("request", lambda r: runs.append(r.post_data_json) if r.url.endswith("/api/run") else None)
                pg.add_init_script("""Object.defineProperty(navigator, 'clipboard', {
                  value:{writeText: async text => { window.copied = text; }}
                })""")
                warm = []
                pg.on("request", lambda r: warm.append(r.url) if r.url.endswith(("/api/model/wake", "/api/diag/warm")) else None)
                pg.goto(self.inst.url)
                pg.wait_for_selector("#nav", state="attached")
                pg.evaluate("""fetch('/api/ui',{method:'PUT',headers:{'Content-Type':'application/json',
                  'X-Trigami-Token':document.querySelector('meta[name=sh-token]').content},
                  body:JSON.stringify({tour_done:true})})""")
                pg.reload()
                pg.locator('#nav [data-screen="chat"]').first.evaluate('e=>e.click()')
                box, result = pg.locator("#task-input"), pg.locator("#local-result")
                box.fill("what is 0.1 + 0.2?")
                expect(result).to_be_hidden()
                assert warm, "default early wake changed"
                pg.keyboard.press("Control+k")
                pg.fill("#top-search", "1+2")
                expect(pg.locator(".local-value")).to_have_count(0)
                pg.fill("#top-search", "Local answer previews")
                pg.keyboard.press("Enter")
                toggle = pg.locator('[data-setting="general.previews"] input')
                expect(toggle).not_to_be_checked()
                toggle.evaluate("e=>e.click()")
                expect(toggle).to_be_checked()
                expect(toggle).to_be_enabled()
                warm.clear()
                pg.reload()
                pg.locator('#nav [data-screen="chat"]').first.evaluate('e=>e.click()')
                box.press_sequentially("what is 0.1 + 0.2?")
                expect(result).to_have_text("Local calculator = 0.3")
                expect(result).to_be_visible()
                box.fill("what is 0.1 + 0.2? in binary")
                expect(result).to_be_hidden()
                box.fill("Which model is selected?")
                expect(result).to_have_text("Local registry (selected model) = stub")
                pg.locator("#model-select").select_option("other", force=True)
                expect(result).to_have_text("Local registry (selected model) = other")
                box.fill("convert 1 ft to mm")
                expect(result).to_have_text("Local calculator = 304.8 mm")
                assert not warm, warm
                pg.click("#local-copy")
                pg.wait_for_function("window.copied === '304.8 mm'")
                pg.route("**/api/attachments", lambda route: route.fulfill(json={"path": "fixture.gif"}))
                pg.set_input_files("#pic-file", {"name": "fixture.gif", "mimeType": "image/gif", "buffer": b"GIF89a"})
                pg.locator("#pic-tray [data-state=ok]").wait_for()
                expect(result).to_be_hidden()
                pg.locator("#pic-tray .pic-x").click()
                expect(result).to_be_visible()
                pg.keyboard.press("Control+k")
                pg.fill("#top-search", "calculate 1 / 8")
                expect(pg.locator(".local-value")).to_have_text("0.125")
                pg.keyboard.press("Enter")
                pg.wait_for_function("window.copied === '0.125'")
                expect(box).to_have_value("convert 1 ft to mm")
                assert not warm, warm
                with pg.expect_request("**/api/model/wake"):
                    box.fill("Write a test for this function")
                expect(result).to_be_hidden()
                box.fill("convert 1 ft to mm")
                assert not errors and not runs, (errors, runs)
                assert pg.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
                pg.route("**/api/run", lambda route: route.fulfill(status=409, json={"error": "test stop"}))
                with pg.expect_request("**/api/run"):
                    pg.click("#btn-send")
                assert len(runs) == 1 and runs[0]["task"] == "convert 1 ft to mm" and runs[0]["model"] == "other"
                assert not errors, errors
                pg.close()
            browser.close()

    @unittest.skipUnless(os.environ.get("TRIGAMI_BROWSER"), "set TRIGAMI_BROWSER")
    def test_streaming_follow_up_keeps_context(self):
        from playwright.sync_api import sync_playwright, expect

        self.c.put("/api/ui", {"tour_done": True})
        self.stub.queue(OPENAI_PATH, oa_stream_text("Stored reference ", "ALPHA47."),
                        oa_stream_text("ALPHA47", " equals four."))
        with sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=os.environ["TRIGAMI_BROWSER"], headless=True)
            pg = browser.new_page()
            self.c.put("/api/ui", {"local_previews": True})
            pg.goto(self.inst.url)
            pg.locator('#nav [data-screen="chat"]').first.evaluate('e=>e.click()')
            pg.locator("#model-select").select_option("other", force=True)
            box, result = pg.locator("#task-input"), pg.locator("#local-result")
            box.fill("Please use label ALPHA47 for this chat. " + "Reference material. " * 180)
            expect(result).to_be_hidden()
            pg.click("#btn-send")
            expect(pg.locator("#chat-log")).to_contain_text("Stored reference ALPHA47.", timeout=15000)
            self.finish_run()
            expect(pg.locator("#btn-send")).to_have_text("Send")
            box.fill("2+2")
            expect(result).to_be_hidden()
            pg.click("#btn-send")
            expect(pg.locator("#chat-log")).to_contain_text("ALPHA47 equals four.", timeout=15000)
            self.finish_run()
            calls = [r["body"] for r in self.stub.requests if r["path"] == OPENAI_PATH]
            assert len(calls) == 2
            assert all(r["stream"] and r["model"] == "other-model" for r in calls)
            assert "ALPHA47" in str(calls[-1]["messages"]) and "2+2" in str(calls[-1]["messages"])
            assert len(self.c.get("/api/chats")[2]["chats"]) == 1
            browser.close()

@unittest.skipUnless(os.environ.get("TRIGAMI_BROWSER"), "set TRIGAMI_BROWSER")
class RegistryPreviewBrowser(GuiCase):
    """Exercise real dashboard delivery using three distinct local model IDs and no GPU."""
    selections = ("nano-heretic", "basalt", "glimmer-heretic")

    def start(self, **kw):
        self.models.write_text("".join(
            f'[models.{name}]\nbase_url = "{self.stub.url}/v1"\ntool_mode = "native"\n'
            f'model = "fixture-{name}"\nvision = true\n' for name in self.selections), encoding="utf-8")
        return super().start(model=self.selections[0])

    def test_previews_default_off(self):
        from playwright.sync_api import sync_playwright, expect
        self.c.put("/api/ui", {"tour_done": True})
        with sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=os.environ["TRIGAMI_BROWSER"], headless=True)
            # A clean profile has no browser preference. Check all three on the same page.
            pg = browser.new_page()
            pg.goto(self.inst.url)
            pg.locator('#nav [data-screen="chat"]').first.evaluate('e=>e.click()')
            for model in self.selections:
                pg.locator("#model-select").select_option(model, force=True)
                for draft in ("2+2", "Convert 1 ft to mm", "Which model is selected?"):
                    pg.fill("#task-input", draft)
                    expect(pg.locator("#local-preview")).to_be_hidden()
            # Default startup may warm the main model. A warm-up is not a submitted draft.
            assert all(r["body"].get("max_tokens") == 1 and
                       r["body"]["messages"] == [{"role": "user", "content": "Hi"}]
                       for r in self.chat_requests())
            browser.close()

    def test_all_selections(self):
        from unittest.mock import patch
        from playwright.sync_api import sync_playwright, expect
        from trigami import pdfpages
        from trigami.ui.runner import Runner
        image = pdfpages.png_from_rgb(2, 2, [b"\xff\x00\x00" * 2, b"\x00\xff\x00" * 2])
        self.c.put("/api/ui", {"tour_done": True})
        self.c.put("/api/ui", {"local_previews": True})
        with sync_playwright() as pw, patch.object(Runner, "_warm_engine") as warm_engine:
            browser = pw.chromium.launch(executable_path=os.environ["TRIGAMI_BROWSER"], headless=True)
            for model in self.selections:
                cases = [("What is 0.1 + 0.2?", "0.3"), ("Convert 1 ft to mm", "304.8 mm"),
                         ("Which model is selected?", model), ("2+2", None)]
                for text, expected in cases:
                    with self.subTest(model=model, prompt=text):
                        self.assertEqual(self.c.post("/api/chats/new", {})[0], 200)
                        pg = browser.new_page()
                        pg.set_default_timeout(7000)
                        pg.add_init_script("""Object.defineProperty(navigator, 'clipboard', {
                              value: {writeText: async text => { window.copied = text; }}
                            });""")
                        starts, wakes, errors = [], [], []
                        pg.on("pageerror", lambda error: errors.append(str(error)))
                        pg.on("request", lambda r: starts.append(r.post_data_json) if r.url.endswith("/api/run") else None)
                        pg.on("request", lambda r: wakes.append(r.url) if r.url.endswith(("/api/model/wake", "/api/diag/warm")) else None)
                        warm_engine.reset_mock()
                        before = len(self.chat_requests())
                        pg.goto(self.inst.url)
                        pg.locator('#nav [data-screen="chat"]').first.evaluate('e=>e.click()')
                        picker = pg.locator("#model-select")
                        picker.select_option(model, force=True)
                        box = pg.locator("#task-input")
                        result = pg.locator("#local-result")
                        if expected is None:
                            for task in ("Use read_file on a.txt", "Edit the project to compute 2+2", "Approve 2+2"):
                                box.fill(task)
                                expect(result).to_be_hidden()
                            pg.set_input_files("#pic-file", {"name": "sample.png", "mimeType": "image/png", "buffer": image})
                            pg.locator("#pic-tray [data-state=ok]").wait_for()
                            box.fill(text)
                            expect(result).to_be_hidden()
                        else:
                            box.press_sequentially(text)
                            source = "Local registry (selected model)" if expected == model else "Local calculator"
                            expect(result).to_have_text(source + " = " + expected)
                            pg.click("#local-copy")
                            pg.wait_for_function("value => window.copied === value", arg=expected)
                            expect(box).to_have_value(text)
                            expect(picker).to_have_value(model)
                            assert not wakes, wakes
                        assert not starts and len(self.chat_requests()) == before
                        warm_engine.assert_not_called()
                        self.stub.queue(OPENAI_PATH, oa_stream_text("Fixture response ", "received."))
                        pg.click("#btn-send")
                        expect(pg.locator("#chat-log")).to_contain_text("Fixture response received.", timeout=15000)
                        self.finish_run()
                        expect(pg.locator("#btn-send")).to_have_text("Send")
                        calls = self.chat_requests()[before:]
                        assert len(starts) == len(calls) == 1
                        warm_engine.assert_called_once()
                        assert starts[0]["task"] == text and starts[0]["model"] == model
                        body = calls[0]["body"]
                        assert body["model"] == "fixture-" + model and body["stream"]
                        assert text in str(body["messages"]) and body["tools"]
                        assert any(m["role"] == "system" for m in body["messages"])
                        if expected is None:
                            assert len(starts[0]["attachments"]) == 1
                            assert "data:image/png;base64," in str(body["messages"])
                        box.fill("2+2")
                        expect(result).to_be_hidden()
                        assert not errors, errors
                        pg.close()
            browser.close()
