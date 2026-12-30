import test from 'node:test';
import assert from 'node:assert/strict';
import { PlaybackEngine, scaleEvents, DEFAULT_DIRECTOR, TYPING } from '../../promptsim/static/js/engine.js';
import { composeDraftAt } from '../../promptsim/static/js/typing.js';
import { renderInline, renderMarkdown } from '../../promptsim/static/js/markdown.js';

function timeline() {
  const specs = [
    { speaker: 'developer', wait: 400, think: 0, prepare: 0, type: 1200, hold: 500 },
    { speaker: 'delegate', wait: 0, think: 2000, prepare: 1000, type: 4000, hold: 800 },
  ];
  let cursor = 0;
  const events = specs.map((s, index) => {
    const start = cursor;
    const think_start = start + s.wait;
    const prepare_start = think_start + s.think;
    const type_start = prepare_start + s.prepare;
    const complete_at = type_start + s.type;
    const end = complete_at + s.hold;
    cursor = end;
    return { index, kind: 'message', speaker: s.speaker, narrative: { tokens_per_sec: 1.6 }, timing: { ...s, start, think_start, prepare_start, type_start, complete_at, end }, state: { n: index + 1 } };
  });
  return { events, speakers: [{ id: 'developer', role: 'developer' }, { id: 'delegate', role: 'delegate' }], initial_state: { n: 0 } };
}

test('composeDraftAt replays type, pause, backspace and erase; final text only at the end', () => {
  const compose = { steps: [
    { op: 'type', text: 'just fix it', ms: 500 },
    { op: 'pause', ms: 300 },
    { op: 'erase', ms: 200 },
    { op: 'type', text: 'Please fix.', ms: 500 },
  ] };
  assert.equal(composeDraftAt(compose, 0).draft, '');
  const mid = composeDraftAt(compose, 500);
  assert.equal(mid.draft, 'just fix it');
  assert.equal(mid.op, 'pause');
  assert.equal(composeDraftAt(compose, 950).draft, '', 'erase completes halfway through');
  assert.equal(composeDraftAt(compose, 950).erasing, true);
  const typing = composeDraftAt(compose, 1200);
  assert.ok(typing.draft.length > 0 && typing.draft.length < 'Please fix.'.length);
  assert.ok('Please fix.'.startsWith(typing.draft));
  const done = composeDraftAt(compose, 5000);
  assert.deepEqual(done, { draft: 'Please fix.', step: 4, op: null, erasing: false, done: true });
});

test('composeDraftAt backspaces the typo before retyping', () => {
  const compose = { steps: [
    { op: 'type', text: 'What is the blcoker', ms: 400 },
    { op: 'pause', ms: 100 },
    { op: 'backspace', count: 7, ms: 140 },
    { op: 'type', text: 'blocker?', ms: 200 },
  ] };
  assert.equal(composeDraftAt(compose, 400).draft, 'What is the blcoker');
  assert.equal(composeDraftAt(compose, 570).draft, 'What is the blco'); // ~half the backspaces
  assert.equal(composeDraftAt(compose, 640).draft, 'What is the ');
  assert.equal(composeDraftAt(compose, 840).draft, 'What is the blocker?');
});

test('scaleEvents applies human/ai/thinking/first_token/dramatic multipliers and keeps contiguity', () => {
  const tl = timeline();
  const speakers = Object.fromEntries(tl.speakers.map((s) => [s.id, s]));
  const scaled = scaleEvents(tl.events, speakers, { ...DEFAULT_DIRECTOR, human: 2, ai: 0.5, thinking: 0.25, first_token: 0, dramatic: 3 });
  const [dev, ai] = scaled;
  assert.equal(dev.timing.wait, 800);
  assert.equal(dev.timing.type, 2400);
  assert.equal(dev.timing.hold, 1500);
  assert.equal(ai.timing.think, 500);
  assert.equal(ai.timing.prepare, 0);
  assert.equal(ai.timing.type, 2000);
  assert.equal(ai.timing.start, dev.timing.end);
  assert.deepEqual(ai.narrative, { tokens_per_sec: 1.6 }, 'fictional telemetry is untouched');
  assert.strictEqual(scaleEvents(tl.events, speakers, DEFAULT_DIRECTOR), tl.events, 'identity when all multipliers are 1');
});

test('engine.setDirector keeps the current event and phase fraction', () => {
  const engine = new PlaybackEngine(timeline());
  engine.play();
  const t = engine.events[1].timing;
  engine.seekMs(t.type_start + t.type * 0.25);
  const before = engine.project();
  engine.setDirector({ ai: 0.5, thinking: 1.5 });
  const after = engine.project();
  assert.equal(after.eventIndex, 1);
  assert.equal(after.phase, TYPING);
  assert.ok(Math.abs(after.typeProgress - before.typeProgress) < 1e-9);
  assert.ok(engine.duration !== new PlaybackEngine(timeline()).duration);
  engine.seekMs(engine.duration);
  engine.setDirector({ dramatic: 2 });
  assert.equal(engine.status, 'complete', 'the end of the story maps to the new end');
  assert.equal(engine.position, engine.duration);
});

test('markdown renders strikethrough and keeps code spans intact', () => {
  assert.equal(renderInline('~~General-purpose code generator~~'), '<del>General-purpose code generator</del>');
  const html = renderMarkdown('**Migration status:** `RENAME/REPURPOSE IN PROGRESS`\n**Original purpose:** ~~Code; SQL~~');
  assert.ok(html.includes('<code>RENAME/REPURPOSE IN PROGRESS</code>'));
  assert.ok(html.includes('<del>Code; SQL</del>'));
});
