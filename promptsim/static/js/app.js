// Application controller: library, playback loop, rendering, diagnostics,
// Director's Mode, compose area, model-card reveal and the Prepare Story workflow.

import { PlaybackEngine, DEFAULT_DIRECTOR, PLAYING, PAUSED, COMPLETE, IDLE, HOLD, THINK, PREPARE, TYPING, WAIT } from './engine.js';
import { buildEventNode, shortTime, formatNumber, renderModelCardFields } from './render.js';
import { composeDraftAt, hashSeed } from './typing.js';

const $ = (id) => document.getElementById(id);

const ui = {
  storyList: $('story-list'),
  stagedList: $('staged-list'),
  stagedWrap: $('staged-list-wrap'),
  libraryEmpty: $('library-empty'),
  libraryDir: $('library-dir'),
  playFromBeginning: $('play-from-beginning'),
  conversation: $('conversation'),
  conversationWrap: $('main'),
  emptyState: $('empty-state'),
  indicator: $('indicator'),
  indicatorLabel: $('indicator-label'),
  indicatorMeta: $('indicator-meta'),
  compose: $('compose'),
  composeDraft: $('compose-draft'),
  composeMeta: $('compose-meta'),
  jumpLatest: $('jump-latest'),
  btnPlay: $('btn-play'),
  btnRestart: $('btn-restart'),
  btnSkip: $('btn-skip'),
  btnPrev: $('btn-prev'),
  btnNext: $('btn-next'),
  scrubber: $('scrubber'),
  scrubLabel: $('scrub-label'),
  speed: $('speed'),
  reducedMotion: $('reduced-motion'),
  plainSquire: $('plain-squire'),
  toggleLibrary: $('toggle-library'),
  toggleDiagnostics: $('toggle-diagnostics'),
  toggleDirector: $('toggle-director'),
  toggleTheme: $('toggle-theme'),
  director: $('director'),
  overlay: $('model-card-overlay'),
  overlayBody: $('mc-overlay-body'),
  overlayTitle: $('mc-overlay-title'),
};

const app = {
  stories: [],
  staged: [],
  storyId: null,
  stagedPreview: false,
  timeline: null,
  speakers: {},
  engine: null,
  nodes: new Map(),
  rafId: null,
  lastFrame: 0,
  lastProjection: null,
  lastState: null,
  reducedMotion: false,
  firstSectionSeen: false,
  director: { ...DEFAULT_DIRECTOR },
  modelCardDismissed: null, // event index of a card the viewer dismissed
  modelCardOverlayRows: null,
};

// ---------------------------------------------------------------------------
// Boot
// ---------------------------------------------------------------------------

async function init() {
  initPreferences();
  wireControls();
  wireDirector();
  wirePrepare();
  await loadLibrary();
  const params = new URLSearchParams(location.search);
  const staged = params.get('staged');
  const wanted = params.get('story');
  if (staged && app.staged.some((s) => s.id === staged)) await selectStory(staged, true);
  else if (wanted && app.stories.some((s) => s.id === wanted && s.valid)) await selectStory(wanted);
}

function initPreferences() {
  const theme = localStorage.getItem('promptsim.theme') || 'dark';
  applyTheme(theme);
  const prefersReduced = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  const stored = localStorage.getItem('promptsim.reducedMotion');
  app.reducedMotion = stored === null ? prefersReduced : stored === 'true';
  ui.reducedMotion.checked = app.reducedMotion;
  document.body.classList.toggle('reduced-motion', app.reducedMotion);
  const plain = localStorage.getItem('promptsim.plainSquire') === 'true';
  ui.plainSquire.checked = plain;
  document.body.classList.toggle('plain-squire', plain);
  const lib = localStorage.getItem('promptsim.library');
  const diag = localStorage.getItem('promptsim.diagnostics');
  if (lib === 'collapsed') setPanel('library', false);
  if (diag === 'collapsed') setPanel('diagnostics', false);
  try {
    const director = JSON.parse(localStorage.getItem('promptsim.director') || 'null');
    if (director && typeof director === 'object') app.director = { ...DEFAULT_DIRECTOR, ...director };
  } catch (error) { /* ignore corrupt preference */ }
}

function applyTheme(theme) {
  document.documentElement.dataset.theme = theme;
  const light = theme === 'light';
  ui.toggleTheme.setAttribute('aria-pressed', String(light));
  ui.toggleTheme.textContent = light ? 'Dark theme' : 'Light theme';
  ui.toggleTheme.title = light ? 'Switch to dark theme' : 'Switch to light theme';
  localStorage.setItem('promptsim.theme', theme);
}

function setPanel(name, open) {
  document.body.classList.toggle(`${name}-collapsed`, !open);
  const button = name === 'library' ? ui.toggleLibrary : ui.toggleDiagnostics;
  button.setAttribute('aria-expanded', String(open));
  localStorage.setItem(`promptsim.${name}`, open ? 'open' : 'collapsed');
}

// ---------------------------------------------------------------------------
// Library
// ---------------------------------------------------------------------------

async function loadLibrary() {
  try {
    const response = await fetch('/api/stories');
    const data = await response.json();
    app.stories = data.stories || [];
    ui.libraryDir.textContent = data.content_dir ? data.content_dir.split(/[\\/]/).slice(-1)[0] + '/' : '';
  } catch (error) {
    app.stories = [];
    ui.libraryEmpty.textContent = `Could not load the story library (${error.message}).`;
  }
  try {
    const response = await fetch('/api/staging');
    app.staged = (await response.json()).staged || [];
  } catch (error) {
    app.staged = [];
  }
  renderLibrary();
}

function formatDuration(ms) {
  const totalSeconds = Math.round(ms / 1000);
  const minutes = Math.floor(totalSeconds / 60);
  const seconds = totalSeconds % 60;
  return minutes ? `~${minutes} min ${seconds ? `${seconds}s` : ''}`.trim() : `~${seconds}s`;
}

