"use strict";
/* The tool-server screen (Settings > Connections): the five ways to add a server, the review form, the log box and
   the runner install. The block between the MCP-UI markers in app.js is cut out and run against a fake DOM.
   Run with: node --test tests/js/mcp_ui.test.js */

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { fakeDoc, walk } = require("./fake_dom.js");

const SRC = fs.readFileSync(path.join(__dirname, "..", "..", "trigami", "ui", "static", "app.js"), "utf8");
const BLOCK = SRC.slice(SRC.indexOf("/* MCP-UI-BEGIN"), SRC.indexOf("/* MCP-UI-END */"));
const HELPERS = SRC.slice(SRC.indexOf("  function h(tag, props)"), SRC.indexOf("  function pick(o, keys)"));
assert.ok(BLOCK.length > 1000 && HELPERS.length > 200, "markers found");

/* A fake backend: routes["METHOD /path"] is a value or a function(body). Every call is recorded. */
function load(routes) {
  const calls = [], timers = [], toasts = [];
  const api = (method, p, body) => {
    calls.push({ method, path: p, body });
    const r = routes[method + " " + p];
    if (r === undefined) return Promise.reject(new Error("no route " + method + " " + p));
    try { const v = typeof r === "function" ? r(body) : r; return v instanceof Error ? Promise.reject(v) : Promise.resolve(v); } catch (e) { return Promise.reject(e); }
  };
  const field = (label, control) => { const d = fakeDoc.createElement("div"); const l = fakeDoc.createElement("label"); l.textContent = label; d.appendChild(l); d.appendChild(control); return d; };
  const env = { confirmAnswer: true, folder: "C:\\Work\\docs" };
  /* the real DOM gives form fields a value of "" and a readable type; the fake does not */
  const doc = { createTextNode: fakeDoc.createTextNode, createDocumentFragment: fakeDoc.createDocumentFragment, createElement: (t) => {
    const n = fakeDoc.createElement(t);
    if (n.tagName === "input" || n.tagName === "textarea") {
      n.value = "";
      Object.defineProperty(n, "type", { get() { return n.attrs.type || "text"; }, set(v) { n.attrs.type = String(v); } });
    }
    return n;
  } };
  const factory = new Function("document", "api", "toast", "askConfirm", "chooseFolder", "field", "setTimeout",
    HELPERS + BLOCK + "; return { h, clear, mcpTabs, mcpPane, mcpStatusInfo, mcpMatches, mcpReviewForm, mcpPopularPane, mcpCatalogCard, mcpPastePane, mcpDesktopPane, mcpRemotePane, mcpManualPane, mcpFixBox, mcpLogBox, mcpPollInstall, mcpShowResults, mcpToolPicker, mcpBudgetBox, MCP_TABS, MCP_TEST_LABEL };");
  const m = factory(doc, api, (t, bad) => toasts.push([t, !!bad]), () => Promise.resolve(env.confirmAnswer), () => Promise.resolve(env.folder), field,
    (fn, ms) => { timers.push({ fn, ms }); return timers.length; });
  return Object.assign(m, { calls, timers, toasts, env });
}
const flush = async () => { for (let i = 0; i < 8; i++) await new Promise((r) => setImmediate(r)); };
function all(node, pred) { const out = []; walk(node, (n) => { if (!n.isText && pred(n)) out.push(n); }); return out; }
const byTag = (root, tag) => all(root, (n) => n.tagName === tag);
const button = (root, text) => all(root, (n) => n.tagName === "button" && n.textContent === text)[0];
const attr = (root, k, v) => all(root, (n) => n.attrs && n.attrs[k] === v)[0];
const input = (root, id) => all(root, (n) => n.id === id)[0];

const ENTRY_FS = { id: "filesystem", title: "Files and folders", description: "Lets the AI read and change files in one folder.", category: "Files", transport: "stdio",
  needs: ["node"], safety: "It can change any file inside the folder you pick.", keywords: ["documents", "directory"],
  inputs: [{ key: "folder", kind: "folder", label: "Folder to share", hint: "Pick one folder.", name: "", prefix: "", required: true }] };
