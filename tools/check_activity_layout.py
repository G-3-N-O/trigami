"""Isolated local UI check. Intercept all requests, never open an app session."""
from pathlib import Path
from playwright.sync_api import sync_playwright

root = Path(__file__).resolve().parents[1] / "trigami" / "ui" / "static"
app = (root / "app.js").read_text(encoding="utf-8")
fragment = app[app.index("  function fmtWhen(ts)"):app.index("  /* ---- models ---- */")]
start = app.index("  function h(tag, props)")
dom = app[start:app.index("\n  }",app.index("  function add(parent, kid)",start))+4]
data = """
const $ = x => document.querySelector(x);
const clear = el => { el.replaceChildren(); return el; };
const S = {running:true, runState:"running", confirms:[], st:{model:"Example model"}};
const LIVE = {model:"Example model",thinkChars:0}, LF = {since: Date.now()-76000};
const PROG = {step: 4,limit: 30}, METER = {gauge:{view:()=>({live:true,rate:82.34,exact:false})},ctx:{pct:43,window:8000}};
let dropped = false;
const CONN = {isLost:()=>dropped};
const moreFold = title => h("details",{},h("summary",{text:title}));
const isAdvanced = () => false;
const summarizeCall = (t,a) => a.summary || "A file inside this project";
const loadFail = host => err => { throw err; };
const showScreen = id => window.navigated = id;
const api = async () => ({entries: [
 {tool:"read_file",args:{},verdict:"allow"},
 {tool:"shell",args:{},verdict:"deny"},
 {tool:"write_file",args:{},confirmed:true,verdict:"confirm"},
 {tool:"gate",args:{},verdict:"end_tests_failed"}
]});
"""
with sync_playwright() as pw:
    browser=pw.chromium.launch(channel="chrome",headless=True,args=["--disable-gpu","--disable-background-networking","--disable-sync","--no-first-run"])
    try:
        for width,height in [(360,800),(412,915),(1440,900)]:
            page=browser.new_page(viewport=dict(width=width,height=height),service_workers="block")
            errors=[]
            page.on("pageerror",lambda e: errors.append(str(e)))
            page.route("**/*",lambda route:route.abort())
            page.set_content('<html><body data-screen="activity" data-layout="clean"><div class="app"><div class="main"><div class="screens"><section id="screen-activity" class="screen screen-page"></section></div></div></div></body></html>')
            page.add_style_tag(path=root/"app.css")
            for filename in ("activity.js","meters.js"):
                page.add_script_tag(path=root/filename)
            page.add_script_tag(content=dom+data+fragment)
            page.evaluate("renderActivity()")
            assert page.locator(".hist-row:visible").count()==4
            page.locator("[data-group=attention]").click(timeout=4000)
            assert page.locator(".hist-row:visible").count()==2
            page.locator("[data-group=approved]").click(timeout=4000)
            assert page.locator(".hist-row:visible").count()==1
            assert "82.3 tok/s" in page.locator("#run-overview").inner_text()
            page.evaluate('S.runState="waiting"; LIVE.model="A".repeat(90); paintRunOverview()')
            page.get_by_text("Review in chat").click(timeout=4000)
            assert page.evaluate("window.navigated")=="chat"
            for theme in ("dark","light"):
                page.evaluate("x=>document.documentElement.dataset.theme=x",theme)
                for selector in ("#screen-activity",".run-overview",".audit-filters",".run-metrics"):
                    assert page.locator(selector).evaluate("x=>x.scrollWidth<=x.clientWidth+1"),(selector,width)
            page.evaluate("dropped=true; paintRunOverview()")
            assert "Disconnected" in page.locator("#run-overview").inner_text()
            assert "82.3" not in page.locator("#run-overview").inner_text()
            assert not errors, errors
            print(width, "passed",flush=True)
            page.close()
    finally:
        browser.close()
