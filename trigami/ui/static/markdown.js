/* Trigami Markdown renderer for assistant replies.

   Model text is untrusted. This file turns it into DOM nodes with createElement and textContent only:
   there is no HTML parsing anywhere, raw HTML in the text is shown as plain text, links are limited to
   http and https, and images are never loaded (they become links). It is a subset of CommonMark plus
   GFM tables and strikethrough, written so that every step is linear in the size of the input:
   fixed caps on nesting, URL length and input size, and a work budget that switches the inline
   features off instead of letting a hostile string cost more than a few passes.

   The parser (parse) is pure and returns plain objects; render builds nodes through a document
   object that is passed in, so the same code runs in the page and in the node tests under tests/js. */
(function (root, factory) {
  var api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.TrigamiMarkdown = api;
})(typeof self !== "undefined" ? self : this, function () {
  "use strict";

  var MAX_CHARS = 200000;      /* more than this is shown as plain text after the rendered part */
  var MAX_DEPTH = 6;           /* nested lists and quotes */
  var MAX_URL = 2048;
  var MAX_TABLE_COLS = 40;
  var MAX_HIGHLIGHT = 30000;   /* longer code blocks are not colored */

  /* ================= small character helpers ================= */
  function isWs(c) { return c === " " || c === "\t" || c === "\n" || c === "\r" || c === "\f" || c === "\v" || c === "\u00a0" || c === "\u3000"; }
  var PUNCT = /[!-\/:-@\[-`{-~\u00a1-\u00bf\u2010-\u2027\u2030-\u205e\u3000-\u303f]/;
  function isPunct(c) { return c !== "" && PUNCT.test(c); }
  function isBlank(line) {
    for (var i = 0; i < line.length; i++) { var c = line.charCodeAt(i); if (c !== 32 && c !== 9 && c !== 13) return false; }
    return true;
  }
  function indentOf(line) {
    var col = 0;
    for (var i = 0; i < line.length; i++) {
      var c = line.charCodeAt(i);
      if (c === 32) col++; else if (c === 9) col += 4 - (col % 4); else break;
    }
    return col;
  }
  /* remove up to n columns of leading white space */
  function stripIndent(line, n) {
    var col = 0, i = 0;
    while (i < line.length && col < n) {
      var c = line.charCodeAt(i);
      if (c === 32) col++; else if (c === 9) { var w = 4 - (col % 4); if (col + w > n) break; col += w; } else break;
      i++;
    }
    return line.slice(i);
  }
  function trimEnd(s) { var e = s.length; while (e > 0 && (s.charCodeAt(e - 1) === 32 || s.charCodeAt(e - 1) === 9 || s.charCodeAt(e - 1) === 13)) e--; return s.slice(0, e); }
  function trimBoth(s) { var b = 0; while (b < s.length && (s.charCodeAt(b) === 32 || s.charCodeAt(b) === 9)) b++; return trimEnd(s.slice(b)); }

  /* ================= block parser ================= */
  function splitLines(s) { return s.split(/\r\n|\r|\n/); }

  function fenceOpen(line) {
    if (indentOf(line) > 3) return null;
    var s = stripIndent(line, 3);
    var ch = s.charAt(0);
    if (ch !== "`" && ch !== "~") return null;
    var n = 0; while (s.charAt(n) === ch) n++;
    if (n < 3) return null;
    var info = s.slice(n);
    if (ch === "`" && info.indexOf("`") >= 0) return null;
    var word = trimBoth(info).split(/[ \t]/, 1)[0] || "";
    var lang = /^[A-Za-z0-9_+#.\-]{1,24}$/.test(word) ? word.toLowerCase() : "";
    return { ch: ch, len: n, indent: Math.min(3, indentOf(line)), lang: lang };
  }
  function fenceClose(line, f) {
    if (indentOf(line) > 3) return false;
    var s = trimEnd(stripIndent(line, 3));
    if (s.length < f.len) return false;
    for (var i = 0; i < s.length; i++) if (s.charAt(i) !== f.ch) return false;
    return true;
  }
  function isHr(line) {
    if (indentOf(line) > 3) return false;
    var ch = "", n = 0;
    for (var i = 0; i < line.length; i++) {
      var c = line.charAt(i);
      if (c === " " || c === "\t" || c === "\r") continue;
      if (c !== "-" && c !== "*" && c !== "_") return false;
      if (ch && c !== ch) return false;
      ch = c; n++;
    }
    return n >= 3;
  }
  function headingOf(line) {
    if (indentOf(line) > 3) return null;
    var s = stripIndent(line, 3), n = 0;
    while (s.charAt(n) === "#") n++;
    if (n < 1 || n > 6) return null;
    var rest = s.slice(n);
    if (rest !== "" && rest.charAt(0) !== " " && rest.charAt(0) !== "\t") return null;
    rest = trimBoth(rest);
    var e = rest.length;
    while (e > 0 && rest.charAt(e - 1) === "#") e--;
    if (e < rest.length && (e === 0 || rest.charAt(e - 1) === " " || rest.charAt(e - 1) === "\t")) rest = trimEnd(rest.slice(0, e));
    return { level: n, text: rest };
  }
  function isQuote(line) { return indentOf(line) <= 3 && stripIndent(line, 3).charAt(0) === ">"; }
  function unquote(line) {
    var s = stripIndent(line, 3).slice(1);
    return s.charAt(0) === " " ? s.slice(1) : s;
  }
  var BULLET = /^( {0,3})([-*+])([ \t]+|$)/;
  var ORDERED = /^( {0,3})(\d{1,9})([.)])([ \t]+|$)/;
  function listMarker(line) {
    var m = BULLET.exec(line), ordered = false, num = 0, markerW = 1, sep;
    if (m) sep = m[3];
    else {
      m = ORDERED.exec(line);
      if (!m) return null;
      ordered = true; num = parseInt(m[2], 10); markerW = m[2].length + 1; sep = m[4];
    }
    if (!ordered && isHr(line)) return null;
    var indent = m[1].length, ci, rest;
    if (sep.length === 0 || sep.length > 4) { ci = indent + markerW + 1; rest = sep.length === 0 ? "" : line.slice(ci); }
    else { ci = indent + markerW + sep.length; rest = line.slice(m[0].length); }
    return { ordered: ordered, num: num, contentIndent: ci, rest: rest };
  }
  function startsBlock(line) {
    if (fenceOpen(line) || headingOf(line) || isHr(line) || isQuote(line)) return true;
    var lm = listMarker(line);
    return !!(lm && (!lm.ordered || lm.num === 1) && lm.rest !== "");
  }

  function splitRow(line) {
    var s = trimBoth(line), cells = [], cur = "";
    if (s.charAt(0) === "|") s = s.slice(1);
    for (var i = 0; i < s.length; i++) {
      var c = s.charAt(i);
      if (c === "\\" && s.charAt(i + 1) === "|") { cur += "|"; i++; }
      else if (c === "|") { cells.push(trimBoth(cur)); cur = ""; }
      else cur += c;
    }
    if (trimBoth(cur) !== "" || (cells.length === 0 && s !== "")) cells.push(trimBoth(cur));
    return cells;
  }
  function delimRow(line) {
    if (line.indexOf("-") < 0) return null;
    var cells = splitRow(line), al = [];
    if (!cells.length || cells.length > MAX_TABLE_COLS) return null;
    for (var i = 0; i < cells.length; i++) {
      var c = cells[i], b = 0, e = c.length;
      if (c.charAt(0) === ":") b = 1;
      if (e > b && c.charAt(e - 1) === ":") e--;
      if (e - b < 1) return null;
      for (var k = b; k < e; k++) if (c.charAt(k) !== "-") return null;
      al.push(c.charAt(0) === ":" ? (c.charAt(c.length - 1) === ":" && c.length > 1 ? "center" : "left") : (c.charAt(c.length - 1) === ":" ? "right" : ""));
    }
    return al;
  }
  function tableAt(lines, i) {
    if (i + 1 >= lines.length || lines[i].indexOf("|") < 0 || indentOf(lines[i]) > 3) return null;
    var al = delimRow(lines[i + 1]);
    if (!al) return null;
    var head = splitRow(lines[i]);
    if (head.length !== al.length) return null;
    return { head: head, align: al };
  }

  function parseBlocks(lines, depth) {
    var out = [], i = 0, n = lines.length;
    while (i < n) {
      var line = lines[i];
      if (isBlank(line)) { i++; continue; }
      if (indentOf(line) >= 4) {
        var code = [];
        while (i < n && (isBlank(lines[i]) || indentOf(lines[i]) >= 4)) { code.push(stripIndent(lines[i], 4)); i++; }
        while (code.length && isBlank(code[code.length - 1])) code.pop();
        out.push({ t: "code", lang: "", text: code.join("\n"), open: false });
        continue;
      }
      var f = fenceOpen(line);
      if (f) {
        i++;
        var body = [], closed = false;
        while (i < n) {
          if (fenceClose(lines[i], f)) { closed = true; i++; break; }
          body.push(stripIndent(lines[i], f.indent)); i++;
        }
        out.push({ t: "code", lang: f.lang, text: body.join("\n"), open: !closed });
        continue;
      }
      var hd = headingOf(line);
      if (hd) { out.push({ t: "h", level: hd.level, text: hd.text }); i++; continue; }
      if (isHr(line)) { out.push({ t: "hr" }); i++; continue; }
      if (isQuote(line)) {
        var inner = [];
        while (i < n && isQuote(lines[i])) { inner.push(unquote(lines[i])); i++; }
        out.push({ t: "quote", c: depth >= MAX_DEPTH ? [{ t: "p", text: inner.join("\n") }] : parseBlocks(inner, depth + 1) });
        continue;
      }
      var lm = listMarker(line);
      if (lm) { var r = parseList(lines, i, depth); out.push(r.block); i = r.next; continue; }
      var tb = tableAt(lines, i);
      if (tb) {
        var rows = [];
        i += 2;
        while (i < n && !isBlank(lines[i]) && !startsBlock(lines[i])) { rows.push(splitRow(lines[i])); i++; }
        out.push({ t: "table", head: tb.head, align: tb.align, rows: rows });
        continue;
      }
      var para = [line];
      i++;
      while (i < n && !isBlank(lines[i]) && !startsBlock(lines[i]) && !tableAt(lines, i)) { para.push(lines[i]); i++; }
      var ptext = para.map(function (l, k) { return k === para.length - 1 ? trimBoth(l) : l.replace(/^[ \t]+/, ""); }).join("\n");
      out.push({ t: "p", text: ptext });
    }
    return out;
  }

  function parseList(lines, i, depth) {
    var n = lines.length, first = listMarker(lines[i]), items = [], loose = false;
    while (i < n) {
      var m = listMarker(lines[i]);
      var need = Math.min(m.contentIndent, 2);
      var content = [m.rest], j = i + 1;
      while (j < n) {
        var l = lines[j];
        if (isBlank(l)) {
          var k = j; while (k < n && isBlank(lines[k])) k++;
          if (k < n && indentOf(lines[k]) >= need) { for (var q = j; q < k; q++) content.push(""); j = k; continue; }
          break;
        }
        if (indentOf(l) >= need) { content.push(stripIndent(l, m.contentIndent)); j++; continue; }
        var prev = content[content.length - 1];
        if (!isBlank(prev) && !startsBlock(l) && !listMarker(l)) { content.push(l); j++; continue; }
        break;
      }
      var blocks = depth >= MAX_DEPTH ? [{ t: "p", text: content.join("\n") }] : parseBlocks(content, depth + 1);
      items.push(blocks);
      i = j;
      var nx = i; while (nx < n && isBlank(lines[nx])) nx++;
      var nm = nx < n ? listMarker(lines[nx]) : null;
      if (nm && nm.ordered === first.ordered && indentOf(lines[nx]) <= 3) {
        if (nx > i) loose = true;
        i = nx;
        continue;
      }
      break;
    }
    return { block: { t: first.ordered ? "ol" : "ul", start: first.ordered ? first.num : 1, loose: loose, items: items }, next: i };
  }

  /* ================= inline parser ================= */
  var SPECIAL = {};
  "\\`*_~[!<h\n".split("").forEach(function (c) { SPECIAL[c] = true; });
  var ESCAPABLE = /[!-\/:-@\[-`{-~]/;

  function allowedUrl(raw) {
    var s = String(raw);
    if (s.length > MAX_URL || /[\s\u0000-\u001f\u007f-\u009f]/.test(s)) return null;
    if (!/^https?:\/\/[^\/?#\\]/i.test(s)) return null;
    var u;
    try { u = new URL(s); } catch (e) { return null; }
    if (u.protocol !== "http:" && u.protocol !== "https:") return null;
    if (u.username || u.password || !u.hostname) return null;
    return u.href;
  }

  function parseInline(s, ctx) {
    ctx = ctx || { budget: 30 * s.length + 2000, noLinks: false };
    var n = s.length, i = 0, tx = "", toks = [], stack = [];

    /* bracket pairs, one pass */
    var close = null;
    if (!ctx.noLinks && s.indexOf("[") >= 0) {
      close = {};
      var bs = [];
      for (var q = 0; q < n; q++) {
        var qc = s.charAt(q);
        if (qc === "\\") q++;
        else if (qc === "[") bs.push(q);
        else if (qc === "]" && bs.length) close[bs.pop()] = q;
      }
    }
    /* backtick runs, one pass */
    var runs = null, cursor = {};
    if (s.indexOf("`") >= 0) {
      runs = {};
      for (var p = 0; p < n; p++) {
        if (s.charAt(p) !== "`") continue;
        var e = p; while (e < n && s.charAt(e) === "`") e++;
        (runs[e - p] = runs[e - p] || []).push(p);
        p = e - 1;
      }
    }
    function flush() { if (tx) { toks.push({ t: "text", v: tx }); tx = ""; } }
    function destination(p) {
      /* p is just after "(" ; returns {url, end} or null. Bounded and charged to the budget. */
      var start = p, c;
      while (p < n && (s.charAt(p) === " " || s.charAt(p) === "\t")) p++;
      var url = "";
      if (s.charAt(p) === "<") {
        var e2 = p + 1;
        while (e2 < n && e2 - p < MAX_URL && s.charAt(e2) !== ">" && s.charAt(e2) !== "\n" && s.charAt(e2) !== "<") e2++;
        if (s.charAt(e2) !== ">") { ctx.budget -= e2 - start; return null; }
        url = s.slice(p + 1, e2); p = e2 + 1;
      } else {
        var depth = 0, b = p;
        while (p < n && p - b < MAX_URL) {
          c = s.charAt(p);
          if (isWs(c) || c.charCodeAt(0) < 32) break;
          if (c === "\\" && ESCAPABLE.test(s.charAt(p + 1))) { p += 2; continue; }
          if (c === "(") depth++;
          else if (c === ")") { if (depth === 0) break; depth--; }
          p++;
        }
        url = s.slice(b, p).replace(/\\([!-\/:-@\[-`{-~])/g, "$1");
      }
      while (p < n && (s.charAt(p) === " " || s.charAt(p) === "\t")) p++;
      c = s.charAt(p);
      if (c === '"' || c === "'" || c === "(") {
        var qc2 = c === "(" ? ")" : c, tp = p + 1;
        while (tp < n && tp - p < 400 && s.charAt(tp) !== qc2) tp++;
        if (s.charAt(tp) !== qc2) { ctx.budget -= tp - start; return null; }
        p = tp + 1;
        while (p < n && (s.charAt(p) === " " || s.charAt(p) === "\t")) p++;
      }
      ctx.budget -= p - start;
      if (s.charAt(p) !== ")") return null;
      return { url: url, end: p + 1 };
    }

    while (i < n) {
      var ch = s.charAt(i);
      if (!SPECIAL[ch]) { var st = i; i++; while (i < n && !SPECIAL[s.charAt(i)]) i++; tx += s.slice(st, i); continue; }

      if (ch === "\\") {
        var nc = s.charAt(i + 1);
        if (nc === "\n") { flush(); toks.push({ t: "br" }); i += 2; continue; }
        if (nc && ESCAPABLE.test(nc)) { tx += nc; i += 2; continue; }
        tx += "\\"; i++; continue;
      }
      if (ch === "\n") {
        var sp = 0; while (sp < tx.length && tx.charAt(tx.length - 1 - sp) === " ") sp++;
        if (sp >= 2) { tx = tx.slice(0, tx.length - sp); flush(); toks.push({ t: "br" }); i++; while (s.charAt(i) === " ") i++; continue; }
        if (sp > 0) tx = tx.slice(0, tx.length - sp);
        tx += "\n"; i++; while (s.charAt(i) === " " || s.charAt(i) === "\t") i++; continue;
      }
      if (ch === "`") {
        var L = 1; while (s.charAt(i + L) === "`") L++;
        var arr = runs && runs[L], found = -1;
        if (arr) {
          var cu = cursor[L] || 0;
          while (cu < arr.length && arr[cu] <= i) cu++;
          cursor[L] = cu;
          if (cu < arr.length) found = arr[cu];
        }
        if (found >= 0) {
          var inner = s.slice(i + L, found).replace(/\n/g, " ");
          if (inner.length > 2 && inner.charAt(0) === " " && inner.charAt(inner.length - 1) === " " && trimBoth(inner) !== "") inner = inner.slice(1, -1);
          flush(); toks.push({ t: "code", v: inner });
          i = found + L;
        } else { tx += s.slice(i, i + L); i += L; }
        continue;
      }
      if (ch === "*" || ch === "_" || ch === "~") {
        var run = 1; while (s.charAt(i + run) === ch) run++;
        var prev = i > 0 ? s.charAt(i - 1) : " ", next = i + run < n ? s.charAt(i + run) : " ";
        if (ch === "~" && run !== 2) { tx += s.slice(i, i + run); i += run; continue; }
        var left = !isWs(next) && (!isPunct(next) || isWs(prev) || isPunct(prev));
        var right = !isWs(prev) && (!isPunct(prev) || isWs(next) || isPunct(next));
        var canOpen = left, canClose = right;
        if (ch === "_") { canOpen = left && (!right || isPunct(prev)); canClose = right && (!left || isPunct(next)); }
        if (ctx.budget <= 0) { canOpen = false; canClose = false; }
        flush();
        var tok = { t: "delim", ch: ch, n: run, orig: run, opens: [], closes: [] };
        toks.push(tok);
        if (canClose) {
          while (tok.n > 0 && ctx.budget > 0) {
            var si = stack.length - 1;
            while (si >= 0 && stack[si].ch !== ch) { si--; ctx.budget--; }
            if (si < 0) break;
            var op = stack[si];
            stack.length = si + 1;
            var use = ch === "~" ? 2 : (tok.n >= 2 && op.n >= 2 ? 2 : 1);
            op.n -= use; tok.n -= use;
            var kind = ch === "~" ? "del" : (use === 2 ? "strong" : "em");
            op.opens.push(kind); tok.closes.push(kind);
            if (op.n <= 0) stack.pop();
            ctx.budget--;
          }
        }
        if (tok.n > 0 && canOpen) stack.push(tok);
        i += run;
        continue;
      }
      if ((ch === "[" || ch === "!") && !ctx.noLinks && ctx.budget > 0) {
        var isImg = ch === "!", at = isImg ? i + 1 : i;
        if (s.charAt(at) === "[" && close && close[at] != null && s.charAt(close[at] + 1) === "(") {
          var dst = destination(close[at] + 2);
          if (dst) {
            var label = s.slice(at + 1, close[at]);
            flush();
            toks.push({ t: "link", url: dst.url, img: isImg, kids: parseInline(label, { budget: ctx.budget > 0 ? 30 * label.length + 200 : 0, noLinks: true }), label: label });
            i = dst.end;
            continue;
          }
        }
        tx += ch; i++; continue;
      }
      if (ch === "<" && !ctx.noLinks && ctx.budget > 0 && /^<https?:\/\//i.test(s.slice(i, i + 9))) {
        var e3 = i + 1;
        while (e3 < n && e3 - i < MAX_URL && s.charAt(e3) !== ">" && !isWs(s.charAt(e3)) && s.charAt(e3) !== "<") e3++;
        ctx.budget -= e3 - i;
        if (s.charAt(e3) === ">") {
          var u2 = s.slice(i + 1, e3);
          flush(); toks.push({ t: "link", url: u2, img: false, kids: [{ t: "text", v: u2 }], label: u2, auto: true });
          i = e3 + 1; continue;
        }
        tx += "<"; i++; continue;
      }
      if (ch === "h" && !ctx.noLinks && ctx.budget > 0 && (s.substr(i, 7) === "http://" || s.substr(i, 8) === "https://") && (i === 0 || !/[A-Za-z0-9_]/.test(s.charAt(i - 1)))) {
        var e4 = i;
        while (e4 < n && e4 - i < MAX_URL && !isWs(s.charAt(e4)) && s.charAt(e4) !== "<" && s.charAt(e4) !== ">" && s.charCodeAt(e4) > 31) e4++;
        ctx.budget -= e4 - i;
        var raw = s.slice(i, e4);
        for (;;) {
          var lc = raw.charAt(raw.length - 1);
          if (".,;:!?'\"*_~".indexOf(lc) >= 0) raw = raw.slice(0, -1);
          else if ((lc === ")" && raw.split("(").length < raw.split(")").length) || (lc === "]" && raw.split("[").length < raw.split("]").length)) raw = raw.slice(0, -1);
          else break;
        }
        if (raw.length > 8) {
          flush(); toks.push({ t: "link", url: raw, img: false, kids: [{ t: "text", v: raw }], label: raw, auto: true });
          i += raw.length; continue;
        }
      }
      tx += ch; i++;
    }
    flush();

    /* build the tree from the flat tokens and the recorded delimiter matches */
    var rootNode = { c: [] }, frames = [rootNode];
    function top() { return frames[frames.length - 1]; }
    function pushText(v) { if (!v) return; var c = top().c, last = c[c.length - 1]; if (last && last.t === "text") last.v += v; else c.push({ t: "text", v: v }); }
    toks.forEach(function (t) {
      if (t.t === "text") { pushText(t.v); return; }
      if (t.t !== "delim") { top().c.push(t); return; }
      t.closes.forEach(function (kind) {
        if (frames.length > 1 && top().kind === kind) { var f = frames.pop(); top().c.push({ t: kind, c: f.c }); }
      });
      if (t.n > 0) pushText(new Array(t.n + 1).join(t.ch));
      for (var k = t.opens.length - 1; k >= 0; k--) frames.push({ kind: t.opens[k], c: [] });
    });
    while (frames.length > 1) { var fr = frames.pop(); top().c.push({ t: fr.kind, c: fr.c }); }
    return rootNode.c;
  }

  /* ================= syntax coloring (small, optional) ================= */
  function words(s, ci) { var o = { ci: !!ci }; s.split(" ").forEach(function (w) { o[ci ? w.toLowerCase() : w] = 1; }); return o; }
  var STR2 = /"(?:[^"\\\n]|\\.)*"?|'(?:[^'\\\n]|\\.)*'?/y;
  var NUM = /0[xX][0-9a-fA-F_]+|\d[\d_]*(?:\.\d+)?(?:[eE][+-]?\d+)?/y;
  var WORD = /[A-Za-z_$][\w$]*/y;
  var LANGS = {
    py: { kw: words("False None True and as assert async await break class continue def del elif else except finally for from global if import in is lambda nonlocal not or pass raise return try while with yield self cls print"),
      rules: [["c", /#.*/y], ["s", /[rRbBfFuU]{0,2}(?:"""[\s\S]*?(?:"""|$)|'''[\s\S]*?(?:'''|$))/y], ["s", /[rRbBfFuU]{0,2}(?:"(?:[^"\\\n]|\\.)*"?|'(?:[^'\\\n]|\\.)*'?)/y], ["w", WORD], ["n", NUM]] },
    js: { kw: words("async await break case catch class const continue debugger default delete do else enum export extends false finally for from function if implements import in instanceof interface let new null of private protected public readonly return static super switch this throw true try type typeof undefined var void while with yield as get set"),
      rules: [["c", /\/\/.*/y], ["c", /\/\*[\s\S]*?(?:\*\/|$)/y], ["s", /`(?:[^`\\]|\\[\s\S])*`?/y], ["s", STR2], ["w", WORD], ["n", NUM]] },
    json: { kw: words("true false null"), rules: [["s", STR2], ["w", WORD], ["n", /-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?/y]] },
    sh: { kw: words("if then else elif fi for while until do done case esac in function select return exit break continue local export readonly declare unset echo cd set source alias sudo"),
      rules: [["c", /#.*/y], ["s", STR2], ["v", /\$(?:\{[^}\n]{0,80}\}?|[A-Za-z_]\w*|[0-9@#?$!*-])/y], ["w", WORD], ["n", NUM]] },
    ps: { ci: true, kw: words("function param begin process end if elseif else foreach for while do until switch try catch finally throw return break continue in where-object foreach-object write-host write-output get-childitem set-location get-content set-content remove-item new-item import-module", true),
      rules: [["c", /<#[\s\S]*?(?:#>|$)/y], ["c", /#.*/y], ["s", STR2], ["v", /\$(?:\{[^}\n]{0,80}\}?|[\w:]+)/y], ["w", /[A-Za-z_][\w-]*/y], ["n", NUM]] },
    html: { kw: {}, rules: [["c", /<!--[\s\S]*?(?:-->|$)/y], ["k", /<\/?[A-Za-z][\w:.\-]*/y], ["s", STR2], ["w", /[A-Za-z_][\w\-]*/y], ["n", NUM]] },
    css: { kw: {}, rules: [["c", /\/\*[\s\S]*?(?:\*\/|$)/y], ["s", STR2], ["k", /@[\w-]+/y], ["k", /[A-Za-z-][\w-]*(?=[ \t]*:)/y], ["w", /[A-Za-z_-][\w-]*/y], ["n", /#[0-9a-fA-F]{3,8}\b|\d+(?:\.\d+)?(?:px|em|rem|%|vh|vw|s|ms|deg)?/y]] }
  };
  var ALIAS = { python: "py", py: "py", python3: "py", javascript: "js", js: "js", jsx: "js", mjs: "js", typescript: "js", ts: "js", tsx: "js", json: "json", jsonc: "json",
    bash: "sh", sh: "sh", shell: "sh", zsh: "sh", console: "sh", powershell: "ps", ps1: "ps", pwsh: "ps", html: "html", xml: "html", svg: "html", css: "css" };

  function highlight(code, lang) {
    var key = String(lang || "").toLowerCase(), own = Object.prototype.hasOwnProperty;
    var spec = own.call(ALIAS, key) ? LANGS[ALIAS[key]] : null;
    if (!spec || code.length > MAX_HIGHLIGHT) return [{ c: "", v: code }];
    var out = [], plain = "", i = 0, n = code.length, rules = spec.rules;
    function put(c, v) {
      if (!c) { plain += v; return; }
      if (plain) { out.push({ c: "", v: plain }); plain = ""; }
      out.push({ c: c, v: v });
    }
    while (i < n) {
      var hit = false;
      for (var r = 0; r < rules.length; r++) {
        var re = rules[r][1];
        re.lastIndex = i;
        var m = re.exec(code);
        if (!m || !m[0].length) continue;
        var c = rules[r][0], v = m[0];
        if (c === "w") c = own.call(spec.kw, spec.ci ? v.toLowerCase() : v) ? "k" : "";
        put(c, v); i += v.length; hit = true; break;
      }
      if (!hit) { plain += code.charAt(i); i++; }
    }
    if (plain) out.push({ c: "", v: plain });
    return out;
  }

  /* ================= DOM builder ================= */
  function parse(src, opts) {
    opts = opts || {};
    var text = String(src == null ? "" : src), max = opts.maxChars || MAX_CHARS, tail = "";
    if (text.length > max) { tail = text.slice(max); text = text.slice(0, max); }
    return { blocks: parseBlocks(splitLines(text), 0), tail: tail };
  }

  function copyText(doc, win, text) {
    try {
      if (win && win.navigator && win.navigator.clipboard && win.navigator.clipboard.writeText) {
        return win.navigator.clipboard.writeText(text).then(function () { return true; }, function () { return false; });
      }
    } catch (e) { /* fall through */ }
    try {
      var ta = doc.createElement("textarea");
      ta.value = text; ta.className = "md-clip";
      ta.setAttribute("readonly", "readonly"); ta.setAttribute("aria-hidden", "true");
      doc.body.appendChild(ta); ta.select();
      var ok = doc.execCommand("copy");
      doc.body.removeChild(ta);
      return Promise.resolve(!!ok);
    } catch (e2) { return Promise.resolve(false); }
  }

  function render(src, opts) {
    opts = opts || {};
    var doc = opts.document || (typeof document !== "undefined" ? document : null);
    var win = opts.window || (typeof window !== "undefined" ? window : null);
    var parsed = parse(src, opts);

    function el(tag, cls, text) {
      var n = doc.createElement(tag);
      if (cls) n.className = cls;
      if (text != null) n.textContent = text;
      return n;
    }
    function inlineInto(parent, nodes) {
      nodes.forEach(function (nd) {
        switch (nd.t) {
          case "text": parent.appendChild(doc.createTextNode(nd.v)); break;
          case "br": parent.appendChild(el("br")); break;
          case "code": parent.appendChild(el("code", "md-ic", nd.v)); break;
          case "em": case "strong": case "del": { var w = el(nd.t === "del" ? "del" : nd.t); inlineInto(w, nd.c); parent.appendChild(w); break; }
          case "link": {
            var href = allowedUrl(nd.url);
            if (nd.img) {
              var alt = trimBoth(nd.label.replace(/[\r\n]+/g, " ")) || "image";
              if (href) {
                var ia = el("a", "md-link md-imglink"); ia.href = href; ia.target = "_blank"; ia.rel = "noopener noreferrer"; ia.title = href;
                ia.appendChild(doc.createTextNode("Image: " + alt)); parent.appendChild(ia);
              } else parent.appendChild(doc.createTextNode("Image: " + alt));
              break;
            }
            if (href) {
              var a = el("a", "md-link"); a.href = href; a.target = "_blank"; a.rel = "noopener noreferrer"; a.title = href;
              inlineInto(a, nd.kids); parent.appendChild(a);
            } else {
              inlineInto(parent, nd.kids);
              if (!nd.auto && nd.url) parent.appendChild(doc.createTextNode(" (" + (nd.url.length > 120 ? nd.url.slice(0, 120) + "..." : nd.url) + ")"));
            }
            break;
          }
          default: break;
        }
      });
    }
    function inlineText(parent, text) { inlineInto(parent, parseInline(text)); }

    function codeBlock(b) {
      var box = el("div", "md-code" + (b.open ? " md-code-open" : ""));
      var head = el("div", "md-code-head");
      head.appendChild(el("span", "md-lang", b.lang || "code"));
      var btn = el("button", "md-copy", "Copy");
      btn.type = "button";
      btn.setAttribute("aria-label", "Copy code" + (b.lang ? " (" + b.lang + ")" : ""));
      var timer = null;
      btn.addEventListener("click", function () {
        copyText(doc, win, b.text).then(function (ok) {
          btn.textContent = ok ? "Copied" : "Copy failed";
          if (timer && win && win.clearTimeout) win.clearTimeout(timer);
          if (win && win.setTimeout) timer = win.setTimeout(function () { btn.textContent = "Copy"; }, 1800);
        });
      });
      head.appendChild(btn);
      var pre = el("pre", "md-pre"), code = el("code");
      pre.setAttribute("tabindex", "0");
      highlight(b.text, b.lang).forEach(function (seg) {
        if (seg.c) code.appendChild(el("span", "tk-" + seg.c, seg.v)); else code.appendChild(doc.createTextNode(seg.v));
      });
      if (!b.text) code.appendChild(doc.createTextNode(" "));
      pre.appendChild(code);
      box.appendChild(head); box.appendChild(pre);
      return box;
    }

    function blocksInto(parent, blocks, tight) {
      blocks.forEach(function (b, idx) {
        switch (b.t) {
          case "p":
            if (tight && idx === 0) { inlineText(parent, b.text); break; }
            var p = el("p"); inlineText(p, b.text); parent.appendChild(p); break;
          case "h": var hh = el("h" + Math.min(6, b.level + 2), "md-h md-h" + b.level); inlineText(hh, b.text); parent.appendChild(hh); break;
          case "hr": parent.appendChild(el("hr", "md-hr")); break;
          case "quote": { var q = el("blockquote", "md-quote"); blocksInto(q, b.c, false); parent.appendChild(q); break; }
          case "code": parent.appendChild(codeBlock(b)); break;
          case "ul": case "ol": {
            var list = el(b.t, "md-list" + (b.loose ? " md-loose" : ""));
            if (b.t === "ol" && b.start !== 1) list.setAttribute("start", String(b.start));
            b.items.forEach(function (it) {
              var li = el("li");
              blocksInto(li, it, !b.loose);
              list.appendChild(li);
            });
            parent.appendChild(list); break;
          }
          case "table": {
            var wrap = el("div", "md-table-wrap"), tbl = el("table", "md-table"), thead = el("thead"), tr = el("tr");
            wrap.setAttribute("tabindex", "0");
            b.head.forEach(function (c, ci) { var th = el("th", b.align[ci] ? "md-al-" + b.align[ci] : ""); inlineText(th, c); tr.appendChild(th); });
            thead.appendChild(tr); tbl.appendChild(thead);
            var tbody = el("tbody");
            b.rows.forEach(function (row) {
              var r = el("tr");
              for (var ci = 0; ci < b.head.length; ci++) { var td = el("td", b.align[ci] ? "md-al-" + b.align[ci] : ""); inlineText(td, row[ci] || ""); r.appendChild(td); }
              tbody.appendChild(r);
            });
            tbl.appendChild(tbody); wrap.appendChild(tbl); parent.appendChild(wrap); break;
          }
          default: break;
        }
      });
    }

    var frag = doc.createDocumentFragment();
    blocksInto(frag, parsed.blocks, false);
    if (parsed.tail) frag.appendChild(el("div", "md-plain", parsed.tail));
    return frag;
  }

  return { render: render, parse: parse, parseInline: parseInline, highlight: highlight, allowedUrl: allowedUrl, MAX_CHARS: MAX_CHARS };
});