const ENTRY_GH = { id: "github", title: "GitHub", description: "Work with repositories and issues.", category: "Code", transport: "stdio",
  needs: ["node"], safety: "It acts with your token's permissions.", keywords: ["git", "issues"],
  inputs: [{ key: "token", kind: "secret-env", label: "Personal access token", hint: "Create one on GitHub.", name: "GITHUB_PERSONAL_ACCESS_TOKEN", prefix: "", required: true }] };
const ENTRY_FETCH = { id: "fetch", title: "Web page fetcher", description: "Download a page as text.", category: "Web", transport: "stdio", needs: ["uv"], safety: "It fetches any address.", keywords: ["web"], inputs: [] };
const CATALOG = { servers: [ENTRY_FS, ENTRY_GH, ENTRY_FETCH], runners: { node: true, uv: false }, can_install: { node: true, uv: true } };

test("status text is words, with a class: Running, Stopped, Off, Failed with the reason", () => {
  const m = load({});
  assert.deepEqual(m.mcpStatusInfo({ state: "running" }), { cls: "ok", text: "Running" });
  assert.deepEqual(m.mcpStatusInfo({ state: "stopped" }), { cls: "muted", text: "Stopped" });
  assert.deepEqual(m.mcpStatusInfo({ state: "off" }), { cls: "muted", text: "Off" });
  assert.deepEqual(m.mcpStatusInfo({ state: "failed", reason: "could not start" }), { cls: "bad", text: "Failed: could not start" });
  assert.equal(m.mcpStatusInfo(null).text, "Stopped");
});

test("tabs: five buttons, Popular first, one pane visible, arrow keys and Home/End move the choice", () => {
  const m = load({});
  const panes = {}; m.MCP_TABS.forEach((t) => { panes[t[0]] = m.mcpPane(t[0], t[1]); });
  const picked = [];
  const tabs = m.mcpTabs(panes, "popular", (k) => picked.push(k));
  const btns = byTag(tabs.node, "button");
  assert.deepEqual(btns.map((b) => b.textContent), ["Popular servers", "Paste from a readme", "From Claude Desktop", "Remote server", "Other program"]);
  assert.deepEqual(btns.map((b) => b.attrs["data-mcp-tab"]), ["popular", "paste", "desktop", "remote", "manual"]);
  assert.equal(tabs.node.attrs.role, "tablist");
  assert.deepEqual(btns.map((b) => b.attrs["aria-selected"]), ["true", "false", "false", "false", "false"]);
  assert.deepEqual(btns.map((b) => b.attrs.tabindex), ["0", "-1", "-1", "-1", "-1"]);
  assert.deepEqual(Object.keys(panes).filter((k) => !panes[k].hidden), ["popular"]);
  btns[0].fire("keydown", { key: "ArrowRight" });
  assert.equal(btns[1].attrs["aria-selected"], "true");
  assert.equal(btns[1].focused, true);
  assert.deepEqual(Object.keys(panes).filter((k) => !panes[k].hidden), ["paste"]);
  btns[1].fire("keydown", { key: "End" });
  assert.equal(btns[4].attrs["aria-selected"], "true");
  btns[4].fire("keydown", { key: "ArrowRight" });
  assert.equal(btns[0].attrs["aria-selected"], "true");
  btns[0].fire("keydown", { key: "ArrowLeft" });
  assert.equal(btns[4].attrs["aria-selected"], "true");
  btns[2].fire("click");
  assert.deepEqual(Object.keys(panes).filter((k) => !panes[k].hidden), ["desktop"]);
  assert.equal(picked[picked.length - 1], "desktop");
  const o = btns[2].fire("keydown", { key: "a" });
  assert.equal(o.prevented, undefined);
});

