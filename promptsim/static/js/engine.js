// Playback engine: a single virtual clock projected onto the compiled timeline.
// Mirrors promptsim/playback.py exactly. No DOM access; testable under Node.

export const IDLE = 'idle';
export const PLAYING = 'playing';
export const PAUSED = 'paused';
export const COMPLETE = 'complete';

export const WAIT = 'wait';
export const THINK = 'think';
export const PREPARE = 'prepare';
export const TYPING = 'typing';
export const HOLD = 'hold';

export const SPEEDS = [0.5, 1, 1.5, 2, 4];

// Director's Mode (CAD-12): independent multipliers for the human, AI and dramatic clocks.
export const DEFAULT_DIRECTOR = { human: 1, ai: 1, first_token: 1, thinking: 1, dramatic: 1 };

export function scaleEvents(events, speakers, director) {
  const d = { ...DEFAULT_DIRECTOR, ...(director || {}) };
  if (Object.values(d).every((v) => Math.abs(v - 1) < 1e-9)) return events;
  let cursor = 0;
  return events.map((event) => {
    const t = event.timing;
    const role = speakers && speakers[event.speaker] ? speakers[event.speaker].role : null;
    const human = role === 'developer';
    const wait = t.wait * (human ? d.human : d.dramatic);
    const think = t.think * d.thinking;
    const prepare = t.prepare * d.first_token;
    const type = t.type * (human ? d.human : d.ai);
    const hold = t.hold * d.dramatic;
    const start = cursor;
    const think_start = start + wait;
    const prepare_start = think_start + think;
    const type_start = prepare_start + prepare;
    const complete_at = type_start + type;
    const end = complete_at + hold;
    cursor = end;
    return { ...event, timing: { ...t, wait, think, prepare, type, hold, start, think_start, prepare_start, type_start, complete_at, end, duration: end - start } };
  });
}

function fraction(p, start, end) {
  if (end <= start) return 1;
  return Math.max(0, Math.min(1, (p - start) / (end - start)));
}

export class PlaybackEngine {
  constructor(timeline, speed = 1, director = null) {
    this.sourceEvents = timeline.events || [];
    this.speakers = Object.fromEntries((timeline.speakers || []).map((s) => [s.id, s]));
    this.initialState = timeline.initial_state || {};
    this.director = { ...DEFAULT_DIRECTOR, ...(director || {}) };
    this.position = 0;
    this.speed = speed;
    this.status = IDLE;
    this.rebuild();
  }

  rebuild() {
    this.events = scaleEvents(this.sourceEvents, this.speakers, this.director);
    this.starts = this.events.map((e) => e.timing.start);
    this.duration = this.events.length ? this.events[this.events.length - 1].timing.end : 0;
  }

  setDirector(multipliers) {
    const projection = this.project();
    for (const [key, value] of Object.entries(multipliers || {})) {
      if (key in DEFAULT_DIRECTOR && value > 0) this.director[key] = Number(value);
    }
    this.rebuild();
    if (projection.eventIndex === null) return;
    const t = this.events[projection.eventIndex].timing;
    const bounds = { [WAIT]: [t.start, t.think_start], [THINK]: [t.think_start, t.prepare_start], [PREPARE]: [t.prepare_start, t.type_start], [TYPING]: [t.type_start, t.complete_at], [HOLD]: [t.complete_at, t.end] };
    const [lo, hi] = bounds[projection.phase || HOLD];
    this.position = lo + (hi - lo) * projection.phaseProgress;
    if (this.status === COMPLETE && this.position < this.duration) this.status = PAUSED;
  }

  play() {
    if (this.status === COMPLETE) this.position = 0;
    this.status = PLAYING;
  }

  pause() {
    if (this.status === PLAYING) this.status = PAUSED;
  }

  resume() {
    if (this.status === PAUSED) this.status = PLAYING;
  }

  toggle() {
    if (this.status === PLAYING) this.pause();
    else this.play();
  }

  restart() {
    this.position = 0;
    this.status = PLAYING;
  }

  stop() {
    this.position = 0;
    this.status = IDLE;
  }

  setSpeed(speed) {
    if (!(speed > 0)) throw new Error('speed must be positive');
    this.speed = speed;
  }

  advance(realMs) {
    if (this.status !== PLAYING || !(realMs > 0)) return;
    this.seekMs(this.position + realMs * this.speed);
  }

  seekMs(position) {
    this.position = Math.max(0, Math.min(position, this.duration));
    if (this.position >= this.duration && this.events.length) this.status = COMPLETE;
    else if (this.status === COMPLETE) this.status = PAUSED;
  }

  seekEvent(index) {
    if (!this.events.length) return;
    const i = Math.max(0, Math.min(index, this.events.length - 1));
    this.seekMs(this.events[i].timing.start);
  }

  skipDelay() {
    const p = this.project();
    if (p.eventIndex === null) return;
    const t = this.events[p.eventIndex].timing;
    if (p.phase === WAIT || p.phase === THINK || p.phase === PREPARE) this.seekMs(t.type_start);
    else if (p.phase === TYPING) this.seekMs(t.complete_at);
    else this.seekMs(t.end);
  }

  nextEvent() {
    const p = this.project();
    if (p.eventIndex === null) return;
    if (p.eventIndex + 1 < this.events.length) this.seekMs(this.events[p.eventIndex + 1].timing.start);
    else this.seekMs(this.duration);
  }

  previousEvent() {
    const p = this.project();
    if (p.eventIndex === null) return;
    const i = p.eventIndex;
    const t = this.events[i].timing;
    if (this.position > t.start && this.position < t.complete_at && i > 0) this.seekMs(t.start);
    else this.seekMs(this.events[Math.max(0, i - 1)].timing.start);
  }

  eventIndexAt(position) {
    if (!this.events.length) return null;
    if (position >= this.duration) return this.events.length - 1;
    // bisect_right on starts
    let lo = 0;
    let hi = this.starts.length;
    while (lo < hi) {
      const mid = (lo + hi) >> 1;
      if (this.starts[mid] <= position) lo = mid + 1;
      else hi = mid;
    }
    return Math.max(0, lo - 1);
  }

  project() {
    const index = this.eventIndexAt(this.position);
    if (index === null) {
      return { status: this.status, position: this.position, speed: this.speed, eventIndex: null, phase: null, phaseProgress: 0, typeProgress: 0, completedCount: 0, state: this.initialState };
    }
    const t = this.events[index].timing;
    const p = this.position;
    let phase;
    let progress;
    let typeProgress;
    if (p >= this.duration) {
      phase = HOLD; progress = 1; typeProgress = 1;
    } else if (p < t.think_start) {
      phase = WAIT; progress = fraction(p, t.start, t.think_start); typeProgress = 0;
    } else if (p < t.prepare_start) {
      phase = THINK; progress = fraction(p, t.think_start, t.prepare_start); typeProgress = 0;
    } else if (p < t.type_start) {
      phase = PREPARE; progress = fraction(p, t.prepare_start, t.type_start); typeProgress = 0;
    } else if (p < t.complete_at) {
      typeProgress = fraction(p, t.type_start, t.complete_at); phase = TYPING; progress = typeProgress;
    } else {
      phase = HOLD; progress = fraction(p, t.complete_at, t.end); typeProgress = 1;
    }
    const completedCount = phase === HOLD ? index + 1 : index;
    const state = completedCount > 0 ? this.events[completedCount - 1].state : this.initialState;
    return { status: this.status, position: p, speed: this.speed, eventIndex: index, phase, phaseProgress: progress, typeProgress, completedCount, state };
  }
}