function renderLibrary() {
  ui.storyList.innerHTML = '';
  ui.libraryEmpty.hidden = app.stories.length > 0;
  for (const story of app.stories) {
    const li = document.createElement('li');
    li.className = `story-item${story.valid ? '' : ' invalid'}`;
    li.setAttribute('role', 'option');
    li.setAttribute('aria-selected', String(story.id === app.storyId && !app.stagedPreview));
    li.tabIndex = story.valid ? 0 : -1;
    li.dataset.id = story.id;
    const errors = story.problems.filter((p) => p.level === 'error');
    const warnings = story.problems.filter((p) => p.level === 'warning');
    li.innerHTML = `
      <div class="story-title">${escape(story.title)}</div>
      <div class="story-meta sub">
        ${story.revision ? `<span>Rev ${escape(story.revision)}</span>` : ''}
        <span>${story.valid ? formatDuration(story.duration_ms) : 'invalid'}</span>
        ${story.valid ? `<span>${story.event_count} events</span>` : ''}
        ${warnings.length ? `<span title="${escape(warnings.map((w) => w.message).join('\n'))}">${warnings.length} warning${warnings.length > 1 ? 's' : ''}</span>` : ''}
      </div>
      ${story.description ? `<p class="story-desc">${escape(story.description)}</p>` : ''}
      ${errors.length ? `<p class="story-problems">${errors.map((e) => escape(e.message)).join('<br>')}</p>` : ''}`;
    if (story.valid) {
      li.addEventListener('click', () => selectStory(story.id));
      li.addEventListener('keydown', (event) => {
        if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); selectStory(story.id); }
      });
    }
    ui.storyList.appendChild(li);
  }
  ui.stagedList.innerHTML = '';
  ui.stagedWrap.hidden = app.staged.length === 0;
  for (const item of app.staged) {
    const li = document.createElement('li');
    li.className = `story-item${item.valid ? '' : ' invalid'}`;
    li.setAttribute('role', 'option');
    li.setAttribute('aria-selected', String(item.id === app.storyId && app.stagedPreview));
    li.tabIndex = 0;
    li.dataset.id = item.id;
    li.innerHTML = `<div class="story-title">${escape(item.title || item.id)}</div>
      <div class="story-meta sub">${item.revision ? `<span>Rev ${escape(item.revision)}</span>` : ''}<span>${escape(item.preset || '')}</span><span>${item.uncertain} to review</span>${item.errors ? `<span>${item.errors} errors</span>` : ''}</div>`;
    li.addEventListener('click', () => { if (item.valid) selectStory(item.id, true); openPrepare(item.id); });
    ui.stagedList.appendChild(li);
  }
}

