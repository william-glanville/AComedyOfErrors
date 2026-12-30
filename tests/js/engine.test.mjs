import test from 'node:test';
import assert from 'node:assert/strict';
import { PlaybackEngine, IDLE, PLAYING, PAUSED, COMPLETE, WAIT, THINK, PREPARE, TYPING, HOLD } from '../../promptsim/static/js/engine.js';

function makeTimeline() {
  // Three events: a section (hold only), an agent message with all phases, a notice.
  const specs = [
    { wait: 200, think: 0, prepare: 0, type: 0, hold: 1000 },
    { wait: 500, think: 2000, prepare: 500, type: 3000, hold: 1000 },
    { wait: 300, think: 0, prepare: 0, type: 0, hold: 2000 },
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
    return { index, kind: 'message', timing: { ...s, start, think_start, prepare_start, type_start, complete_at, end }, state: { n: index + 1 } };
  });
  return { events, initial_state: { n: 0 } };
}

test('initial projection and status transitions', () => {
  const engine = new PlaybackEngine(makeTimeline());
  assert.equal(engine.status, IDLE);
  assert.deepEqual(engine.project().state, { n: 0 });
  engine.play();
  assert.equal(engine.status, PLAYING);
  engine.pause();
  assert.equal(engine.status, PAUSED);
  engine.advance(5000);
  assert.equal(engine.position, 0, 'paused clock must not move');
  engine.resume();
  engine.advance(250);
  assert.equal(engine.position, 250);
});

test('speed scales the clock', () => {
  const engine = new PlaybackEngine(makeTimeline(), 2);
  engine.play();
  engine.advance(1000);
  assert.equal(engine.position, 2000);
  engine.setSpeed(0.5);
  engine.advance(1000);
  assert.equal(engine.position, 2500);
  assert.throws(() => engine.setSpeed(0));
});

test('phases are projected from the clock', () => {
  const tl = makeTimeline();
  const engine = new PlaybackEngine(tl);
  const t = tl.events[1].timing;
  const cases = [
    [t.start, WAIT], [t.think_start, THINK], [t.prepare_start, PREPARE], [t.type_start, TYPING], [t.type_start + 1500, TYPING], [t.complete_at, HOLD],
  ];
  for (const [pos, phase] of cases) {
    engine.seekMs(pos);
    const p = engine.project();
    assert.equal(p.eventIndex, 1, `index at ${pos}`);
    assert.equal(p.phase, phase, `phase at ${pos}`);
  }
  engine.seekMs(t.type_start + 1500);
  assert.ok(Math.abs(engine.project().typeProgress - 0.5) < 1e-9);
  assert.equal(engine.project().completedCount, 1);
  assert.deepEqual(engine.project().state, { n: 1 });
  engine.seekMs(t.complete_at);
  assert.equal(engine.project().completedCount, 2);
  assert.deepEqual(engine.project().state, { n: 2 });
});

test('skip, next and previous move the clock to phase boundaries', () => {
  const tl = makeTimeline();
  const engine = new PlaybackEngine(tl);
  const t = tl.events[1].timing;
  engine.play();
  engine.seekMs(t.think_start + 10);
  engine.skipDelay();
  assert.equal(engine.position, t.type_start);
  engine.skipDelay();
  assert.equal(engine.position, t.complete_at);
  engine.skipDelay();
  assert.equal(engine.position, t.end);
  engine.previousEvent();
  assert.equal(engine.position, t.start);
  engine.seekMs(t.type_start + 5);
  engine.previousEvent();
  assert.equal(engine.position, t.start, 'from mid-message, previous returns to its start');
  engine.previousEvent();
  assert.equal(engine.position, 0);
  engine.nextEvent();
  assert.equal(engine.position, tl.events[1].timing.start);
  engine.nextEvent();
  engine.nextEvent();
  assert.equal(engine.status, COMPLETE);
  assert.equal(engine.position, engine.duration);
});

test('completion does not auto-restart; restart resets', () => {
  const engine = new PlaybackEngine(makeTimeline());
  engine.play();
  engine.advance(1e6);
  assert.equal(engine.status, COMPLETE);
  assert.equal(engine.project().completedCount, 3);
  engine.advance(1e6);
  assert.equal(engine.position, engine.duration);
  engine.restart();
  assert.equal(engine.status, PLAYING);
  assert.equal(engine.position, 0);
  assert.deepEqual(engine.project().state, { n: 0 });
  engine.stop();
  assert.equal(engine.status, IDLE);
});

test('empty timeline is safe', () => {
  const engine = new PlaybackEngine({ events: [] });
  engine.play();
  engine.advance(1000);
  const p = engine.project();
  assert.equal(p.eventIndex, null);
  assert.equal(p.completedCount, 0);
  engine.skipDelay();
  engine.nextEvent();
  engine.previousEvent();
});