test("catalog search filters by title, description, keyword and category, client side", async () => {
  const m = load({ "GET /api/mcp/catalog": CATALOG });
  assert.equal(m.mcpMatches(ENTRY_GH, "issues"), true);
  assert.equal(m.mcpMatches(ENTRY_GH, "GITHUB repos"), true);
  assert.equal(m.mcpMatches(ENTRY_GH, "files"), false);
  const pane = m.mcpPane("popular", "x");
  const p = m.mcpPopularPane(pane, { added() {}, show() {} });
  await p.load(); await flush();
  const visible = () => all(pane, (n) => n.attrs && n.attrs["data-mcp-catalog"] && !n.hidden).map((n) => n.attrs["data-mcp-catalog"]);
  assert.deepEqual(visible(), ["filesystem", "github", "fetch"]);
  const search = input(pane, "mcp-catalog-search");
  search.value = "directory"; search.fire("input");
  assert.deepEqual(visible(), ["filesystem"]);
  search.value = "web"; search.fire("input");
  assert.deepEqual(visible(), ["fetch"]);
  search.value = "code"; search.fire("input");
  assert.deepEqual(visible(), ["github"]);
  search.value = "zzz"; search.fire("input");
  assert.deepEqual(visible(), []);
  assert.ok(all(pane, (n) => n.textContent === "Nothing matches that search." && n.hidden === false).length === 1);
  search.value = ""; search.fire("input");
  assert.equal(visible().length, 3);
});

test("catalog cards show the Needs line from the runners, and the safety note without opening anything", async () => {
  const m = load({ "GET /api/mcp/catalog": CATALOG });
  const pane = m.mcpPane("popular", "x");
  const p = m.mcpPopularPane(pane, { added() {}, show() {} });
  await p.load();
  const text = pane.textContent;
  assert.match(text, /Needs: Node\.js \(installed\)/);
  assert.match(text, /Needs: uv \(not installed\)/);
  const remote = m.mcpCatalogCard({ id: "gh-remote", title: "GitHub", description: "d", category: "Code", needs: ["none"], safety: "s", inputs: [] }, {}, {});
  assert.match(remote.textContent, /Needs: nothing to install/);
  assert.match(text, /Safety: It can change any file inside the folder you pick\./);
});

test("adding from the catalog: the form opens, a missing folder is refused before any request, answers are posted, and the card scrolls", async () => {
  const added = [];
  const m = load({ "POST /api/mcp/catalog/add": (b) => ({ server: { name: "filesystem" }, missing_secrets: [] }) });
  const card = m.mcpCatalogCard(ENTRY_FS, { node: true }, { added: (n, more) => added.push([n, more]) });
  const form = all(card, (n) => n.className === "mcp-addform")[0];
  assert.equal(form.hidden, true);
  button(card, "Add").fire("click");
  assert.equal(form.hidden, false);
  assert.equal(button(card, "Add").attrs["aria-expanded"], "true");
  assert.match(card.textContent, /Folder to share \(required\)/);
  button(card, "Add (stays off until you approve it)").fire("click");
  assert.match(all(card, (n) => n.attrs && n.attrs.role === "alert")[0].textContent, /Fill in: Folder to share/);
  assert.equal(m.calls.length, 0);
  button(card, "Choose folder").fire("click"); await flush();
  assert.equal(input(card, "mcp-cat-filesystem-folder").value, "C:\\Work\\docs");
  button(card, "Add (stays off until you approve it)").fire("click"); await flush();
  assert.deepEqual(m.calls[0], { method: "POST", path: "/api/mcp/catalog/add", body: { id: "filesystem", answers: { folder: "C:\\Work\\docs" } } });
  assert.deepEqual(added, [["filesystem", ""]]);
  assert.equal(form.hidden, true);
});