function escape(text) {
  return String(text ?? '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
}

// ---------------------------------------------------------------------------
// Story loading
// ---------------------------------------------------------------------------

async function selectStory(storyId, staged = false) {
  stopPlayback();
  app.storyId = storyId;
  app.stagedPreview = staged;
  app.modelCardDismissed = null;
  for (const li of ui.storyList.children) li.setAttribute('aria-selected', String(li.dataset.id === storyId && !staged));
  for (const li of ui.stagedList.children) li.setAttribute('aria-selected', String(li.dataset.id === storyId && staged));
  try {
    const url = staged ? `/api/staging/${encodeURIComponent(storyId)}/timeline` : `/api/stories/${encodeURIComponent(storyId)}`;
    const response = await fetch(url);
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    app.timeline = await response.json();
  } catch (error) {
    app.timeline = null;
    ui.emptyState.innerHTML = `<h2>Story could not be loaded</h2><p>${escape(error.message)}</p>`;
    ui.emptyState.hidden = false;
    return;
  }
  app.speakers = Object.fromEntries(app.timeline.speakers.map((s) => [s.id, s]));
  app.engine = new PlaybackEngine(app.timeline, Number(ui.speed.value), app.director);
  const story = app.timeline.story;
  $('hdr-project').textContent = story.project || '—';
  $('hdr-story').textContent = `${story.title}${story.revision ? ` · Rev ${story.revision}` : ''}${staged ? ' · STAGED PREVIEW' : ''}`;
  document.title = `${story.title} — The Prompt That Ate the Project`;
  ui.emptyState.hidden = true;
  ui.scrubber.max = String(app.engine.duration);
  ui.scrubber.value = '0';
  setControlsEnabled(true);
  const url = new URL(location.href);
  url.searchParams.delete('story');
  url.searchParams.delete('staged');
  url.searchParams.set(staged ? 'staged' : 'story', storyId);
  history.replaceState(null, '', url);
  resetConversation();
  renderFrame(app.engine.project(), true);
}

function setControlsEnabled(enabled) {
  for (const control of [ui.playFromBeginning, ui.btnPlay, ui.btnRestart, ui.btnSkip, ui.btnPrev, ui.btnNext, ui.scrubber, ui.speed]) control.disabled = !enabled;
}

function stopPlayback() {
  if (app.rafId) cancelAnimationFrame(app.rafId);
  app.rafId = null;
  if (app.engine) app.engine.stop();
  resetConversation();
  app.lastProjection = null;
  app.lastState = null;
}

function resetConversation() {
  app.nodes.clear();
  ui.conversation.innerHTML = '';
  ui.indicator.hidden = true;
  ui.compose.hidden = true;
  ui.overlay.hidden = true;
  app.firstSectionSeen = false;
}

// ---------------------------------------------------------------------------
// Playback loop
// ---------------------------------------------------------------------------

function startLoop() {
  if (app.rafId) return;
  app.lastFrame = performance.now();
  const step = (now) => {
    app.rafId = null;
    if (!app.engine) return;
    const dt = Math.min(250, now - app.lastFrame);
    app.lastFrame = now;
    app.engine.advance(dt);
    renderFrame(app.engine.project());
    if (app.engine.status === PLAYING) app.rafId = requestAnimationFrame(step);
  };
  app.rafId = requestAnimationFrame(step);
}

function afterControl() {
  if (!app.engine) return;
  renderFrame(app.engine.project());
  if (app.engine.status === PLAYING) startLoop();
}

function playFromBeginning() {
  if (!app.engine) return;
  resetConversation();
  app.lastProjection = null;
  app.modelCardDismissed = null;
  app.engine.restart();
  afterControl();
}

// ---------------------------------------------------------------------------
// Frame rendering: projection -> DOM
// ---------------------------------------------------------------------------

function wrapScrolls() {
  const wrap = ui.conversationWrap;
  return wrap.scrollHeight > wrap.clientHeight + 2;
}

function nearBottom() {
  if (wrapScrolls()) {
    const wrap = ui.conversationWrap;
    return wrap.scrollHeight - wrap.scrollTop - wrap.clientHeight < 120;
  }
  // Narrow layout: the page itself scrolls.
  return ui.conversationWrap.getBoundingClientRect().bottom - window.innerHeight < 160;
}

function scrollToLatest() {
  if (wrapScrolls()) ui.conversationWrap.scrollTop = ui.conversationWrap.scrollHeight;
  else window.scrollTo(0, Math.max(0, ui.conversationWrap.getBoundingClientRect().bottom + window.scrollY - window.innerHeight + 70));
}

function ensureNode(index, previousState) {
  let node = app.nodes.get(index);
  if (node) return node;
  const event = app.engine.events[index];
  const ctx = { speakers: app.speakers, previousState, reducedMotion: app.reducedMotion, firstSection: event.kind === 'section' && !app.firstSectionSeen };
  if (event.kind === 'section') app.firstSectionSeen = true;
  node = buildEventNode(event, ctx);
  if (!node) return null;
  let inserted = false;
  for (const child of ui.conversation.children) {
    if (Number(child.dataset.index ?? child.firstElementChild?.dataset.index ?? -1) > index) {
      ui.conversation.insertBefore(node.el, child);
      inserted = true;
      break;
    }
  }
  if (!inserted) ui.conversation.appendChild(node.el);
  if (!node.el.dataset.index) node.el.dataset.index = String(index);
  app.nodes.set(index, node);
  return node;
}

function removeNode(index) {
  const node = app.nodes.get(index);
  if (!node) return;
  node.el.remove();
  app.nodes.delete(index);
}

function stateBefore(index) {
  return index > 0 ? app.engine.events[index - 1].state : app.timeline.initial_state;
}

function formatSeconds(seconds) {
  if (!(seconds >= 0)) return '—';
  if (seconds < 60) return `${seconds.toFixed(seconds < 10 ? 1 : 0)} s`;
  const m = Math.floor(seconds / 60);
  const s = Math.round(seconds % 60);
  return `${m}m ${String(s).padStart(2, '0')}s`;
}

function renderFrame(projection, force = false) {
  if (!app.engine || !app.timeline) return;
  const events = app.engine.events;
  const last = app.lastProjection;
  const stickToBottom = nearBottom();
  const jumped = force || !last || Math.abs(projection.position - last.position) > 1500 || projection.completedCount < last.completedCount;

  // 1. Completed events must exist and be fully revealed.
  for (let i = 0; i < projection.completedCount; i += 1) {
    const existing = app.nodes.get(i);
    const node = existing || ensureNode(i, stateBefore(i));
    if (!node || node.done) continue;
    const natural = Boolean(existing) && last && last.eventIndex === i && (last.phase === TYPING || last.phase === HOLD || last.phase === THINK);
    node.complete(!natural || jumped);
    node.done = true;
  }
  // 2. Nothing beyond the current event may remain (seeking backwards).
  for (const index of Array.from(app.nodes.keys())) {
    if (index >= projection.completedCount && index !== projection.eventIndex) removeNode(index);
  }

  // 3. Current in-progress event (nothing is shown while idle at the start).
  const index = projection.status === IDLE && projection.position === 0 ? null : projection.eventIndex;
  let activityText = 'Idle';
  let indicatorEvent = null;
  let indicatorMeta = '';
  let composeState = null;
  if (index !== null && projection.phase !== HOLD) {
    const event = events[index];
    const timing = event.timing;
    const speaker = app.speakers[event.speaker];
    const isDeveloper = speaker && speaker.role === 'developer';
    if (event.kind === 'activity') {
      const node = ensureNode(index, stateBefore(index));
      if (node) node.setPhase(projection.phase, projection.phaseProgress, 0);
      activityText = event.activity ? event.activity.label : 'Working...';
    } else if (event.kind === 'model_card') {
      if (projection.phase === THINK) {
        removeNode(index);
        indicatorEvent = { ...event, speaker: 'primary' };
        indicatorMeta = thinkMeta(event, projection);
        activityText = event.activity ? event.activity.label : 'Retrieving model provenance...';
      } else {
        const node = ensureNode(index, stateBefore(index));
        if (node) node.setPhase(projection.phase, projection.phaseProgress, projection.position - timing.type_start);
        activityText = 'Model card retrieved';
      }
    } else if (isDeveloper && event.kind === 'message' && (projection.phase === TYPING || (projection.phase === WAIT && event.payload && event.payload.idle_ms))) {
      // Human composition: the draft lives in the compose area, never in the transcript.
      removeNode(index);
      if (projection.phase === TYPING) {
        composeState = composeDraftAt(event.payload.compose, projection.position - timing.type_start, hashSeed(event.id));
        activityText = composeState.erasing ? 'Developer is correcting the draft' : 'Developer is typing';
      } else {
        const idleStart = timing.think_start - (event.payload.idle_ms || 0) * app.director.human;
        composeState = projection.position >= idleStart ? { draft: '', idle: true, erasing: false } : null;
        activityText = composeState ? 'Developer is thinking' : 'Waiting for developer';
      }
    } else if (projection.phase === THINK) {
      removeNode(index);
      indicatorEvent = event;
      indicatorMeta = thinkMeta(event, projection);
      activityText = event.activity ? event.activity.label : `${speaker ? speaker.name : 'Agent'} is working...`;
    } else if (projection.phase === PREPARE || projection.phase === TYPING) {
      const node = ensureNode(index, stateBefore(index));
      if (node) node.setPhase(projection.phase, projection.phaseProgress, projection.position - timing.type_start);
      if (isDeveloper) activityText = 'Developer is typing';
      else if (speaker && speaker.role !== 'system' && speaker.role !== 'narrator') activityText = streamingText(event, speaker, projection);
      else if (speaker && speaker.role === 'narrator') activityText = 'Narration';
      else activityText = 'Platform notice';
    } else {
      removeNode(index);
      activityText = isDeveloper ? 'Waiting for developer' : 'Idle';
    }
  } else if (projection.status === COMPLETE) {
    activityText = 'Session ended';
  }

  updateIndicator(indicatorEvent, indicatorMeta);
  updateCompose(composeState, index !== null ? events[index] : null);

  // 4. Diagnostics and chrome.
  if (projection.state !== app.lastState || force) {
    app.lastState = projection.state;
    updateDiagnostics(projection.state);
  }
  updateModelCardOverlay(projection);
  $('hdr-activity').textContent = activityText;
  updateStatus(projection.status);
  ui.scrubber.value = String(Math.round(projection.position));
  ui.scrubLabel.textContent = `${projection.completedCount} / ${events.length} · ${formatClock(projection.position)} / ${formatClock(app.engine.duration)}`;

  if (stickToBottom || jumped) {
    scrollToLatest();
    ui.jumpLatest.hidden = true;
  } else {
    ui.jumpLatest.hidden = false;
  }
  app.lastProjection = projection;
}

// CAD-04: thinking indicator with elapsed (fictional) time.
function thinkMeta(event, projection) {
  const narrative = event.narrative || {};
  const totalS = narrative.think_s || event.timing.think / 1000 / Math.max(app.director.thinking, 0.01);
  const elapsed = totalS * projection.phaseProgress;
  return `thinking ${formatSeconds(elapsed)}${narrative.think_s && narrative.think_s * 1000 > event.timing.think + 50 ? ' (compressed)' : ''}`;
}

// CAD-05: response completion and simulated estimated remaining time.
function streamingText(event, speaker, projection) {
  const n = event.narrative || {};
  if (projection.phase === PREPARE) {
    const ft = n.first_token_s ? `${n.first_token_s.toFixed(1)} s first-token latency` : 'preparing a response';
    return `${speaker.name} · ${ft}`;
  }
  const pct = Math.round(projection.typeProgress * 100);
  if (!n.tokens_per_sec) return `${speaker.name} is responding · ${pct}%`;
  const remaining = (n.generation_s || 0) * (1 - projection.typeProgress);
  return `${speaker.name} · ${n.tokens_per_sec.toFixed(1)} tok/s · ${pct}% · est. ${formatSeconds(remaining)} remaining (simulated)`;
}

function updateIndicator(event, meta) {
  if (!event) { ui.indicator.hidden = true; return; }
  const speaker = app.speakers[event.speaker];
  const avatar = ui.indicator.querySelector('.avatar');
  avatar.dataset.speaker = speaker ? speaker.id : '';
  avatar.textContent = speaker ? ({ developer: 'DEV', primary: 'PA', delegate: 'EC', architect: 'AA', squire: 'CS', platform: 'SYS' }[speaker.id] || speaker.name.slice(0, 2).toUpperCase()) : '';
  const label = event.activity ? event.activity.label : `${speaker ? speaker.name : 'Agent'} is working...`;
  if (ui.indicatorLabel.textContent !== label) ui.indicatorLabel.textContent = label;
  ui.indicatorMeta.textContent = meta || '';
  ui.indicator.className = `indicator depth-${speaker ? speaker.depth || 0 : 0}`;
  ui.indicator.hidden = false;
}

function updateCompose(state, event) {
  if (!state) { ui.compose.hidden = true; return; }
  ui.compose.hidden = false;
  ui.compose.classList.toggle('erasing', Boolean(state.erasing));
  ui.compose.classList.toggle('idle', Boolean(state.idle));
  if (ui.composeDraft.textContent !== state.draft) ui.composeDraft.textContent = state.draft;
  const compose = event && event.payload && event.payload.compose;
  ui.composeMeta.textContent = state.idle ? 'cursor idle' : (compose && compose.cps ? `${Math.round(compose.cps)} chars/s${state.erasing ? ' · correcting' : ''}` : '');
}

function updateStatus(status) {
  const pill = $('hdr-status');
  const labels = { [IDLE]: 'Idle', [PLAYING]: 'Playing', [PAUSED]: 'Paused', [COMPLETE]: 'Complete' };
  pill.textContent = labels[status] || status;
  pill.className = `pill status-${status}`;
  ui.btnPlay.textContent = status === PLAYING ? 'Pause' : (status === PAUSED ? 'Resume' : 'Play');
  ui.btnPlay.title = status === PLAYING ? 'Pause (Space)' : 'Play (Space)';
}

function formatClock(ms) {
  const total = Math.floor(ms / 1000);
  const m = Math.floor(total / 60);
  const s = total % 60;
  return `${m}:${String(s).padStart(2, '0')}`;
}

// ---------------------------------------------------------------------------
// Model card overlay (progressive reveal, seek-safe, dismiss/pin)
// ---------------------------------------------------------------------------

function updateModelCardOverlay(projection) {
  const card = projection.state && projection.state.model_card;
  const index = projection.eventIndex;
  const current = index !== null ? app.engine.events[index] : null;
  const revealing = current && current.kind === 'model_card' && projection.phase !== THINK && projection.phase !== WAIT;
  const open = revealing || (card && card.open);
  if (!card && !revealing) {
    app.modelCardDismissed = null; // seeking before the reveal hides the backstory again
  }
  if (!open || (card && app.modelCardDismissed === card.event_index) || (revealing && app.modelCardDismissed === current.index)) {
    ui.overlay.hidden = true;
    app.modelCardOverlayRows = null;
    return;
  }
  const source = revealing ? current : null;
  const fields = source ? source.payload.fields : card.fields;
  const key = source ? `e${source.index}` : `s${card.event_index}`;
  if (ui.overlay.dataset.key !== key || !app.modelCardOverlayRows) {
    ui.overlay.dataset.key = key;
    ui.overlayTitle.textContent = source ? (source.payload.model || source.title) : (card.model || card.title);
    ui.overlayBody.innerHTML = '';
    ui.overlayBody.appendChild(renderModelCardFields(fields, 0, { reducedMotion: app.reducedMotion }));
    app.modelCardOverlayRows = Array.from(ui.overlayBody.querySelectorAll('.mc-row'));
  }
  let count = fields.length;
  if (source && projection.phase === TYPING && !app.reducedMotion) {
    const elapsed = projection.position - source.timing.type_start;
    const scale = app.director.ai || 1;
    count = fields.filter((f) => elapsed >= (f.reveal_at || 0) * scale).length;
  } else if (source && projection.phase === PREPARE) {
    count = 0;
  }
  app.modelCardOverlayRows.forEach((row, i) => { row.classList.toggle('revealed', i < count); row.classList.toggle('pending', i >= count); });
  ui.overlay.hidden = false;
}

// ---------------------------------------------------------------------------
// Diagnostics
// ---------------------------------------------------------------------------

function describeRemaining(minutes) {
  if (minutes === null || minutes === undefined) return { text: '—', level: 'calm' };
  if (minutes < 0) return { text: 'DEADLINE MISSED', level: 'missed' };
  if (minutes === 0) return { text: 'Due now', level: 'critical' };
  const days = Math.floor(minutes / 1440);
  const hours = Math.floor((minutes % 1440) / 60);
  const mins = minutes % 60;
  let text;
  if (days >= 1) text = `${days} day${days > 1 ? 's' : ''}${hours ? ` ${hours} h` : ''} remaining`;
  else if (hours >= 1) text = `${hours} h ${mins} min remaining`;
  else text = `${mins} min remaining`;
  const level = minutes <= 30 ? 'critical' : (minutes <= 240 ? 'warn' : 'calm');
  return { text, level };
}

function describeElapsed(minutes) {
  if (minutes < 0) return '—';
  const days = Math.floor(minutes / 1440);
  const hours = Math.floor((minutes % 1440) / 60);
  const mins = minutes % 60;
  return `${days}d ${String(hours).padStart(2, '0')}h ${String(mins).padStart(2, '0')}m`;
}

function updateDiagnostics(state) {
  const initial = app.timeline.initial_state;
  const speaker = state.current_agent ? app.speakers[state.current_agent] : null;

  $('hdr-clock').textContent = state.story_time ? state.story_time.label : '—';
  $('hdr-elapsed').textContent = state.story_time ? `Session duration ${describeElapsed(state.story_time.minutes - initial.story_time.minutes)}` : '';
  $('hdr-tokens').textContent = formatNumber(state.tokens_total);
  $('hdr-credits').textContent = formatNumber(state.credits_remaining);
  $('hdr-credits-sub').textContent = `of ${formatNumber(state.credits_limit)} · ${state.credits_pct}% consumed`;
  const remainingPct = state.credits_limit ? (100 * state.credits_remaining) / state.credits_limit : 0;
  const creditBar = $('hdr-credits-bar');
  creditBar.style.width = `${remainingPct}%`;
  creditBar.className = `bar-fill${remainingPct <= 10 ? ' level-critical' : (remainingPct <= 35 ? ' level-warn' : '')}`;
  const deadline = describeRemaining(state.deadline_remaining_minutes);
  $('hdr-deadline-value').textContent = deadline.text;
  $('hdr-deadline').className = `metric metric-deadline deadline-${deadline.level}`;

  $('d-agent').textContent = speaker ? speaker.name : (state.session_status === 'terminated' ? 'None (session terminated)' : '—');
  $('d-task').textContent = state.current_task || '—';
  $('d-stage').textContent = state.current_stage || '—';
  $('d-model').textContent = state.active_model || '—';
  $('d-tokens').textContent = formatNumber(state.tokens_total);
  $('d-tokens-split').textContent = `${formatNumber(state.tokens_premium)} / ${formatNumber(state.tokens_delegate)} / ${formatNumber(state.tokens_free)}`;
  $('d-credits').textContent = `${formatNumber(state.credits_used)} / ${formatNumber(state.credits_limit)}`;
  const consumedBar = $('d-credits-bar');
  consumedBar.style.width = `${state.credits_pct}%`;
  consumedBar.className = `bar-fill${state.credits_pct >= 90 ? ' level-critical' : (state.credits_pct >= 65 ? ' level-warn' : '')}`;
  $('d-credits-pct').textContent = `${state.credits_pct}% consumed`;
  $('d-eta').textContent = state.estimated_completion || '—';
  $('d-acceptance').textContent = `${state.acceptance_passed} / ${state.acceptance_total}`;
  $('d-blockers').textContent = String(state.blockers.length);
  $('d-blockers').parentElement.className = `diag-row${state.blockers.length >= 2 ? ' critical' : (state.blockers.length ? ' alert' : '')}`;
  renderMiniList($('d-blocker-list'), state.blockers);
  $('d-docs').textContent = String(state.documents_generated);
  $('d-compressions').textContent = String(state.context_compressions);
  $('d-files').textContent = String(state.files_modified.length);
  $('d-files').parentElement.className = `diag-row${state.files_modified.length ? ' alert' : ''}`;
  renderMiniList($('d-file-list'), state.files_modified);
  $('d-deliverables').textContent = `${state.deliverables_completed} / ${state.deliverables_total}`;

  const list = $('d-deliverable-list');
  const existing = Array.from(list.children);
  state.deliverables.forEach((d, i) => {
    let li = existing[i];
    if (!li) {
      li = document.createElement('li');
      li.innerHTML = '<span class="name"></span><div class="bar"><div class="bar-fill"></div></div><span class="pct mono"></span>';
      list.appendChild(li);
    }
    li.querySelector('.name').textContent = d.name;
    const fill = li.querySelector('.bar-fill');
    fill.style.width = `${d.progress}%`;
    fill.className = `bar-fill${d.progress >= 98 ? ' level-warn' : ''}`;
    li.querySelector('.pct').textContent = `${d.progress.toFixed(1)}%`;
  });
  for (let i = state.deliverables.length; i < existing.length; i += 1) existing[i].remove();
  const average = state.deliverables.length ? state.deliverables.reduce((acc, d) => acc + d.progress, 0) / state.deliverables.length : 0;
  $('d-delivery-pct').textContent = `avg ${average.toFixed(1)}% reported`;

  const deliveryPct = state.deliverables_total ? Math.round((100 * state.deliverables_completed) / state.deliverables_total) : 0;
  $('s-credits').textContent = `${Math.round(state.credits_pct)}%`;
  $('s-delivery').textContent = `${deliveryPct}%`;
  $('s-credits').parentElement.className = `summary-card${state.credits_pct >= 90 ? ' critical' : (state.credits_pct >= 60 ? ' warn' : '')}`;
  $('s-delivery').parentElement.className = `summary-card${deliveryPct === 0 ? ' zero' : ''}`;

  updateCadence(state);
  updateGit(state.git);
  updatePinnedModelCard(state.model_card);
}

function updateCadence(state) {
  const list = $('d-cadence');
  const entries = Object.entries(state.cadence || {});
  const text = JSON.stringify([entries, state.current_agent]);
  if (list.dataset.text === text) return;
  list.dataset.text = text;
  list.innerHTML = '';
  for (const [id, entry] of entries) {
    const speaker = app.speakers[id];
    if (!speaker) continue;
    const li = document.createElement('li');
    const slow = entry.tokens_per_sec < 6;
    const active = state.current_agent === id;
    li.innerHTML = `<span class="name">${escape(speaker.name)}${entry.cpu_only ? ' <span class="sub">(CPU only)</span>' : ''}</span>
      <span class="rate${slow ? ' slow' : ''}${active ? ' active' : ''}">${Number(entry.tokens_per_sec).toFixed(1)} tok/s</span>
      <span class="detail">first token ${Number(entry.first_token_s || 0).toFixed(1)} s · ${escape(speaker.model || '')}</span>`;
    list.appendChild(li);
  }
}

function updateGit(git) {
  const block = $('d-git-block');
  if (!git || !git.initialised) { block.hidden = true; return; }
  block.hidden = false;
  const badges = $('d-git-badges');
  badges.innerHTML = '';
  if (git.badge) badges.appendChild(badgeEl(git.badge, git.badge_level));
  if (git.release_status) badges.appendChild(badgeEl(git.release_status, /block|fail|unavail/i.test(git.release_status) ? 'error' : 'neutral'));
  if (git.runner) badges.appendChild(badgeEl(`runner: ${git.runner}`, 'neutral'));
  $('g-default').textContent = git.default_branch || '—';
  $('g-head').textContent = git.head || '—';
  $('g-refs').textContent = String(git.refs_changed || 0);
  const branches = $('g-branches');
  branches.innerHTML = '';
  for (const [name, b] of Object.entries(git.branches || {})) {
    const li = document.createElement('li');
    const bad = (b.merge_status && !b.verified) || b.renamed_from;
    li.innerHTML = `<span class="ref${name === git.head ? ' head' : ''}${b.protected ? ' protected' : ''} ${escape(b.status || '')}">${escape(name)}${b.renamed_from ? ` <span class="sub">(was ${escape(b.renamed_from)})</span>` : ''}</span>
      <span class="counts${bad ? ' bad' : ''}">${b.ahead ? `+${b.ahead}` : ''}${b.behind ? ` -${b.behind}` : ''}${b.merge_status ? ` · merge ${escape(b.merge_status)}${b.verified ? '' : ' (unverified)'}` : ''}${b.conflicts ? ` · ${b.conflicts} conflicts` : ''}</span>`;
    branches.appendChild(li);
  }
  const tags = $('g-tags');
  tags.innerHTML = '';
  for (const [name, t] of Object.entries(git.tags || {})) {
    const li = document.createElement('li');
    li.innerHTML = `<span class="ref">tag ${escape(name)}${t.renamed_from ? ` <span class="sub">(was ${escape(t.renamed_from)})</span>` : ''}</span><span class="counts${t.status && t.status !== 'fixed' ? ' bad' : ''}">${escape(t.status || '')}</span>`;
    tags.appendChild(li);
  }
  const log = $('g-log');
  log.innerHTML = '';
  for (const entry of (git.log || []).slice(-6).reverse()) {
    const li = document.createElement('li');
    li.className = entry.level || 'info';
    li.textContent = entry.message;
    log.appendChild(li);
  }
}

function badgeEl(text, level) {
  const span = document.createElement('span');
  span.className = `card-badge git-badge level-${level || 'neutral'}`;
  span.textContent = text;
  return span;
}

function updatePinnedModelCard(card) {
  const block = $('d-model-card-block');
  const host = $('d-model-card');
  if (!card || !card.pinned) { block.hidden = true; host.dataset.key = ''; host.innerHTML = ''; return; }
  block.hidden = false;
  const key = `s${card.event_index}`;
  if (host.dataset.key === key) return;
  host.dataset.key = key;
  host.innerHTML = `<span class="mc-model">${escape(card.model || card.title || 'Model')}</span>`;
  host.appendChild(renderModelCardFields(card.fields || [], (card.fields || []).length, { reducedMotion: true }));
  const reopen = document.createElement('button');
  reopen.className = 'btn';
  reopen.type = 'button';
  reopen.textContent = 'Open card';
  reopen.addEventListener('click', () => { app.modelCardDismissed = null; if (app.engine) { app.lastState = null; renderFrame(app.engine.project(), true); } });
  host.appendChild(reopen);
}

function renderMiniList(list, items) {
  const text = items.join('\u0001');
  if (list.dataset.text === text) return;
  list.dataset.text = text;
  list.innerHTML = items.map((item) => `<li>${escape(item)}</li>`).join('');
}

// ---------------------------------------------------------------------------
// Controls
// ---------------------------------------------------------------------------

function wireControls() {
  ui.playFromBeginning.addEventListener('click', playFromBeginning);
  ui.btnPlay.addEventListener('click', () => { if (!app.engine) return; app.engine.toggle(); afterControl(); });
  ui.btnRestart.addEventListener('click', playFromBeginning);
  ui.btnSkip.addEventListener('click', () => { if (!app.engine) return; app.engine.skipDelay(); afterControl(); });
  ui.btnNext.addEventListener('click', () => { if (!app.engine) return; app.engine.nextEvent(); afterControl(); });
  ui.btnPrev.addEventListener('click', () => { if (!app.engine) return; app.engine.previousEvent(); afterControl(); });
  ui.speed.addEventListener('change', () => { if (app.engine) app.engine.setSpeed(Number(ui.speed.value)); });
  ui.scrubber.addEventListener('input', () => { if (!app.engine) return; app.engine.seekMs(Number(ui.scrubber.value)); afterControl(); });
  ui.reducedMotion.addEventListener('change', () => {
    app.reducedMotion = ui.reducedMotion.checked;
    localStorage.setItem('promptsim.reducedMotion', String(app.reducedMotion));
    document.body.classList.toggle('reduced-motion', app.reducedMotion);
  });
  ui.plainSquire.addEventListener('change', () => {
    localStorage.setItem('promptsim.plainSquire', String(ui.plainSquire.checked));
    document.body.classList.toggle('plain-squire', ui.plainSquire.checked);
  });
  ui.toggleLibrary.addEventListener('click', () => setPanel('library', ui.toggleLibrary.getAttribute('aria-expanded') !== 'true'));
  ui.toggleDiagnostics.addEventListener('click', () => setPanel('diagnostics', ui.toggleDiagnostics.getAttribute('aria-expanded') !== 'true'));
  ui.toggleTheme.addEventListener('click', () => applyTheme(document.documentElement.dataset.theme === 'light' ? 'dark' : 'light'));
  ui.jumpLatest.addEventListener('click', () => { scrollToLatest(); ui.jumpLatest.hidden = true; });
  $('mc-dismiss').addEventListener('click', () => {
    const state = app.engine ? app.engine.project().state : null;
    const current = app.engine ? app.engine.events[app.engine.project().eventIndex] : null;
    app.modelCardDismissed = (state && state.model_card) ? state.model_card.event_index : (current ? current.index : null);
    ui.overlay.hidden = true;
  });
  $('mc-pin').addEventListener('click', () => { $('mc-dismiss').click(); setPanel('diagnostics', true); });

  document.addEventListener('keydown', (event) => {
    const target = event.target;
    if (target && (target.tagName === 'INPUT' || target.tagName === 'SELECT' || target.tagName === 'TEXTAREA' || target.isContentEditable)) return;
    if (!$('prepare').hidden) { if (event.key === 'Escape') closePrepare(); return; }
    if (event.key === 'Escape' && !ui.overlay.hidden) { $('mc-dismiss').click(); return; }
    if (!app.engine) return;
    switch (event.key) {
      case ' ': event.preventDefault(); app.engine.toggle(); afterControl(); break;
      case 'ArrowRight': event.preventDefault(); app.engine.nextEvent(); afterControl(); break;
      case 'ArrowLeft': event.preventDefault(); app.engine.previousEvent(); afterControl(); break;
      case 's': case 'S': app.engine.skipDelay(); afterControl(); break;
      case 'r': case 'R': playFromBeginning(); break;
      default: break;
    }
  });

  document.addEventListener('visibilitychange', () => {
    if (!document.hidden) app.lastFrame = performance.now();
  });
}

// ---------------------------------------------------------------------------
// Director's Mode (CAD-12)
// ---------------------------------------------------------------------------

function wireDirector() {
  const inputs = Array.from(ui.director.querySelectorAll('input[data-director]'));
  const sync = () => {
    for (const input of inputs) {
      const key = input.dataset.director;
      input.value = String(app.director[key]);
      ui.director.querySelector(`[data-director-value="${key}"]`).textContent = `${Number(app.director[key]).toFixed(2)}×`;
    }
  };
  sync();
  for (const input of inputs) {
    input.addEventListener('input', () => {
      app.director[input.dataset.director] = Number(input.value);
      localStorage.setItem('promptsim.director', JSON.stringify(app.director));
      sync();
      if (app.engine) {
        app.engine.setDirector(app.director);
        ui.scrubber.max = String(app.engine.duration);
        app.lastProjection = null;
        afterControl();
      }
    });
  }
  $('director-reset').addEventListener('click', () => {
    app.director = { ...DEFAULT_DIRECTOR };
    localStorage.setItem('promptsim.director', JSON.stringify(app.director));
    sync();
    if (app.engine) { app.engine.setDirector(app.director); ui.scrubber.max = String(app.engine.duration); app.lastProjection = null; afterControl(); }
  });
  ui.toggleDirector.addEventListener('click', () => {
    const open = ui.director.hidden;
    ui.director.hidden = !open;
    ui.toggleDirector.setAttribute('aria-expanded', String(open));
  });
}

// ---------------------------------------------------------------------------
// Prepare Story workflow
// ---------------------------------------------------------------------------

const prep = { id: null, detail: null, corrections: { speakers: {}, events: {} }, fileText: null, fileName: null };

function openPrepare(storyId) {
  $('prepare').hidden = false;
  if (storyId) loadStaged(storyId);
  $('prepare-file').focus();
}

function closePrepare() {
  $('prepare').hidden = true;
}

function setPrepStatus(text, level) {
  const node = $('prepare-status');
  node.textContent = text;
  node.className = `prepare-status${level ? ` ${level}` : ''}`;
}

function wirePrepare() {
  $('open-prepare').addEventListener('click', () => openPrepare(null));
  $('prepare-close').addEventListener('click', closePrepare);
  $('prepare').addEventListener('click', (event) => { if (event.target === $('prepare')) closePrepare(); });
  $('prepare-preset').addEventListener('change', () => { $('prepare-timing-wrap').hidden = $('prepare-preset').value !== 'custom'; });
  $('prepare-file').addEventListener('change', async () => {
    const file = $('prepare-file').files[0];
    if (!file) return;
    prep.fileText = await file.text();
    prep.fileName = file.name;
    if (!$('prepare-id').value) $('prepare-id').value = file.name.replace(/\.md$/i, '').replace(/[^A-Za-z0-9._-]/g, '-');
    $('prepare-run').disabled = false;
    prep.corrections = { speakers: {}, events: {} };
    setPrepStatus(`Loaded ${file.name} (${Math.round(file.size / 1024)} KB). Press Prepare.`);
  });
  $('prepare-run').addEventListener('click', async () => {
    if (!prep.fileText) return;
    setPrepStatus('Preparing…');
    const body = { filename: prep.fileName, text: prep.fileText, id: $('prepare-id').value || null, preset: $('prepare-preset').value, corrections: prep.corrections, timing: customTiming() };
    const response = await fetch('/api/prepare', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
    const data = await response.json();
    if (!response.ok) { setPrepStatus(`Prepare failed: ${data.detail || response.status}`, 'bad'); return; }
    await loadStaged(data.id);
    await loadLibrary();
  });
  $('prepare-reprepare').addEventListener('click', async () => {
    if (!prep.id) return;
    setPrepStatus('Re-preparing with your corrections…');
    const response = await fetch(`/api/staging/${encodeURIComponent(prep.id)}/prepare`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ preset: $('prepare-preset').value, corrections: prep.corrections, timing: customTiming() }) });
    const data = await response.json();
    if (!response.ok) { setPrepStatus(`Re-prepare failed: ${data.detail || response.status}`, 'bad'); return; }
    prep.corrections = { speakers: {}, events: {} };
    await loadStaged(prep.id);
    await loadLibrary();
  });
  $('prepare-preview').addEventListener('click', async () => { if (!prep.id) return; closePrepare(); await selectStory(prep.id, true); playFromBeginning(); });
  $('prepare-diff').addEventListener('click', async () => {
    if (!prep.id) return;
    const data = await (await fetch(`/api/staging/${encodeURIComponent(prep.id)}/diff`)).json();
    $('prepare-diff-out').textContent = data.published
      ? `Compared with the published companion:\n  unchanged rules: ${data.unchanged}\n  added: ${data.added.length}\n  removed: ${data.removed.length}\n  changed: ${data.changed.length}\n  top-level changes: ${Object.keys(data.top_level).join(', ') || 'none'}\n\n${JSON.stringify({ added: data.added, removed: data.removed, changed: data.changed }, null, 2)}`
      : 'Not published yet: everything in the staged companion is new.';
    selectPrepTab('diff');
  });
  $('prepare-publish').addEventListener('click', async () => {
    if (!prep.id) return;
    let replace = false;
    let response = await fetch(`/api/staging/${encodeURIComponent(prep.id)}/publish`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ replace }) });
    if (response.status === 409) {
      const detail = (await response.json()).detail;
      if (!window.confirm(`${detail}\n\nReplace the published package?`)) { setPrepStatus('Publish cancelled.', 'bad'); return; }
      replace = true;
      response = await fetch(`/api/staging/${encodeURIComponent(prep.id)}/publish`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ replace }) });
    }
    const data = await response.json();
    if (!response.ok) { setPrepStatus(`Publish failed: ${data.detail || response.status}`, 'bad'); return; }
    setPrepStatus(`Published ${data.id}${data.replaced ? ' (replaced previous revision)' : ''}. It now appears in the library.`, 'ok');
    await loadLibrary();
    await loadStaged(prep.id);
  });
  $('prepare-discard').addEventListener('click', async () => {
    if (!prep.id || !window.confirm(`Discard staged story '${prep.id}'?`)) return;
    await fetch(`/api/staging/${encodeURIComponent(prep.id)}`, { method: 'DELETE' });
    prep.id = null;
    prep.detail = null;
    for (const id of ['prepare-reprepare', 'prepare-preview', 'prepare-diff', 'prepare-publish', 'prepare-discard']) $(id).disabled = true;
    $('prepare-events').innerHTML = '';
    $('prepare-summary').innerHTML = '';
    setPrepStatus('Discarded.');
    await loadLibrary();
  });
  for (const tab of document.querySelectorAll('.prepare-tabs .tab')) tab.addEventListener('click', () => selectPrepTab(tab.dataset.tab));
}

