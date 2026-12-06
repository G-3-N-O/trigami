/* Help renderer and search. A tiny, safe Markdown subset built with DOM calls and
   textContent only: every character of input is treated as text. Links are limited
   to in-page anchors, help pages (help:slug) and https URLs. */
(function () {
  "use strict";

  function el(tag, cls, text) {
    var n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text != null) n.textContent = text;
    return n;
  }

  function safeHref(url) {
    url = String(url || "").trim();
    if (/^#[\w-]*$/.test(url)) return url;
    if (/^help:[a-z0-9-]+$/.test(url)) return url;
    if (/^https:\/\/[^\s"'<>]+$/i.test(url)) return url;
    return null;
  }

  // Inline: `code`, **bold**, *italic*, [text](url). Everything else is plain text.
  var INLINE = /(`[^`]+`)|(\*\*[^*]+\*\*)|(\*[^*\s][^*]*\*)|(\[[^\]]+\]\([^)\s]+\))/;

  function inline(parent, text) {
    var rest = String(text);
    while (rest.length) {
      var m = INLINE.exec(rest);
      if (!m) { parent.appendChild(document.createTextNode(rest)); break; }
      if (m.index > 0) parent.appendChild(document.createTextNode(rest.slice(0, m.index)));
      var tok = m[0];
      if (m[1]) {
        parent.appendChild(el("code", null, tok.slice(1, -1)));
      } else if (m[2]) {
        var b = el("strong"); inline(b, tok.slice(2, -2)); parent.appendChild(b);
      } else if (m[3]) {
        var i = el("em"); inline(i, tok.slice(1, -1)); parent.appendChild(i);
      } else {
        var lm = /^\[([^\]]+)\]\(([^)\s]+)\)$/.exec(tok);
        var href = lm ? safeHref(lm[2]) : null;
        if (!href) {
          parent.appendChild(document.createTextNode(lm ? lm[1] : tok));
        } else {
          var a = el("a", null, lm[1]);
          a.setAttribute("href", href);
          if (href.indexOf("https:") === 0) { a.setAttribute("target", "_blank"); a.setAttribute("rel", "noopener noreferrer"); }
          if (href.indexOf("help:") === 0) a.setAttribute("data-help", href.slice(5));
          parent.appendChild(a);
        }
      }
      rest = rest.slice(m.index + tok.length);
    }
  }

  function slugify(s) {
    return String(s).toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "");
  }

  function splitRow(line) {
    return line.replace(/^\s*\|/, "").replace(/\|\s*$/, "").split("|").map(function (c) { return c.trim(); });
  }

  function render(md) {
    var frag = document.createDocumentFragment();
    var lines = String(md == null ? "" : md).replace(/\r\n?/g, "\n").split("\n");
    var i = 0;
    while (i < lines.length) {
      var line = lines[i];
      if (/^\s*$/.test(line)) { i++; continue; }

      var fence = /^```/.exec(line);
      if (fence) {
        var buf = []; i++;
        while (i < lines.length && !/^```/.test(lines[i])) { buf.push(lines[i]); i++; }
        i++;
        var pre = el("pre"); pre.appendChild(el("code", null, buf.join("\n")));
        frag.appendChild(pre);
        continue;
      }

      var h = /^(#{1,3})\s+(.*)$/.exec(line);
      if (h) {
        var hn = el("h" + h[1].length);
        hn.id = "h-" + slugify(h[2]);
        inline(hn, h[2]);
        frag.appendChild(hn); i++;
        continue;
      }

      if (/^\s*(-{3,}|\*{3,})\s*$/.test(line)) { frag.appendChild(el("hr")); i++; continue; }

      if (/^\s*\|/.test(line) && i + 1 < lines.length && /^\s*\|[\s:|-]+\|\s*$/.test(lines[i + 1])) {
        var table = el("table"), thead = el("thead"), tr = el("tr");
        splitRow(line).forEach(function (c) { var th = el("th"); inline(th, c); tr.appendChild(th); });
        thead.appendChild(tr); table.appendChild(thead);
        var tbody = el("tbody"); i += 2;
        while (i < lines.length && /^\s*\|/.test(lines[i])) {
          var r = el("tr");
          splitRow(lines[i]).forEach(function (c) { var td = el("td"); inline(td, c); r.appendChild(td); });
          tbody.appendChild(r); i++;
        }
        table.appendChild(tbody); frag.appendChild(table);
        continue;
      }

      var lm = /^(\s*)([-*]|\d+\.)\s+(.*)$/.exec(line);
      if (lm) {
        var ordered = /\d/.test(lm[2]);
        var list = el(ordered ? "ol" : "ul");
        while (i < lines.length) {
          var m2 = /^(\s*)([-*]|\d+\.)\s+(.*)$/.exec(lines[i]);
          if (!m2) break;
          var li = el("li"), txt = m2[3]; i++;
          while (i < lines.length && /^\s{2,}\S/.test(lines[i]) && !/^\s*([-*]|\d+\.)\s/.test(lines[i])) { txt += " " + lines[i].trim(); i++; }
          inline(li, txt); list.appendChild(li);
        }
        frag.appendChild(list);
        continue;
      }

      var para = [];
      while (i < lines.length && !/^\s*$/.test(lines[i]) && !/^(#{1,3}\s|```|\s*([-*]|\d+\.)\s)/.test(lines[i])) { para.push(lines[i].trim()); i++; }
      var p = el("p"); inline(p, para.join(" "));
      frag.appendChild(p);
    }
    return frag;
  }

  function plain(md) {
    return String(md || "").replace(/```[\s\S]*?```/g, " ").replace(/[`*#>|]/g, " ").replace(/\[([^\]]+)\]\([^)]*\)/g, "$1").replace(/\s+/g, " ").trim();
  }

  // pages: [{slug, title, text}] ; returns [{slug, title, snippet, score}] best first
  function search(pages, query) {
    var terms = String(query || "").toLowerCase().split(/\s+/).filter(Boolean);
    if (!terms.length) return [];
    var out = [];
    pages.forEach(function (pg) {
      var body = plain(pg.text), low = body.toLowerCase(), title = String(pg.title || "").toLowerCase();
      var score = 0, first = -1;
      for (var t = 0; t < terms.length; t++) {
        var term = terms[t], inTitle = title.indexOf(term) >= 0, at = low.indexOf(term);
        if (!inTitle && at < 0) return;       // every term must appear
        if (inTitle) score += 10;
        if (at >= 0) { score += 1; if (first < 0 || at < first) first = at; }
      }
      var start = Math.max(0, first < 0 ? 0 : first - 40);
      var snip = body.slice(start, start + 140);
      out.push({ slug: pg.slug, title: pg.title, snippet: (start > 0 ? "…" : "") + snip + (start + 140 < body.length ? "…" : ""), score: score });
    });
    out.sort(function (a, b) { return b.score - a.score; });
    return out;
  }

  window.SHHelp = { render: render, search: search };
})();
