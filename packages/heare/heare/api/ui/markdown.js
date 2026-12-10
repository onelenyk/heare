/**
 * A small, dependency-free Markdown renderer for the chat page.
 *
 * The model writes Markdown because that is what it knows; until now the page
 * escaped it into one paragraph. This module turns the useful subset into
 * safe HTML: paragraphs, headings, lists, quotes, fenced code, GFM tables,
 * links, images and inline emphasis. Raw HTML is never passed through, and
 * every URL is checked against a small allowlist.
 *
 * It is pure text -> text so tests can run it under Node without a DOM.
 */

const MAX_CHARS = 16 * 1024;
const ESCAPES = { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" };
const SLOT = /\u0000(\d+)\u0000/g;
const FENCE = /^\s*(`{3,}|~{3,})(.*)$/;
const HEADING = /^\s{0,3}(#{1,6})\s+(.*)$/;
const RULE = /^\s*([-*_])(?:\s*\1){2,}\s*$/;
const QUOTE = /^\s*>\s?(.*)$/;
const LIST = /^(\s*)([-*+]|\d+[.)])\s+(.*)$/;
const DELIM = /^:?-{3,}:?$/;

const escape = value => String(value ?? "").replace(/[&<>"']/g, ch => ESCAPES[ch]);

/** Only ordinary web links, email and same-origin paths become anchors. */
function safeUrl(raw) {
  const value = String(raw ?? "").trim();
  if (!value) return null;
  if (value.startsWith("#")) return value;
  try {
    const url = new URL(value, "https://heare.local");
    if (url.protocol === "http:" || url.protocol === "https:" || url.protocol === "mailto:") {
      return value;
    }
  } catch {
    /* not a URL */
  }
  return null;
}

/* A deliberately small highlighter. It is not a compiler: it colours the
   tokens people actually scan in a chat, and always escapes the source. */
const LANGUAGES = {
  python: [
    ["c", /#[^\n]*/g],
    ["s", /"""[\s\S]*?"""|'''[\s\S]*?'''|"(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])*'/g],
    ["k", /\b(?:False|None|True|and|as|assert|async|await|break|class|continue|def|del|elif|else|except|finally|for|from|global|if|import|in|is|lambda|nonlocal|not|or|pass|raise|return|try|while|with|yield|match|case)\b/g],
    ["n", /\b(?:0[xX][0-9a-fA-F]+|\d+(?:\.\d+)?)\b/g],
    ["f", /\b[A-Za-z_]\w*(?=\s*\()/g],
  ],
  javascript: [
    ["c", /\/\/[^\n]*|\/\*[\s\S]*?\*\//g],
    ["s", /`(?:\\.|[^`\\])*`|"(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])*'/g],
    ["k", /\b(?:async|await|break|case|catch|class|const|continue|debugger|default|delete|do|else|export|extends|finally|for|from|function|get|if|import|in|instanceof|let|new|of|return|set|static|super|switch|throw|try|typeof|var|void|while|with|yield)\b/g],
    ["n", /\b(?:0[xX][0-9a-fA-F]+|\d+(?:\.\d+)?)\b/g],
    ["f", /\b[A-Za-z_$][\w$]*(?=\s*\()/g],
  ],
  html: [
    ["c", /<!--[\s\S]*?-->/g],
    ["t", /<\/?[A-Za-z][^>]*>/g],
    ["s", /"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'/g],
  ],
  css: [
    ["c", /\/\*[\s\S]*?\*\//g],
    ["s", /"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'/g],
    ["k", /--?[A-Za-z][\w-]*/g],
    ["n", /#[0-9a-fA-F]{3,8}|\b\d+(?:\.\d+)?(?:px|rem|em|vh|vw|%|s|ms)?\b/g],
    ["f", /\.?[A-Za-z_][\w-]*(?=\s*:)/g],
  ],
  json: [
    ["s", /"(?:\\.|[^"\\])*"/g],
    ["k", /\b(?:true|false|null)\b/g],
    ["n", /-?\b\d+(?:\.\d+)?(?:[eE][+-]?\d+)?\b/g],
  ],
  bash: [
    ["c", /(^|\s)#[^\n]*/g],
    ["s", /"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'/g],
    ["k", /\b(?:if|then|else|elif|fi|for|while|do|done|case|esac|function|in|select|until|time)\b/g],
    ["v", /\$\{[^}]+\}|\$[A-Za-z_][\w]*/g],
  ],
  sql: [
    ["c", /--[^\n]*|\/\*[\s\S]*?\*\//g],
    ["s", /'(?:''|[^'])*'/g],
    ["k", /\b(?:ADD|ALL|ALTER|AND|AS|ASC|BETWEEN|BY|CREATE|DELETE|DESC|DISTINCT|DROP|FROM|GROUP|HAVING|INSERT|INTO|JOIN|LIMIT|NOT|NULL|OR|ORDER|SELECT|SET|TABLE|UPDATE|VALUES|WHERE)\b/gi],
    ["n", /\b\d+\b/g],
  ],
};
const ALIASES = {
  py: "python", python: "python",
  js: "javascript", ts: "javascript", javascript: "javascript", typescript: "javascript",
  html: "html", xml: "html", svg: "html",
  css: "css", scss: "css",
  json: "json", jsonc: "json",
  sh: "bash", shell: "bash", bash: "bash", zsh: "bash",
  sql: "sql",
};

export function highlight(code, language) {
  const lang = ALIASES[String(language || "").toLowerCase()];
  const rules = lang && LANGUAGES[lang];
  if (!rules) return escape(code);
  const source = String(code).replace(/\r\n?/g, "\n");
  const spans = [];
  for (const [type, pattern] of rules) {
    for (const match of source.matchAll(pattern)) {
      const start = match.index;
      const end = start + match[0].length;
      if (!match[0] || spans.some(span => start < span.end && end > span.start)) continue;
      spans.push({start, end, html: `<span class="tok-${type}">${escape(match[0])}</span>`});
    }
  }
  spans.sort((a, b) => a.start - b.start);
  let out = "";
  let at = 0;
  for (const span of spans) {
    out += escape(source.slice(at, span.start)) + span.html;
    at = span.end;
  }
  return out + escape(source.slice(at));
}

function inline(source, depth = 0) {
  if (!source) return "";
  const slots = [];
  const hold = html => `\u0000${slots.push(html) - 1}\u0000`;
  let text = String(source).replace(/\r\n?/g, "\n");

  // Code first: emphasis and links inside a code span are literal.
  text = text.replace(/`([^`\n]+)`/g, (_, code) => hold(`<code>${escape(code)}</code>`));

  if (depth < 3) {
    text = text.replace(/!\[([^\]\n]*)\]\(([^)\s]+)(?:\s+"[^"]*")?\)/g, (all, alt, url) => {
      const safe = safeUrl(url);
      return safe
        ? hold(`<img class="md-img" src="${escape(safe)}" alt="${escape(alt)}" loading="lazy">`)
        : escape(all);
    });
    text = text.replace(/\[([^\]\n]+)\]\(([^)\s]+)(?:\s+"[^"]*")?\)/g, (all, label, url) => {
      const safe = safeUrl(url);
      return safe
        ? hold(`<a href="${escape(safe)}" target="_blank" rel="noopener noreferrer">${inline(label, depth + 1)}</a>`)
        : escape(all);
    });
    text = text.replace(/\bhttps?:\/\/[^\s<]+/g, url => {
      const tail = url.match(/[),.;:!?]+$/);
      const clean = tail ? url.slice(0, -tail[0].length) : url;
      const safe = safeUrl(clean);
      return safe ? hold(`<a href="${escape(safe)}" target="_blank" rel="noopener noreferrer">${escape(clean)}</a>`) + (tail ? tail[0] : "") : url;
    });
  }

  text = escape(text);
  text = text.replace(/\*\*([^*\n][^*]*?)\*\*/g, "<strong>$1</strong>");
  text = text.replace(/__([^_\n][^_]*?)__/g, "<strong>$1</strong>");
  text = text.replace(/~~([^~\n][^~]*?)~~/g, "<del>$1</del>");
  text = text.replace(/(^|[^\w*])\*([^*\n]+?)\*(?=$|[^\w])/g, "$1<em>$2</em>");
  text = text.replace(/(^|[^\w_])_([^_\n]+?)_(?=$|[^\w])/g, "$1<em>$2</em>");
  return text.replace(SLOT, (_, index) => slots[+index] ?? "");
}

function listMatch(line) {
  const found = line.match(LIST);
  if (!found) return null;
  return {
    indent: found[1].length,
    ordered: /^\d/.test(found[2]),
    text: found[3],
  };
}

function startsBlock(lines, index) {
  const line = lines[index] ?? "";
  return Boolean(
    FENCE.test(line) || HEADING.test(line) || RULE.test(line) ||
    QUOTE.test(line) || listMatch(line) || tableAt(lines, index),
  );
}

function splitRow(line) {
  let row = String(line).trim();
  if (row.startsWith("|")) row = row.slice(1);
  if (row.endsWith("|")) row = row.slice(0, -1);
  const cells = [];
  let cell = "";
  let code = false;
  for (const ch of row) {
    if (ch === "`") code = !code;
    if (ch === "|" && !code) {
      cells.push(cell.trim());
      cell = "";
    } else {
      cell += ch;
    }
  }
  cells.push(cell.trim());
  return cells;
}

function alignOf(cell) {
  const text = cell.trim();
  if (text.startsWith(":") && text.endsWith(":")) return "center";
  if (text.endsWith(":")) return "right";
  if (text.startsWith(":")) return "left";
  return "";
}

function tableAt(lines, index) {
  const header = lines[index] ?? "";
  const delimiter = lines[index + 1] ?? "";
  if (!header.includes("|") || !delimiter.includes("|")) return null;
  const heads = splitRow(header);
  const rules = splitRow(delimiter);
  if (!heads.length || heads.length !== rules.length) return null;
  if (!rules.every(rule => DELIM.test(rule.trim()))) return null;
  const body = [];
  let i = index + 2;
  while (i < lines.length && lines[i].trim() && lines[i].includes("|")) {
    body.push(splitRow(lines[i]));
    i++;
  }
  const aligns = rules.map(alignOf);
  const cell = (tag, text, at) => {
    const cls = aligns[at] ? ` class="md-${aligns[at]}"` : "";
    return `<${tag}${cls}>${inline(text)}</${tag}>`;
  };
  const head = `<thead><tr>${heads.map((text, at) => cell("th", text, at)).join("")}</tr></thead>`;
  const rows = body.map(row => {
    const cells = heads.map((_, at) => cell("td", row[at] ?? "", at));
    return `<tr>${cells.join("")}</tr>`;
  }).join("");
  return {
    html: `<table class="md-table">${head}<tbody>${rows}</tbody></table>`,
    next: i,
  };
}

function listAt(lines, index, options) {
  const first = listMatch(lines[index]);
  if (!first) return null;
  const base = first.indent;
  const ordered = first.ordered;
  const items = [];
  let i = index;
  while (i < lines.length) {
    const item = listMatch(lines[i]);
    if (!item || item.indent !== base || item.ordered !== ordered) break;
    const body = [item.text];
    i++;
    while (i < lines.length) {
      const next = listMatch(lines[i]);
      if (next && next.indent === base) break;
      if (!lines[i].trim()) {
        // A loose list keeps its blank line when another item follows.
        const after = listMatch(lines[i + 1] || "");
        if (after && after.indent >= base && after.ordered === ordered) {
          body.push("");
          i++;
          continue;
        }
        break;
      }
      if (next && next.indent > base) {
        body.push(lines[i]);
        i++;
        continue;
      }
      if (/^\s+/.test(lines[i])) {
        body.push(lines[i].replace(new RegExp(`^\\s{0,${base}}`), ""));
        i++;
        continue;
      }
      break;
    }
    items.push(body);
  }
  const html = items.map(body => {
    let firstLine = body.shift() ?? "";
    let checked = null;
    const task = firstLine.match(/^\[([ xX])\]\s+(.*)$/);
    if (task) {
      checked = task[1].toLowerCase() === "x";
      firstLine = task[2];
    }
    const parts = [];
    if (firstLine) parts.push(inline(firstLine));
    let nested = [];
    for (const line of body) {
      if (listMatch(line)) nested.push(line);
      else if (line) parts.push(inline(line));
    }
    if (nested.length) parts.push(renderBlocks(nested.join("\n"), options));
    const box = checked === null ? "" : `<input type="checkbox" disabled${checked ? " checked" : ""}> `;
    return `<li>${box}${parts.join("<br>")}</li>`;
  }).join("");
  const tag = ordered ? "ol" : "ul";
  return { html: `<${tag} class="md-list">${html}</${tag}>`, next: i };
}

function renderBlocks(source, options) {
  const lines = source.replace(/\r\n?/g, "\n").split("\n");
  const out = [];
  let i = 0;
  while (i < lines.length) {
    const line = lines[i];
    if (!line.trim()) {
      i++;
      continue;
    }
    const fence = line.match(FENCE);
    if (fence) {
      const marker = fence[1][0];
      const language = String(fence[2] || "").trim().split(/\s+/)[0].replace(/[^\w+#.-]/g, "");
      i++;
      const code = [];
      while (i < lines.length && !new RegExp(`^\\s*${marker}{3,}\\s*$`).test(lines[i])) {
        code.push(lines[i]);
        i++;
      }
      if (i < lines.length) i++;
      const lang = language ? ` data-lang="${escape(language)}"` : "";
      const label = escape(language || "code");
      const copy = escape(options?.copyLabel || "Copy");
      out.push(`<div class="md-codebox"><div class="md-code-head"><span>${label}</span>` +
        `<button type="button" class="md-copy" data-copy>${copy}</button></div>` +
        `<pre class="md-code"${lang}><code>${highlight(code.join("\n"), language)}</code></pre></div>`);
      continue;
    }
    const heading = line.match(HEADING);
    if (heading) {
      const level = heading[1].length;
      out.push(`<h${level} class="md-h${level}">${inline(heading[2])}</h${level}>`);
      i++;
      continue;
    }
    if (RULE.test(line)) {
      out.push("<hr class=\"md-rule\">");
      i++;
      continue;
    }
    if (QUOTE.test(line)) {
      const quote = [];
      while (i < lines.length && QUOTE.test(lines[i])) {
        quote.push(lines[i].match(QUOTE)[1]);
        i++;
      }
      out.push(`<blockquote class="md-quote">${renderBlocks(quote.join("\n"), options)}</blockquote>`);
      continue;
    }
    const table = tableAt(lines, i);
    if (table) {
      out.push(table.html);
      i = table.next;
      continue;
    }
    const list = listAt(lines, i, options);
    if (list) {
      out.push(list.html);
      i = list.next;
      continue;
    }
    const paragraph = [];
    while (i < lines.length && lines[i].trim() && !startsBlock(lines, i)) {
      paragraph.push(lines[i]);
      i++;
    }
    if (paragraph.length) out.push(`<p>${paragraph.map(line => inline(line)).join("<br>")}</p>`);
    else i++;
  }
  return out.join("");
}

export function renderMarkdown(source, options = {}) {
  const text = String(source ?? "");
  if (!text.trim()) return "";
  if (text.length > MAX_CHARS) return `<pre class="md-plain">${escape(text)}</pre>`;
  return renderBlocks(text, options);
}