function customTiming() {
  if ($('prepare-preset').value !== 'custom') return null;
  try { return JSON.parse($('prepare-timing').value || '{}'); } catch (error) { setPrepStatus(`Custom timing JSON is invalid: ${error.message}`, 'bad'); return null; }
}

function selectPrepTab(name) {
  for (const tab of document.querySelectorAll('.prepare-tabs .tab')) tab.classList.toggle('active', tab.dataset.tab === name);
  for (const panel of document.querySelectorAll('.prepare-tab')) panel.classList.toggle('active', panel.id === `prepare-tab-${name}`);
}

async function loadStaged(storyId) {
  const response = await fetch(`/api/staging/${encodeURIComponent(storyId)}`);
  if (!response.ok) { setPrepStatus(`Could not load staged story ${storyId}.`, 'bad'); return; }
  const detail = await response.json();
  prep.id = storyId;
  prep.detail = detail;
  $('prepare-id').value = storyId;
  const preset = detail.report.preset || 'natural';
  if (Array.from($('prepare-preset').options).some((o) => o.value === preset)) $('prepare-preset').value = preset;
  $('prepare-timing-wrap').hidden = preset !== 'custom';
  renderPrepSummary(detail);
  renderPrepSpeakers(detail);
  renderPrepEvents(detail);
  renderPrepProblems(detail);
  $('prepare-companion').textContent = detail.companion;
  $('prepare-source').innerHTML = detail.source.split('\n').map((line, i) => `<span id="src-line-${i + 1}"><span class="ln">${i + 1}</span>${escape(line)}</span>`).join('\n');
  const valid = detail.report.valid;
  for (const id of ['prepare-reprepare', 'prepare-preview', 'prepare-diff', 'prepare-discard']) $(id).disabled = false;
  $('prepare-publish').disabled = !valid;
  $('prepare-run').disabled = !prep.fileText;
  setPrepStatus(valid ? `Validated: ready to preview or publish. ${detail.report.uncertain.length} item(s) flagged for review.` : 'Validation failed: fix the errors before publishing.', valid ? 'ok' : 'bad');
}

