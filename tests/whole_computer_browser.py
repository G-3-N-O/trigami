"""Run explicitly with pytest and TRIGAMI_BROWSER pointing to Chromium. No real connections."""
import os
import unittest
from unittest.mock import patch
from trigami.remote.store import Pin
from trigami.remote.ssh import SshError

from .test_remote_ui import RemoteGuiCase


class MachineForms(RemoteGuiCase):
    @unittest.skipUnless(os.environ.get("TRIGAMI_BROWSER"), "set TRIGAMI_BROWSER")
    def test_edit_and_easy_setup(self):
        from playwright.sync_api import sync_playwright
        hosts = self.inst.app._remote.store
        with sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=os.environ["TRIGAMI_BROWSER"], headless=True)
            for width in [1280, 390]:
                name = "office" + str(width)
                self.put(name, os="windows", roots=["C:/Documents"])
                pg = browser.new_page(viewport={"width": width, "height": 844})
                pg.set_default_timeout(6000)
                errors = []
                pg.on("pageerror", lambda e: errors.append(str(e)))
                pg.goto(self.inst.url)
                pg.wait_for_selector("#nav", state="attached")
                pg.evaluate("""fetch('/api/ui',{method:'PUT',headers:{'Content-Type':'application/json',
                  'X-Trigami-Token':document.querySelector('meta[name=sh-token]').content},
                  body:JSON.stringify({tour_done:true})})""")
                pg.reload()
                pg.locator('#nav [data-screen="machines"]').first.evaluate('e=>e.click()')
                card = pg.locator('[data-machine="' + name + '"]')
                card.get_by_text("Edit", exact=True).click()
                pg.select_option("#nm-access", "admin")
                pg.select_option("#nm-scope", "whole")
                assert not pg.locator("#nm-roots").is_visible()
                assert pg.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
                pg.click("#nm-save")
                card.get_by_text("Whole computer", exact=True).wait_for()
                assert hosts.get(name).require_admin and hosts.get(name).whole_machine
                checked = hosts.set_pin(name, Pin("ssh-ed25519", "AAAA", "SHA256:" + "x" * 43))
                hosts.set_enabled(name, True, checked=checked)
                pg.reload()
                pg.locator('#nav [data-screen="machines"]').first.evaluate('e=>e.click()')
                card.locator("input:checked").wait_for(state="attached")
                transport = self.inst.app._remote.transport
                with patch.object(transport, "probe", return_value=("windows", "C:/Users/test")), \
                        patch.object(transport, "check_admin", side_effect=SshError("no admin")):
                    card.get_by_text("Test", exact=True).click()
                    card.get_by_text("Off", exact=True).wait_for()
                    pg.get_by_text("no admin Trigami switched off", exact=False).first.wait_for()
                    assert not hosts.get(name).enabled
                card.get_by_text("Edit", exact=True).click()
                pg.select_option("#nm-scope", "folders")
                assert pg.input_value("#nm-roots") == "C:/Documents"
                pg.select_option("#nm-access", "ro")
                pg.click("#nm-save")
                card.get_by_text("C:/Documents", exact=True).wait_for()
                assert not hosts.get(name).whole_machine and not hosts.get(name).require_admin
                pg.click("#nm-add")
                pg.click("#nm-easy")
                assert pg.input_value("#ms-scope") == "folders" and pg.input_value("#ms-preset") == "look"
                assert pg.locator("#ms-roots").is_visible()
                pg.select_option("#ms-scope", "whole")
                for choice in ("look", "folders", "admin"):
                    pg.select_option("#ms-preset", choice)
                    assert not pg.locator("#ms-roots").is_visible()
                assert pg.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
                assert not errors, errors
                pg.close()
            browser.close()
