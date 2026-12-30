import test from 'node:test';
import assert from 'node:assert/strict';
import { renderMarkdown, renderInline, extractPercentRows } from '../../promptsim/static/js/markdown.js';
import { buildSchedule, charsAt, mulberry32, hashSeed } from '../../promptsim/static/js/typing.js';

test('inline formatting and escaping', () => {
  assert.equal(renderInline('a **bold** and *em* with `code`'), 'a <strong>bold</strong> and <em>em</em> with <code>code</code>');
  assert.equal(renderInline('<script>alert(1)</script>'), '&lt;script&gt;alert(1)&lt;/script&gt;');
  assert.equal(renderInline('`**not bold**`'), '<code>**not bold**</code>');
  assert.equal(renderInline('I found **CodeSquire-0.3B-Open**, a model.'), 'I found <strong>CodeSquire-0.3B-Open</strong>, a model.');
});

test('paragraphs, hard breaks, lists and tables', () => {
  const md = '**To:** A  \n**From:** B\n\n- **Item:** one\n- two\n\n| Test | Result |\n|---|---:|\n| B01 | FAIL: prose |\n| B02 | PASS |\n';
  const html = renderMarkdown(md);
  assert.ok(html.startsWith('<p><strong>To:</strong> A<br><strong>From:</strong> B</p>'));
  assert.ok(html.includes('<ul><li><strong>Item:</strong> one</li><li>two</li></ul>'));
  assert.ok(html.includes('<table><thead><tr><th>Test</th><th style="text-align:right">Result</th></tr></thead>'));
  assert.ok(html.includes('<td style="text-align:right" class="cell-fail">FAIL: prose</td>'));
  assert.ok(html.includes('class="cell-pass">PASS</td>'));
});

test('percent rows are extracted for progress boards', () => {
  const rows = extractPercentRows('| Deliverable | Reported |\n|---|---:|\n| CSV export | 99.2% |\n| Archive | 98.4% |\n');
  assert.deepEqual(rows, [{ name: 'CSV export', progress: 99.2 }, { name: 'Archive', progress: 98.4 }]);
});

test('typing schedule is deterministic, monotonic and ends exactly at the total', () => {
  const text = 'Hello, world. This is a test!\n\nSecond paragraph.';
  const a = buildSchedule(text, 4000, 42);
  const b = buildSchedule(text, 4000, 42);
  assert.deepEqual(Array.from(a), Array.from(b));
  for (let i = 1; i < a.length; i += 1) assert.ok(a[i] >= a[i - 1]);
  assert.ok(Math.abs(a[a.length - 1] - 4000) < 1e-6);
  const other = buildSchedule(text, 4000, 43);
  assert.notDeepEqual(Array.from(a), Array.from(other));
  // Punctuation introduces a visibly longer gap after a full stop than between letters.
  const stop = text.indexOf('.') + 1;
  const gapAfterStop = a[stop] - a[stop - 1];
  const gapLetters = a[2] - a[1];
  assert.ok(gapAfterStop > gapLetters * 2);
});

test('charsAt maps elapsed time to visible characters', () => {
  const times = buildSchedule('abcdef', 600, 1);
  assert.equal(charsAt(times, -1), 0);
  assert.equal(charsAt(times, 600), 6);
  assert.equal(charsAt(times, 1e9), 6);
  const mid = charsAt(times, 300);
  assert.ok(mid > 0 && mid < 6);
  assert.equal(charsAt(buildSchedule('', 100, 1), 50, 0), 0);
});

test('seeded random helpers are stable', () => {
  const r1 = mulberry32(7);
  const r2 = mulberry32(7);
  assert.equal(r1(), r2());
  assert.equal(hashSeed('abc'), hashSeed('abc'));
  assert.notEqual(hashSeed('abc'), hashSeed('abd'));
});