function renderPrepSummary(detail) {
  const r = detail.report;
  const counts = Object.entries(r.counts || {}).map(([k, v]) => `<span>${escape(k)} ${v}</span>`).join('');
  $('prepare-summary').innerHTML = `<strong>${escape(r.title || detail.id)}</strong>${r.revision ? ` · rev ${escape(r.revision)}` : ''}<br>
    ${detail.summary.valid ? formatDuration(detail.summary.duration_ms) + ' · ' : ''}${(r.sections || []).length} sections · ${Object.keys(r.speakers || {}).length} speakers · preset ${escape(r.preset)}
    ${r.preserved_overrides ? `<br>${r.preserved_overrides} manual override(s) preserved` : ''}${(r.orphaned_overrides || []).length ? `<br><span class="story-problems">${r.orphaned_overrides.length} orphaned override(s)</span>` : ''}
    ${detail.published ? '<br>Already published (publishing again replaces it).' : ''}
    <div class="counts">${counts}</div>`;
}

function renderPrepSpeakers(detail) {
  const host = $('prepare-speakers');
  host.innerHTML = '';
  const unknown = detail.report.unknown_speakers || [];
  if (!unknown.length) { host.innerHTML = '<span class="sub">All speaker labels recognised.</span>'; return; }
  const labels = Array.from(new Set(unknown.map((u) => u.label)));
  host.innerHTML = `<span class="label">Unknown speaker labels — map them, then Re-prepare</span>`;
  for (const label of labels) {
    const row = document.createElement('div');
    row.className = 'map';
    const options = detail.speakers.map((s) => `<option value="${escape(s.id)}">${escape(s.name)}</option>`).join('');
    row.innerHTML = `<span class="mono">${escape(label)}</span><select data-label="${escape(label)}"><option value="">keep as narration</option>${options}<option value="__new__">new speaker…</option></select>`;
    row.querySelector('select').addEventListener('change', (event) => {
      const value = event.target.value;
      if (value === '__new__') {
        const id = window.prompt('New speaker id (letters/digits):', label.toLowerCase().replace(/[^a-z0-9]+/g, '_'));
        if (!id) { event.target.value = ''; return; }
        prep.corrections.speakers[label] = { id, name: label, role: 'specialist', color: 'teal' };
      } else if (value) prep.corrections.speakers[label] = value;
      else delete prep.corrections.speakers[label];
      setPrepStatus('Mapping recorded. Press Re-prepare to apply.');
    });
    host.appendChild(row);
  }
}

