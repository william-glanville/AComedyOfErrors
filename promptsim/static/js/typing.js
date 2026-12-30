// Typing schedule: maps elapsed typing time to the number of visible characters.
// Deterministic per message (seeded), punctuation-aware, and normalised so the
// whole message always completes exactly at the server-defined typing duration.

export function mulberry32(seed) {
  let a = seed >>> 0;
  return function next() {
    a = (a + 0x6d2b79f5) >>> 0;
    let t = a;
    t = Math.imul(t ^ (t >>> 15), t | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

export function hashSeed(text) {
  let h = 2166136261;
  for (let i = 0; i < text.length; i += 1) {
    h ^= text.charCodeAt(i);
    h = Math.imul(h, 16777619);
  }
  return h >>> 0;
}

// Relative delay *before* revealing character i, based on the previous character.
function weightFor(prev, ch, rand, shout) {
  let w = 0.65 + rand() * 0.8;
  if (prev === ',' || prev === ';' || prev === ':') w += 2.5;
  else if (prev === '.' || prev === '!' || prev === '?') w += 5;
  else if (prev === '\n') w += 9;
  else if (prev === ' ' && rand() < 0.08) w += 1.5; // occasional hesitation between words
  if (shout) w *= 0.7;
  if (ch === '\n') w = 0.2;
  return w;
}

/**
 * Build cumulative reveal times (ms) for each character of `text`.
 * Returns a Float64Array `times` where times[i] is the time at which
 * character i becomes visible; times[length-1] === totalMs.
 */
export function buildSchedule(text, totalMs, seed = 1, options = {}) {
  const n = text.length;
  const times = new Float64Array(Math.max(n, 1));
  if (n === 0) {
    times[0] = 0;
    return times;
  }
  const rand = mulberry32(seed);
  const shout = Boolean(options.shout);
  let acc = 0;
  let prev = '';
  for (let i = 0; i < n; i += 1) {
    const ch = text[i];
    acc += weightFor(prev, ch, rand, shout);
    times[i] = acc;
    prev = ch;
  }
  const scale = acc > 0 ? totalMs / acc : 0;
  for (let i = 0; i < n; i += 1) times[i] *= scale;
  return times;
}

/** Number of characters visible at elapsed `t` ms. */
export function charsAt(times, t, total) {
  const n = total ?? times.length;
  if (n === 0) return 0;
  if (t >= times[n - 1]) return n;
  if (t < times[0]) return 0;
  let lo = 0;
  let hi = n;
  while (lo < hi) {
    const mid = (lo + hi) >> 1;
    if (times[mid] <= t) lo = mid + 1;
    else hi = mid;
  }
  return lo;
}

/**
 * Project a human composition sequence (CAD-06/07) onto elapsed typing time.
 * Steps carry their own `ms` (assigned by the server). Within a "type" step the
 * characters follow a seeded punctuation-aware schedule; backspaces are linear.
 * Mirrors promptsim/playback.py:draft_at (which uses linear typing).
 */
export function composeDraftAt(compose, elapsedMs, seed = 1) {
  const steps = (compose && compose.steps) || [];
  let draft = '';
  let cursor = 0;
  for (let i = 0; i < steps.length; i += 1) {
    const step = steps[i];
    const ms = Number(step.ms || 0);
    if (elapsedMs >= cursor + ms) {
      if (step.op === 'type') draft += step.text || '';
      else if (step.op === 'backspace') draft = draft.slice(0, Math.max(0, draft.length - (step.count || 0)));
      else if (step.op === 'erase') draft = '';
      cursor += ms;
      continue;
    }
    const local = elapsedMs - cursor;
    if (step.op === 'type') {
      const text = step.text || '';
      if (!step._schedule) step._schedule = buildSchedule(text, ms || 1, seed + i, { shout: /^[^a-z]*$/.test(text) && text.length > 6 });
      draft += text.slice(0, charsAt(step._schedule, local, text.length));
    } else if (step.op === 'backspace') {
      const fraction = ms > 0 ? Math.max(0, Math.min(1, local / ms)) : 1;
      draft = draft.slice(0, Math.max(0, draft.length - Math.floor((step.count || 0) * fraction)));
    } else if (step.op === 'erase') {
      const fraction = ms > 0 ? local / ms : 1;
      draft = fraction >= 0.5 ? '' : draft;
    }
    return { draft, step: i, op: step.op, erasing: step.op === 'backspace' || step.op === 'erase', done: false };
  }
  return { draft, step: steps.length, op: null, erasing: false, done: true };
}