test("adding from the catalog: an API error shows inline; a missing secret is named plainly; the typed token is cleared", async () => {
  let fail = true;
  const added = [];
  const m = load({ "POST /api/mcp/catalog/add": () => (fail ? new Error("choose a specific folder, never a whole drive") : { server: { name: "github" }, missing_secrets: ["GITHUB_PERSONAL_ACCESS_TOKEN"] }) });
  const card = m.mcpCatalogCard(ENTRY_FS, { node: true }, { added() {} });
  button(card, "Add").fire("click");
  input(card, "mcp-cat-filesystem-folder").value = "C:\\";
  button(card, "Add (stays off until you approve it)").fire("click"); await flush();
  const alert = all(card, (n) => n.attrs && n.attrs.role === "alert")[0];
  assert.equal(alert.hidden, false);
  assert.match(alert.textContent, /never a whole drive/);
  const gh = m.mcpCatalogCard(ENTRY_GH, { node: true }, { added: (n, more) => added.push([n, more]) });
  button(gh, "Add").fire("click");
  const tok = input(gh, "mcp-cat-github-token");
  assert.equal(tok.type, "password");
  fail = false; tok.value = "ghp_FAKE_TOKEN_FOR_TESTS";
  button(gh, "Add (stays off until you approve it)").fire("click"); await flush();
  assert.equal(tok.value, "");
  assert.match(added[0][1], /Still needed: Personal access token\. Enter it on the server's card, then approve and test\./);
});

function cand(o) {
  return Object.assign({ key: "k1", name: "notes", transport: "stdio", command: "npx", args: ["-y", "pkg"], cwd: "", url: "", header_names: [], env: {}, headers: {}, warnings: [], problems: [] }, o || {});
}

test("the review form: names and flags only, never a value; no innerHTML; warnings and problems are visible", () => {
  const m = load({});
  const rf = m.mcpReviewForm([
    cand({ env: { TOKEN: { has_value: true, value: "SECRET123" }, OTHER: { has_value: false } }, warnings: ["Runs a program from the internet."], env_values: { TOKEN: "SECRET123" } }),
    cand({ key: "k2", name: "remote", transport: "http", command: "", args: [], url: "https://example.com/mcp", header_names: ["Authorization"], headers: { Authorization: { has_value: true, value: "Bearer SECRET123" } } }),
    cand({ key: "k3", name: "bad", problems: ["The program is not allowed."] }),
  ]);
  const seen = [];
  walk(rf.node, (n) => { seen.push(n.textContent || "", n.value || "", JSON.stringify(n.attrs || {}), n.placeholder || ""); });
  assert.ok(!seen.join("\n").includes("SECRET123"));
  const t = rf.node.textContent;
  assert.match(t, /Environment variable TOKEN: value found: it will be saved in the system secret store and not shown again/);
  assert.match(t, /Environment variable OTHER: no value yet: you enter it after adding/);
  assert.match(t, /Header Authorization: value found/);
  assert.match(t, /Runs a program from the internet\./);
  assert.match(t, /The program is not allowed\./);
  assert.ok(all(rf.node, (n) => n.className === "warnbox mcp-warn").length === 1);
  assert.ok(all(rf.node, (n) => n.className === "status-bad mcp-problem").length === 1);
  const boxes = all(rf.node, (n) => n.tagName === "input" && n.type === "checkbox");
  assert.deepEqual(boxes.map((b) => [!!b.checked, !!b.disabled]), [[true, false], [true, false], [false, true]]);
  assert.ok(!/innerHTML|insertAdjacentHTML|outerHTML|document\.write/.test(BLOCK.replace(/\/\*[\s\S]*?\*\//g, "")), "no markup injection in the block");
});

test("picks: only ticked, enabled servers; edits to name, arguments (one per line), folder and address are sent", () => {
  const m = load({});
  const rf = m.mcpReviewForm([cand(), cand({ key: "k2", name: "remote", transport: "http", url: "https://example.com/mcp" }), cand({ key: "k3", name: "bad", problems: ["no"] })]);
  const names = all(rf.node, (n) => n.tagName === "input" && n.id.startsWith("mcp-rname-"));
  names[0].value = " renamed ";
  const args = all(rf.node, (n) => n.tagName === "textarea")[0];
  assert.equal(args.value, "-y\npkg");
  args.value = "-y\r\nother-pkg\n\n";
  const urls = all(rf.node, (n) => n.id && n.id.startsWith("mcp-rurl-"));
  urls[0].value = "https://example.org/mcp";
  assert.deepEqual(rf.picks(), [{ key: "k1", name: "renamed", args: ["-y", "other-pkg"], cwd: "" }, { key: "k2", name: "remote", url: "https://example.org/mcp" }]);
  all(rf.node, (n) => n.tagName === "input" && n.type === "checkbox")[1].checked = false;
  assert.deepEqual(rf.picks().map((p) => p.key), ["k1"]);
});

test("paste: Read it calls parse, the import posts the SAME text with the picks, and the textarea is cleared after a success only", async () => {
  let okResult = false;
  const added = [];
  const m = load({
    "POST /api/mcp/parse": (b) => ({ candidates: [cand({ env: { TOKEN: { has_value: true } } })], errors: [] }),
    "POST /api/mcp/import": () => ({ results: [okResult ? { key: "k1", name: "notes", ok: true, warnings: [], missing_secrets: [] } : { key: "k1", name: "notes", ok: false, error: "A tool server named 'notes' already exists." }] }),
  });
  const pane = m.mcpPane("paste", "x");
  m.mcpPastePane(pane, { added: (n) => added.push(n), show() {} });
  const ta = input(pane, "mcp-paste-text");
  button(pane, "Read it").fire("click"); await flush();
  assert.match(all(pane, (n) => n.attrs && n.attrs.role === "alert")[0].textContent, /Paste the settings first/);
  ta.value = '{"mcpServers":{"notes":{"command":"npx","env":{"TOKEN":"FAKE"}}}}';
  const text = ta.value;
  button(pane, "Read it").fire("click"); await flush();
  assert.deepEqual(m.calls[0], { method: "POST", path: "/api/mcp/parse", body: { text } });
  assert.ok(!pane.textContent.includes("FAKE"));
  const add = button(pane, "Add selected (they stay off until you approve)");
  assert.equal(add.hidden, false);
  add.fire("click"); await flush();
  assert.equal(ta.value, text, "kept after a failure");
  assert.match(pane.textContent, /notes: A tool server named 'notes' already exists\./);
  okResult = true;
  add.fire("click"); await flush();
  const imp = m.calls[m.calls.length - 1];
  assert.equal(imp.path, "/api/mcp/import");
  assert.deepEqual(imp.body, { source: "paste", text, picks: [{ key: "k1", name: "notes", args: ["-y", "pkg"], cwd: "" }] });
  assert.equal(ta.value, "");
  assert.deepEqual(added, ["notes"]);
  assert.match(pane.textContent, /Added notes\. It is off until you approve it\./);
});

test("paste: parse errors show their message and offer nothing to add", async () => {
  const m = load({ "POST /api/mcp/parse": { candidates: [], errors: ["That is not valid JSON."] } });
  const pane = m.mcpPane("paste", "x");
  m.mcpPastePane(pane, { added() {}, show() {} });
  input(pane, "mcp-paste-text").value = "oops";
  button(pane, "Read it").fire("click"); await flush();
  assert.match(pane.textContent, /That is not valid JSON\./);
  assert.equal(button(pane, "Add selected (they stay off until you approve)").hidden, true);
});

test("Claude Desktop: Found shows the path and a review; Not found says so; import uses source claude-desktop", async () => {
  let found = true;
  const m = load({
    "GET /api/mcp/claude-desktop": () => (found ? { found: true, path: "C:\\Users\\me\\AppData\\Roaming\\Claude\\claude_desktop_config.json", candidates: [cand()], errors: [] } : { found: false, path: "", candidates: [], errors: [] }),
    "POST /api/mcp/import": { results: [{ key: "k1", name: "notes", ok: true, warnings: [], missing_secrets: [] }] },
  });
  const pane = m.mcpPane("desktop", "x");
  m.mcpDesktopPane(pane, { added() {}, show() {} });
  button(pane, "Look for Claude Desktop's settings on this PC").fire("click"); await flush();
  assert.match(pane.textContent, /Found: C:\\Users\\me\\AppData\\Roaming\\Claude\\claude_desktop_config\.json/);
  button(pane, "Add selected (they stay off until you approve)").fire("click"); await flush();
  assert.deepEqual(m.calls[m.calls.length - 1].body, { source: "claude-desktop", picks: [{ key: "k1", name: "notes", args: ["-y", "pkg"], cwd: "" }] });
  found = false;
  button(pane, "Look for Claude Desktop's settings on this PC").fire("click"); await flush();
  assert.match(pane.textContent, /Not found/);
  assert.equal(all(pane, (n) => n.attrs && n.attrs["data-mcp-pick"]).length, 0);
});

test("remote server: creates through PUT with the address and header names, and says browser sign-in is not supported", async () => {
  const added = [];
  const m = load({ "PUT /api/mcp/servers/notes": { name: "notes", header_names: ["Authorization"] } });
  const pane = m.mcpPane("remote", "x");
  m.mcpRemotePane(pane, { added: (n, more) => added.push([n, more]), show() {} });
  assert.match(pane.textContent, /browser sign-in are not supported yet/);
  assert.match(pane.textContent, /Bearer <your token>/);
  input(pane, "mcp-rname").value = "notes";
  input(pane, "mcp-rurl").value = " https://example.com/mcp ";
  input(pane, "mcp-rheaders").value = "Authorization, X-Team ,";
  button(pane, "Add (stays off)").fire("click"); await flush();
  assert.deepEqual(m.calls[0], { method: "PUT", path: "/api/mcp/servers/notes", body: { create: true, url: "https://example.com/mcp", header_names: ["Authorization", "X-Team"] } });
  assert.equal(added[0][0], "notes");
  assert.match(added[0][1], /header value/);
});

test("other program: the original form still sends command, args, cwd and env names", async () => {
  const m = load({ "PUT /api/mcp/servers/files": { name: "files" } });
  const pane = m.mcpPane("manual", "x");
  m.mcpManualPane(pane, { added() {}, show() {} });
  input(pane, "mcp-name").value = "files"; input(pane, "mcp-cmd").value = "npx"; input(pane, "mcp-args").value = "-y\r\npkg\n"; input(pane, "mcp-envs").value = "A, B";
  button(pane, "Add (stays off)").fire("click"); await flush();
  assert.deepEqual(m.calls[0].body, { create: true, command: "npx", args: ["-y", "pkg"], cwd: "", env_names: ["A", "B"] });
});

test("the log box toggles, fetches the redacted tail, and refreshes", async () => {
  let n = 0;
  const m = load({ "GET /api/mcp/servers/notes/log": () => ({ log: "line " + (++n), status: { state: "running" } }) });
  const box = m.mcpLogBox({ name: "notes" }, { show() {} });
  const pre = byTag(box, "pre")[0];
  assert.equal(pre.hidden, true);
  button(box, "Show log").fire("click"); await flush();
  assert.equal(pre.hidden, false);
  assert.equal(pre.textContent, "line 1");
  assert.equal(button(box, "Hide log").attrs["aria-expanded"], "true");
  button(box, "Refresh").fire("click"); await flush();
  assert.equal(pre.textContent, "line 2");
  button(box, "Hide log").fire("click");
  assert.equal(pre.hidden, true);
});

test("install polling: asks first, polls every 2 seconds while running, stops on done, then refreshes", async () => {
  let polls = 0;
  const refreshed = [];
  const m = load({
    "POST /api/mcp/install-runner": { state: "running", lines: [], message: "" },
    "GET /api/mcp/install-runner": () => (++polls < 3 ? { state: "running", lines: ["Downloading " + polls], message: "" } : { state: "done", lines: ["Downloading", "Checked"], message: "Installed. You can add the server again." }),
  });
  const s = { name: "files", fix: { tool: "node", label: "Node.js", url: "https://nodejs.org", can_install: true, text: "This server needs Node.js, which is not installed on this PC." } };
  const box = m.mcpFixBox(s, { show() {}, refresh: () => { refreshed.push(1); return Promise.resolve(); } });
  assert.match(box.textContent, /This server needs Node\.js/);
  const go = button(box, "Install Node.js for me (this PC user only, no administrator prompt)");
  m.env.confirmAnswer = false;
  go.fire("click"); await flush();
  assert.equal(m.calls.length, 0, "declined: nothing sent");
  m.env.confirmAnswer = true;
  go.fire("click"); await flush();
  assert.deepEqual(m.calls[0], { method: "POST", path: "/api/mcp/install-runner", body: { tool: "node", confirmed: true } });
  assert.equal(polls, 1);
  assert.equal(m.timers.length, 1);
  assert.equal(m.timers[0].ms, 2000);
  m.timers.shift().fn(); await flush();
  assert.equal(polls, 2);
  m.timers.shift().fn(); await flush();
  assert.equal(polls, 3);
  assert.equal(m.timers.length, 0, "no more polling after done");
  assert.match(box.textContent, /Installed\. You can add the server again\./);
  assert.match(all(box, (n) => n.className === "code mcp-progress")[0].textContent, /Checked/);
  assert.equal(refreshed.length, 1);
});

test("install fix without can_install shows a link to the vendor page instead", () => {
  const m = load({});
  const box = m.mcpFixBox({ name: "files", fix: { tool: "uv", label: "uv", url: "https://docs.astral.sh/uv/", can_install: false, text: "This server needs uv." } }, { show() {}, refresh() {} });
  assert.equal(all(box, (n) => n.tagName === "button").length, 0);
  assert.equal(all(box, (n) => n.tagName === "a")[0].href, "https://docs.astral.sh/uv/");
  assert.equal(m.mcpFixBox({ name: "x", fix: null }, {}), null);
});

test("the Test button says the first run can take a minute", () => {
  const m = load({});
  assert.equal(m.MCP_TEST_LABEL, "Test (the first time can take a minute)");
  assert.match(SRC, /"Testing\.\.\."/);
});

/* ---- big servers and small models: the budget notice and "Only these tools" ---- */
const rowsOf = (n, off) => Array.from({ length: n }, (_, i) => ({ name: "gw__t" + i, tool: "t" + i, def_hash: "h" + i, description: i === 3 ? "reads weather" : "does thing " + i, always_allow: false, properties: [], enabled: !(off || []).includes("t" + i) }));
const boxes = (root) => all(root, (n) => n.tagName === "input" && n.attrs.type === "checkbox");

test("budget notice: hidden until warn, then shows the text", () => {
  const m = load({});
  const b = m.mcpBudgetBox();
  assert.equal(b.node.hidden, true);
  b.set({ warn: false, text: "" });
  assert.equal(b.node.hidden, true);
  b.set({ warn: true, text: "Your tool servers add about 3,000 tokens per message (37% of this model's memory); turn off tools you don't need." });
  assert.equal(b.node.hidden, false);
  assert.match(b.node.textContent, /turn off tools you don't need/);
  assert.equal(b.node.attrs.role, "status");
  b.set({ warn: false });
  assert.equal(b.node.hidden, true);
  assert.equal(b.node.textContent, "");
  b.set(null);
  assert.equal(b.node.hidden, true);
});

test("tool picker: all ticked by default, off tools unticked, no search box for a small server", () => {
  const m = load({});
  const node = m.mcpToolPicker({ name: "gw" }, rowsOf(4, ["t1"]), { show() {} });
  assert.deepEqual(boxes(node).map((c) => !!c.checked), [true, false, true, true]);
  assert.equal(all(node, (n) => n.tagName === "input" && n.attrs.type === "search").length, 0);
  assert.ok(button(node, "Select all") && button(node, "Select none"));
  assert.match(node.textContent, /3 of 4 tools on/);
});

test("tool picker: unticking a tool sends the full list of tools that are off, then reports the new budget", async () => {
  const picked = [];
  const m = load({ "PUT /api/mcp/servers/gw/tools": () => ({ budget: { warn: false } }) });
  const node = m.mcpToolPicker({ name: "gw" }, rowsOf(3), { show() {}, picked: (r) => picked.push(r) });
  const cbs = boxes(node);
  cbs[0].checked = false; cbs[0].fire("change"); await flush();
  cbs[2].checked = false; cbs[2].fire("change"); await flush();
  assert.deepEqual(m.calls.map((c) => c.body), [{ disabled: ["t0"] }, { disabled: ["t0", "t2"] }]);
  assert.equal(m.calls[0].path, "/api/mcp/servers/gw/tools");
  assert.equal(picked.length, 2);
  assert.match(node.textContent, /1 of 3 tools on/);
  assert.ok(cbs.every((c) => !c.disabled));
});

test("tool picker: a refused change puts the box back and shows the error", async () => {
  const shown = [];
  const m = load({ "PUT /api/mcp/servers/gw/tools": new Error("Test the server first") });
  const node = m.mcpToolPicker({ name: "gw" }, rowsOf(2), { show: (e) => shown.push(e.message), picked() { assert.fail("not on error"); } });
  const cb = boxes(node)[1];
  cb.checked = false; cb.fire("change"); await flush();
  assert.equal(cb.checked, true);
  assert.deepEqual(shown, ["Test the server first"]);
  assert.match(node.textContent, /2 of 2 tools on/);
});

test("tool picker: over 20 tools there is a search box; Select none and Select all act on the rows the search shows", async () => {
  const m = load({ "PUT /api/mcp/servers/gw/tools": () => ({ budget: { warn: false } }) });
  const node = m.mcpToolPicker({ name: "gw" }, rowsOf(25), { show() {}, picked() {} });
  const search = all(node, (n) => n.tagName === "input" && n.attrs.type === "search")[0];
  assert.ok(search, "search box for 25 tools");
  assert.equal(search.attrs["aria-label"], "Search the tools of gw");
  search.value = "weather"; search.fire("input");
  const rows = all(node, (n) => n.tagName === "label" && /mcp-picker-row/.test(n.className));
  assert.deepEqual(rows.filter((r) => !r.hidden).map((r) => r.textContent), ["t3"]);
  button(node, "Select none").fire("click"); await flush();
  assert.deepEqual(m.calls.at(-1).body.disabled, ["t3"]);  // only the visible row was turned off
  search.value = ""; search.fire("input");
  assert.equal(rows.filter((r) => r.hidden).length, 0);
  button(node, "Select none").fire("click"); await flush();
  assert.equal(m.calls.at(-1).body.disabled.length, 25);
  assert.match(node.textContent, /0 of 25 tools on/);
  button(node, "Select all").fire("click"); await flush();
  assert.deepEqual(m.calls.at(-1).body.disabled, []);
  const before = m.calls.length;
  button(node, "Select all").fire("click"); await flush();
  assert.equal(m.calls.length, before, "nothing changed, nothing sent");
});

test("tool picker: exactly 20 tools has no search box", () => {
  const m = load({});
  const node = m.mcpToolPicker({ name: "gw" }, rowsOf(20), { show() {} });
  assert.equal(all(node, (n) => n.tagName === "input" && n.attrs.type === "search").length, 0);
});