function renderPrepEvents(detail) {
  const list = $('prepare-events');
  list.innerHTML = '';
  const uncertainLines = new Set((detail.report.uncertain || []).map((u) => u.line));
  const errorLines = new Set((detail.report.problems || []).filter((p) => p.level === 'error').map((p) => p.line));
  const kinds = ['message', 'narration', 'planning_log', 'system', 'report', 'annotation', 'telemetry', 'git_event', 'visual_cue'];
  for (const event of detail.events) {
    const li = document.createElement('li');
    li.className = `${uncertainLines.has(event.line) ? 'warn' : ''}${errorLines.has(event.line) ? ' err' : ''}`;
    const speaker = event.speaker ? (detail.speakers.find((s) => s.id === event.speaker) || {}).name : '';
    const options = kinds.map((k) => `<option value="${k}"${k === event.kind ? ' selected' : ''}>${k}</option>`).join('');
    li.innerHTML = `<span class="line">L${event.line ?? '—'}</span>
      <span class="kind"><b>${escape(event.kind)}</b>${speaker ? `<br>${escape(speaker)}` : ''}</span>
      <span class="excerpt" title="${escape(event.text)}">${escape(event.title ? `${event.title} ` : '')}${escape(event.text)}</span>
      <span class="fix">${['message', 'narration', 'system', 'annotation'].includes(event.kind) && !event.inserted ? `<select data-eid="${escape(event.eid)}">${options}</select>` : ''}</span>
      ${event.directive && event.directive.applies_to ? `<span class="note">→ applies to ${escape(event.directive.applies_to)}${event.directive.compose ? ` · compose (${escape(event.directive.compose.confidence)})` : ''}${event.directive.think_s ? ` · think ${event.directive.think_s}s` : ''}</span>` : ''}`;
    li.addEventListener('click', () => {
      for (const other of list.children) other.classList.remove('active');
      li.classList.add('active');
      const target = document.getElementById(`src-line-${event.line}`);
      for (const hl of $('prepare-source').querySelectorAll('.hl')) hl.classList.remove('hl');
      if (target) { target.classList.add('hl'); target.scrollIntoView({ block: 'center' }); }
    });
    const select = li.querySelector('select');
    if (select) {
      select.addEventListener('click', (e) => e.stopPropagation());
      select.addEventListener('change', () => {
        prep.corrections.events[event.eid] = { ...(prep.corrections.events[event.eid] || {}), kind: select.value };
        setPrepStatus('Event type change recorded. Press Re-prepare to apply.');
      });
    }
    list.appendChild(li);
  }
}

function renderPrepProblems(detail) {
  const list = $('prepare-problems');
  const items = [];
  for (const p of detail.report.problems || []) items.push({ cls: p.level, text: `${p.level.toUpperCase()}${p.line ? ` (line ${p.line})` : ''}: ${p.message}` });
  for (const u of detail.report.uncertain || []) items.push({ cls: 'warning', text: `REVIEW (line ${u.line}) [${u.kind}]: ${u.reason}` });
  for (const o of detail.report.orphaned_overrides || []) items.push({ cls: 'warning', text: `ORPHANED override ${JSON.stringify(o.rule.match)}: ${o.reason}` });
  for (const m of detail.report.missing_assets || []) items.push({ cls: 'error', text: `MISSING asset: ${m}` });
  list.innerHTML = items.length ? items.map((i) => `<li class="${i.cls}">${escape(i.text)}</li>`).join('') : '<li>No warnings or errors.</li>';
}

init();
export { shortTime };
