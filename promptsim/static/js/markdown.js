// Minimal, safe Markdown renderer for story content.
// Supports paragraphs, line breaks, **bold**, *italic*, `code`, tables,
// unordered/ordered lists, headings and horizontal rules. All text is escaped;
// raw HTML in the source is never emitted.

export function escapeHtml(text) {
  return String(text)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}

export function renderInline(text) {
  let html = escapeHtml(text);
  const codes = [];
  html = html.replace(/`([^`]+)`/g, (_, code) => {
    codes.push(code);
    return `\u0000${codes.length - 1}\u0000`;
  });
  html = html.replace(/~~([^~]+)~~/g, '<del>$1</del>');
  html = html.replace(/\*\*([^*]+(?:\*(?!\*)[^*]*)*)\*\*/g, '<strong>$1</strong>');
  html = html.replace(/(^|[^*\w])\*([^*\n]+)\*(?!\*)/g, '$1<em>$2</em>');
  html = html.replace(/\u0000(\d+)\u0000/g, (_, i) => `<code>${codes[Number(i)]}</code>`);
  return html;
}

function isTableLine(line) {
  return /^\s*\|.*\|\s*$/.test(line);
}

function isSeparatorLine(line) {
  return /^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$/.test(line);
}

function splitRow(line) {
  const trimmed = line.trim().replace(/^\|/, '').replace(/\|$/, '');
  return trimmed.split('|').map((cell) => cell.trim());
}

function cellClass(cell) {
  const plain = cell.replace(/[*_`]/g, '').trim();
  if (/^FAIL\b/i.test(plain)) return ' class="cell-fail"';
  if (/^PASS\b/i.test(plain)) return ' class="cell-pass"';
  if (/^\d{1,3}(\.\d+)?%$/.test(plain)) return ' class="cell-percent"';
  return '';
}

function renderTable(lines) {
  const header = splitRow(lines[0]);
  let aligns = [];
  let bodyStart = 1;
  if (lines.length > 1 && isSeparatorLine(lines[1])) {
    aligns = splitRow(lines[1]).map((cell) => {
      const left = cell.startsWith(':');
      const right = cell.endsWith(':');
      if (left && right) return 'center';
      if (right) return 'right';
      return 'left';
    });
    bodyStart = 2;
  }
  const alignAttr = (i) => (aligns[i] && aligns[i] !== 'left' ? ` style="text-align:${aligns[i]}"` : '');
  let html = '<table><thead><tr>';
  header.forEach((cell, i) => { html += `<th${alignAttr(i)}>${renderInline(cell)}</th>`; });
  html += '</tr></thead><tbody>';
  for (let r = bodyStart; r < lines.length; r += 1) {
    const cells = splitRow(lines[r]);
    html += '<tr>';
    cells.forEach((cell, i) => { html += `<td${alignAttr(i)}${cellClass(cell)}>${renderInline(cell)}</td>`; });
    html += '</tr>';
  }
  html += '</tbody></table>';
  return html;
}

function renderList(lines, ordered) {
  const tag = ordered ? 'ol' : 'ul';
  let html = `<${tag}>`;
  for (const line of lines) {
    const item = line.replace(/^\s*(?:[-*+]|\d+[.)])\s+/, '');
    html += `<li>${renderInline(item)}</li>`;
  }
  html += `</${tag}>`;
  return html;
}

function renderParagraph(lines) {
  const parts = lines.map((line) => {
    const hardBreak = /\s{2,}$/.test(line);
    return renderInline(line.replace(/\s+$/, '')) + (hardBreak ? '<br>' : '');
  });
  // Lines inside one paragraph that end with a hard break keep their break; others join with a space.
  let html = '';
  parts.forEach((part, i) => {
    html += part;
    if (i < parts.length - 1 && !part.endsWith('<br>')) html += ' ';
  });
  return `<p>${html}</p>`;
}

export function renderMarkdown(text) {
  const lines = String(text || '').replace(/\r\n?/g, '\n').split('\n');
  let html = '';
  let i = 0;
  while (i < lines.length) {
    const line = lines[i];
    if (!line.trim()) { i += 1; continue; }
    const heading = /^(#{1,6})\s+(.*)$/.exec(line);
    if (heading) {
      const level = Math.min(6, heading[1].length + 2);
      html += `<h${level}>${renderInline(heading[2])}</h${level}>`;
      i += 1;
      continue;
    }
    if (/^\s*(-{3,}|\*{3,}|_{3,})\s*$/.test(line)) { html += '<hr>'; i += 1; continue; }
    if (isTableLine(line)) {
      const block = [];
      while (i < lines.length && isTableLine(lines[i])) { block.push(lines[i]); i += 1; }
      html += renderTable(block);
      continue;
    }
    const listMatch = /^\s*(?:([-*+])|(\d+[.)]))\s+/.exec(line);
    if (listMatch) {
      const ordered = Boolean(listMatch[2]);
      const block = [];
      while (i < lines.length && /^\s*(?:[-*+]|\d+[.)])\s+/.test(lines[i])) { block.push(lines[i]); i += 1; }
      html += renderList(block, ordered);
      continue;
    }
    const block = [];
    while (i < lines.length && lines[i].trim() && !isTableLine(lines[i]) && !/^\s*(?:[-*+]|\d+[.)])\s+/.test(lines[i]) && !/^#{1,6}\s/.test(lines[i])) {
      block.push(lines[i]);
      i += 1;
    }
    html += renderParagraph(block);
  }
  return html;
}

// Extract "| name | 99.7% |" rows for progress presentations.
export function extractPercentRows(text) {
  const rows = [];
  for (const line of String(text || '').split('\n')) {
    const m = /^\s*\|\s*([^|]+?)\s*\|\s*(\d{1,3}(?:\.\d+)?)\s*%\s*\|\s*$/.exec(line);
    if (m) rows.push({ name: m[1], progress: Number(m[2]) });
  }
  return rows;
}
