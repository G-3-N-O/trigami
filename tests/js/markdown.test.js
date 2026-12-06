"use strict";
/* Tests for trigami/ui/static/markdown.js (run by tests/test_markdown_js.py, or: node --test tests/js).
   The renderer is fed hostile text and the resulting tree is checked: only known elements and
   attributes, only http and https links, nothing that could be markup. Timing checks compare a
   small and a 4x larger input, so a quadratic step shows up as a ratio near 16. */

const test = require("node:test");
const assert = require("node:assert/strict");
const path = require("node:path");
const md = require(path.join(__dirname, "..", "..", "trigami", "ui", "static", "markdown.js"));
const { fakeDoc, walk } = require("./fake_dom.js");

const OPTS = { document: fakeDoc, window: null };
const TAGS = new Set(["p", "h3", "h4", "h5", "h6", "ul", "ol", "li", "blockquote", "pre", "code", "span", "div", "a", "em", "strong", "del", "br", "hr",
  "table", "thead", "tbody", "tr", "th", "td", "button"]);
const ATTRS = new Set(["href", "target", "rel", "title", "type", "start", "tabindex", "aria-label"]);

function renderTree(src, extra) {
  return md.render(src, Object.assign({}, OPTS, extra || {}));
}
function check(frag, label) {
  const hrefs = [];
  frag.children.forEach((c) => walk(c, (node) => {
    if (node.isText) return;
    assert.ok(TAGS.has(node.tagName), `${label}: unexpected element <${node.tagName}>`);
    for (const k of Object.keys(node.attrs)) {
      assert.ok(ATTRS.has(k), `${label}: unexpected attribute ${k}`);
      assert.ok(!/^on/i.test(k), `${label}: event handler attribute ${k}`);
    }
    if (node.attrs.href !== undefined) {
      hrefs.push(node.attrs.href);
      assert.match(node.attrs.href, /^https?:\/\//i, `${label}: href ${node.attrs.href}`);
      assert.equal(node.attrs.target, "_blank");
      assert.equal(node.attrs.rel, "noopener noreferrer");
    }
    assert.ok(!/\bon\w+/i.test(node.className), `${label}: class ${node.className}`);
  }));
  return hrefs;
}
function find(frag, pred) { const out = []; frag.children.forEach((c) => walk(c, (n) => { if (!n.isText && pred(n)) out.push(n); })); return out; }
function ms(fn) { const t = process.hrtime.bigint(); fn(); return Number(process.hrtime.bigint() - t) / 1e6; }

/* ---------------- structure ---------------- */
test("headings, paragraphs, emphasis, inline code", () => {
  const f = renderTree("# One\n\n## Two\n\nSome **bold**, *italic*, ***both***, ~~gone~~ and `code`.\nSecond line.");
  check(f, "basic");
  assert.deepEqual(f.children.map((n) => n.tagName), ["h3", "h4", "p"]);
  assert.equal(find(f, (n) => n.tagName === "strong").length, 2);
  assert.equal(find(f, (n) => n.tagName === "em").length, 2);
  assert.equal(find(f, (n) => n.tagName === "del").length, 1);
  assert.equal(find(f, (n) => n.tagName === "code")[0].textContent, "code");
  assert.match(f.children[2].textContent, /Second line\./);
});

test("nested lists and ordered start numbers", () => {
  const f = renderTree("1. first\n2. second\n   - inner a\n   - inner b\n     1. deep\n3. third");
  check(f, "lists");
  assert.equal(find(f, (n) => n.tagName === "ol").length, 2);
  assert.equal(find(f, (n) => n.tagName === "ul").length, 1);
  assert.equal(find(f, (n) => n.tagName === "li").length, 6);
  const f2 = renderTree("- a\n    - b\n        - c\n- d");
  assert.equal(find(f2, (n) => n.tagName === "ul").length, 3);
  assert.equal(renderTree("7. seven\n8. eight").children[0].attrs.start, "7");
  const f3 = renderTree("Intro:\n- one\n- two");
  assert.deepEqual(f3.children.map((n) => n.tagName), ["p", "ul"]);
});

test("a fenced block inside a list item stays in the item", () => {
  const f = renderTree("1. Install:\n\n   ```bash\n   pip install x\n\n   pip install y\n   ```\n\n2. Run it");
  check(f, "fence in list");
  assert.equal(find(f, (n) => n.tagName === "li").length, 2);
  assert.equal(find(f, (n) => n.tagName === "pre")[0].textContent, "pip install x\n\npip install y");
});

test("fenced code keeps its text and shows a language label", () => {
  const f = renderTree("Before\n\n```python\ndef f(x):\n    return x  # <b>not bold</b>\n```\n\nAfter");
  check(f, "fence");
  assert.ok(find(f, (n) => n.className.startsWith("md-code"))[0]);
  assert.equal(find(f, (n) => n.className === "md-lang")[0].textContent, "python");
  assert.equal(find(f, (n) => n.tagName === "pre")[0].textContent, "def f(x):\n    return x  # <b>not bold</b>");
  assert.equal(find(f, (n) => n.tagName === "b").length, 0);
});

test("tilde fences, longer closers, no language, junk after the fence", () => {
  const f = renderTree("~~~js\nlet a = 1;\n~~~\n\n````\n```\ninside\n```\n````\n\n```<script>alert(1)</script>\nx\n```");
  check(f, "fences");
  assert.deepEqual(find(f, (n) => n.className === "md-lang").map((n) => n.textContent), ["js", "code", "code"]);
  assert.equal(find(f, (n) => n.tagName === "pre")[1].textContent, "```\ninside\n```");
});

test("blockquote, rule, table with alignment and an escaped pipe", () => {
  const f = renderTree("> quoted *text*\n> more\n\n---\n\n| Name | Count | Note |\n|:-----|------:|:----:|\n| a | 1 | x \\| y |\n| b | 2 |\n");
  check(f, "blocks");
  assert.equal(f.children[0].tagName, "blockquote");
  assert.equal(f.children[1].tagName, "hr");
  assert.deepEqual(find(f, (n) => n.tagName === "th").map((n) => n.className), ["md-al-left", "md-al-right", "md-al-center"]);
  const rows = find(f, (n) => n.tagName === "tr");
  assert.equal(rows.length, 3);
  assert.equal(rows[1].children[2].textContent, "x | y");
  assert.equal(rows[2].children.length, 3);
});

test("a pipe line without a delimiter row stays a paragraph", () => {
  assert.equal(renderTree("| a | b |\n| c | d |").children[0].tagName, "p");
});

test("soft line breaks are kept, hard breaks become br", () => {
  const f = renderTree("one\ntwo  \nthree\\\nfour");
  assert.equal(find(f, (n) => n.tagName === "br").length, 2);
  assert.match(f.children[0].textContent, /^one\ntwo/);
});

/* ---------------- security ---------------- */
const HOSTILE = [
  "<script>alert(1)</script>",
  "<img src=x onerror=alert(1)>",
  "<a href=\"javascript:alert(1)\" onclick=\"x()\">hi</a>",
  "<iframe srcdoc=\"<script>1</script>\"></iframe>",
  "<svg onload=alert(1)>",
  "<style>body{display:none}</style>",
  "[x](javascript:alert(1))", "[x](JaVaScRiPt:alert(1))", "[x](java\tscript:alert(1))", "[x]( javascript:alert(1) )",
  "[x](data:text/html;base64,PHNjcmlwdD4=)", "[x](file:///C:/Windows/win.ini)", "[x](vbscript:msgbox(1))", "[x](//evil.example/x)",
  "[x](/relative/path)", "[x](https://user:pw@evil.example/)", "[x](http://)", "[x](<javascript:alert(1)>)",
  "![x](javascript:alert(1))", "![x](data:image/png;base64,AAAA)", "![](https://example.com/a.png)",
  "<javascript:alert(1)>", "<http://example.com/a>", "<https://a.b/c d>",
  "[a](https://a.b/\" onmouseover=\"alert(1))", "[a](https://a.b/\u0000x)",
  "```\n<script>alert(1)</script>\n```", "```html\n<img src=x onerror=1>\n```",
  "`<script>`", "``` `` ` ```", "````\n```\n````", "```\nunclosed <b>",
  "`a\n\n`b", "***", "*** __ ~~ ~~~", "[[[[[[]]]]]](((((", "![![![](x)](y)](z)",
  "# <script>\n## [x](javascript:1)", "> <b>x</b>\n> > <i>y</i>", "- <b>x</b>\n  - [y](javascript:1)",
  "| <b> | b |\n|---|---|\n| [x](javascript:1) | <script> |",
  "&lt;script&gt;alert(1)&lt;/script&gt; &#x3C;script&#x3E;", "\\<script\\>", "javascript:alert(1)", "http://", "https://", "https://a",
  "[x]: javascript:alert(1)\n\n[x]", "<!-- comment --> <![CDATA[ x ]]> <?php echo 1 ?>",
  "data:text/html,<script>alert(1)</script>", "[link](https://example.com/a b)",
];

test("hostile inputs never produce markup, event handlers or non-http links", () => {
  HOSTILE.forEach((src, i) => check(renderTree(src), `hostile #${i} ${JSON.stringify(src).slice(0, 50)}`));
});

test("raw HTML is shown as text", () => {
  const f = renderTree("Hello <script>alert(1)</script> world <b>x</b>");
  check(f, "html");
  assert.equal(f.children[0].textContent, "Hello <script>alert(1)</script> world <b>x</b>");
  assert.equal(find(f, (n) => n.tagName === "script" || n.tagName === "b").length, 0);
});

test("link rules: http and https only, URL on hover, images become links", () => {
  assert.equal(md.allowedUrl("https://example.com/a?b=1#c"), "https://example.com/a?b=1#c");
  assert.equal(md.allowedUrl("http://example.com"), "http://example.com/");
  for (const bad of ["javascript:alert(1)", "JAVASCRIPT:alert(1)", "data:text/html,x", "file:///etc/passwd", "ftp://x.y/z", "//x.y", "/x", "x.y",
    "https://u:p@x.y/", "https://x.y/a b", "https://x.y/\u0001", "https:///x", "http:", "mailto:a@b.c", "blob:https://x.y/z"]) {
    assert.equal(md.allowedUrl(bad), null, bad);
  }
  const f = renderTree("[site](https://example.com/page) and ![logo](https://example.com/l.png) and [bad](javascript:alert(1)) and https://example.org/x.");
  const hrefs = check(f, "links");
  assert.deepEqual(hrefs, ["https://example.com/page", "https://example.com/l.png", "https://example.org/x"]);
  const a = find(f, (n) => n.tagName === "a");
  assert.equal(a[0].attrs.title, "https://example.com/page");
  assert.equal(a[1].textContent, "Image: logo");
  assert.equal(find(f, (n) => n.tagName === "img").length, 0);
  assert.match(f.children[0].textContent, /bad \(javascript:alert\(1\)\)/);
  assert.equal(a[2].textContent, "https://example.org/x");
});

function lcg(seed) { let s = seed; return () => { s = (s * 1103515245 + 12345) & 0x7fffffff; return s / 0x7fffffff; }; }

test("random strings from a hostile alphabet never break the rules", () => {
  const rnd = lcg(12345);
  const pieces = ["<", ">", "script", "img", "onerror=", "`", "``", "```", "~~~", "\n", "\n\n", "  ", "\t", "*", "**", "_", "__", "~~", "[", "]", "(", ")", "![", "](",
    "javascript:", "http://", "https://a.b/c", "data:", "#", "##", "- ", "1. ", "> ", "|", "|---|", "\\", "&lt;", "\"", "'", "x", "alert(1)", " ", "---", "***", "\u0000", "\u202e", "\u00e9", "\ud83d\udca5"];
  for (let i = 0; i < 3000; i++) {
    let s = "";
    const len = 1 + Math.floor(rnd() * 40);
    for (let k = 0; k < len; k++) s += pieces[Math.floor(rnd() * pieces.length)];
    check(renderTree(s), `fuzz #${i} ${JSON.stringify(s)}`);
  }
});

test("highlighting never changes the text and only uses known classes", () => {
  const code = "def f(x):\n    # note <b>\n    s = 'a\\'b' + \"c\"\n    return 0x1F + 3.5e2 if x else None\n";
  for (const lang of ["python", "js", "ts", "json", "bash", "powershell", "html", "css", "unknown", ""]) {
    const segs = md.highlight(code, lang);
    assert.equal(segs.map((s) => s.v).join(""), code, lang);
    segs.forEach((s) => assert.ok(["", "k", "s", "c", "n", "v"].includes(s.c), lang + s.c));
  }
  const py = md.highlight("import os  # hi\nx = \"s\" + 1", "python");
  assert.deepEqual(py.filter((s) => s.c).map((s) => s.c + ":" + s.v), ["k:import", "c:# hi", "s:\"s\"", "n:1"]);
  assert.deepEqual(md.highlight("echo $HOME # c", "bash").filter((s) => s.c).map((s) => s.c), ["k", "v", "c"]);
});

test("highlight survives random code in every language", () => {
  const rnd = lcg(99);
  const pieces = ["'", "\"", "`", "\"\"\"", "/*", "*/", "//", "#", "<!--", "-->", "<#", "#>", "$", "${", "{", "}", "\\", "\n", " ", "a", "1", "if", "def", "<", ">", "@", ":"];
  for (let i = 0; i < 1500; i++) {
    let s = ""; const len = 1 + Math.floor(rnd() * 40);
    for (let k = 0; k < len; k++) s += pieces[Math.floor(rnd() * pieces.length)];
    for (const lang of ["python", "js", "json", "bash", "powershell", "html", "css"]) {
      assert.equal(md.highlight(s, lang).map((x) => x.v).join(""), s, `${lang} ${JSON.stringify(s)}`);
    }
  }
});

/* ---------------- streaming ---------------- */
test("an unclosed fence renders as an open code block, at every prefix", () => {
  const doc = "Intro text\n\n```python\nprint('hi')\nfor i in range(3):\n    print(i)\n```\n\n- a\n- b\n\n| x | y |\n|---|---|\n| 1 | 2 |\n\nDone **now**.";
  for (let n = 0; n <= doc.length; n++) check(renderTree(doc.slice(0, n)), `prefix ${n}`);
  const mid = renderTree(doc.slice(0, doc.indexOf("for i")));
  const box = find(mid, (x) => x.className.startsWith("md-code"))[0];
  assert.ok(box, "code block present while the fence is open");
  assert.match(box.className, /md-code-open/);
  assert.doesNotMatch(find(renderTree(doc), (x) => x.className.startsWith("md-code"))[0].className, /md-code-open/);
});

/* ---------------- limits and timing ---------------- */
test("nesting bombs and huge inputs finish and stay safe", () => {
  check(renderTree("> ".repeat(20000) + "x"), "quote bomb");
  check(renderTree("- ".repeat(20000) + "x"), "list bomb");
  check(renderTree(Array.from({ length: 3000 }, (_, i) => " ".repeat(i % 40) + "- item").join("\n")), "indent ladder");
  check(renderTree("**".repeat(50000) + "x" + "__".repeat(50000)), "emphasis bomb");
  check(renderTree("[".repeat(100000) + "](" + "(".repeat(100000)), "bracket bomb");
  check(renderTree("```\n" + "x".repeat(300000)), "huge fence");
  const big = renderTree("word ".repeat(120000));
  assert.equal(find(big, (n) => n.className === "md-plain").length, 1, "text past the cap is shown as plain text");
  check(big, "huge paragraph");
});

function scaling(name, make, baseN) {
  test(`linear time: ${name}`, () => {
    const small = make(baseN), large = make(baseN * 4);
    const opts = { maxChars: 10 * 1000 * 1000 };
    renderTree(small, opts); /* warm up */
    let a = Infinity, b = Infinity;
    for (let r = 0; r < 3; r++) { a = Math.min(a, ms(() => renderTree(small, opts))); b = Math.min(b, ms(() => renderTree(large, opts))); }
    const ratio = b / Math.max(a, 2);
    assert.ok(b < 4000, `${name}: ${b.toFixed(0)} ms for ${large.length} chars`);
    assert.ok(ratio < 9, `${name}: 4x input took ${ratio.toFixed(1)}x (${a.toFixed(1)} ms -> ${b.toFixed(1)} ms)`);
  });
}
scaling("unmatched backticks of growing length", (n) => { let s = ""; for (let i = 1; s.length < n; i = (i % 30) + 1) s += "`".repeat(i) + "a "; return s; }, 20000);
scaling("unmatched open brackets", (n) => "[a".repeat(n / 2), 20000);
scaling("link openers without a close", (n) => "[a](".repeat(n / 4), 20000);
scaling("autolink openers", (n) => "<http://x ".repeat(n / 10), 20000);
scaling("emphasis openers of mixed kinds", (n) => "*a _b ~~c ".repeat(n / 10) + "_ * ~~", 20000);
scaling("many closers with no opener", (n) => "a* ".repeat(n / 3) + "_ ".repeat(100), 20000);
scaling("long space runs", (n) => "a" + " ".repeat(n) + "b\n# h" + " ".repeat(n) + "#\n- x" + " ".repeat(n) + "\n", 20000);
scaling("many short paragraphs", (n) => "para text here\n\n".repeat(n / 16), 20000);
scaling("long list", (n) => "- item *x*\n".repeat(n / 11), 20000);
scaling("nested list ladder", (n) => Array.from({ length: n / 12 }, (_, i) => "  ".repeat(i % 4) + "- item").join("\n"), 20000);
scaling("table with many rows", (n) => "| a | b |\n|---|---|\n" + "| x | `y` |\n".repeat(n / 12), 20000);
scaling("fence-like lines", (n) => "```a```\n~~~\n".repeat(n / 12), 20000);
scaling("highlighted code", (n) => "```js\n" + "const a = 'x' + `y`; // c\nlet b = /* k */ 0x1f; \"s\\\"t\"\n".repeat(n / 50) + "/* open", 6000);

/* ---------------- copy button ---------------- */
test("the Copy button copies the exact code and flips to Copied", async () => {
  const written = [], timers = [];
  const win = { navigator: { clipboard: { writeText: (t) => { written.push(t); return Promise.resolve(); } } }, setTimeout: (fn, wait) => { timers.push([fn, wait]); return timers.length; }, clearTimeout() {} };
  const f = md.render("```bash\necho 'a'\nls -l\n```", { document: fakeDoc, window: win });
  const btn = find(f, (n) => n.tagName === "button")[0];
  assert.equal(btn.textContent, "Copy");
  await btn.listeners.click[0]();
  await Promise.resolve();
  assert.deepEqual(written, ["echo 'a'\nls -l"]);
  assert.equal(btn.textContent, "Copied");
  timers[0][0]();
  assert.equal(btn.textContent, "Copy");
});

test("names that exist on every object are not languages or keywords", () => {
  for (const lang of ["constructor", "__proto__", "toString", "hasOwnProperty"]) {
    assert.deepEqual(md.highlight("x = 1", lang), [{ c: "", v: "x = 1" }]);
    check(renderTree("```" + lang + "\nx\n```"), lang);
  }
  assert.deepEqual(md.highlight("constructor __proto__ toString", "js").filter((s) => s.c), []);
});
