// Event rendering: builds DOM nodes for timeline events and supports
// progressive reveal driven by the playback clock.

import { renderMarkdown, escapeHtml } from './markdown.js';
import { buildSchedule, charsAt, hashSeed } from './typing.js';

const INITIALS = { developer: 'DEV', primary: 'PA', delegate: 'EC', architect: 'AA', squire: 'CS', platform: 'SYS', narrator: '—' };
const ROLE_LABELS = { developer: 'developer', primary: 'primary agent', delegate: 'coding delegate', architect: 'architecture agent', specialist: 'specialist model', system: 'platform', narrator: '' };

export function shortTime(storyTime) {
  if (!storyTime || !storyTime.label) return '';
  const [day, time] = storyTime.label.split(' ');
  return `${day.slice(0, 3)} ${time}`;
}

function el(tag, className, html) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (html !== undefined) node.innerHTML = html;
  return node;
}

function formatNumber(n) {
  return Number(n || 0).toLocaleString('en-US');
}

// ---------------------------------------------------------------------------
// Progressive reveal of rendered markdown
// ---------------------------------------------------------------------------

function prepareReveal(body) {
  // Items: text nodes and virtual separators between block-level children.
  const items = [];
  const blocks = Array.from(body.children);
  blocks.forEach((block, bi) => {
    if (bi > 0) items.push({ type: 'sep' });
    const walker = document.createTreeWalker(block, NodeFilter.SHOW_TEXT);
    let node = walker.nextNode();
    while (node) {
      const text = node.nodeValue;
      if (text.length) items.push({ type: 'text', node, text, block });
      node = walker.nextNode();
    }
    block.dataset.start = String(items.reduce((acc, it) => acc + (it.type === 'text' ? it.text.length : 1), 0));
  });
  let total = 0;
  let scheduleText = '';
  for (const it of items) {
    if (it.type === 'text') { total += it.text.length; scheduleText += it.text; } else { total += 1; scheduleText += '\n'; }
  }
  // Record start offset of each block for hiding not-yet-reached blocks.
  let offset = 0;
  const blockStarts = new Map();
  for (const it of items) {
    if (it.type === 'text') {
      if (!blockStarts.has(it.block)) blockStarts.set(it.block, offset);
      offset += it.text.length;
    } else {
      offset += 1;
    }
  }
  return { items, total, scheduleText, blockStarts, blocks };
}

function applyReveal(prep, count, caret) {
  const { items, total, blockStarts, blocks } = prep;
  const n = Math.max(0, Math.min(count, total));
  let remaining = n;
  let lastVisible = null;
  for (const it of items) {
    if (it.type === 'sep') { remaining -= 1; continue; }
    if (remaining <= 0) {
      if (it.node.nodeValue !== '') it.node.nodeValue = '';
    } else if (remaining >= it.text.length) {
      if (it.node.nodeValue !== it.text) it.node.nodeValue = it.text;
      remaining -= it.text.length;
      lastVisible = it.node;
    } else {
      it.node.nodeValue = it.text.slice(0, remaining);
      remaining = 0;
      lastVisible = it.node;
    }
  }
  for (const block of blocks) {
    const start = blockStarts.has(block) ? blockStarts.get(block) : 0;
    block.classList.toggle('pending', n < total && start >= n && start > 0);
  }
  if (caret) {
    if (n >= total || !lastVisible) {
      caret.remove();
    } else if (lastVisible.nextSibling !== caret) {
      lastVisible.parentNode.insertBefore(caret, lastVisible.nextSibling);
    }
  }
}

function makeRevealable(bodyEl, event, options) {
  const prep = prepareReveal(bodyEl);
  const schedule = buildSchedule(prep.scheduleText, event.timing.type || 1, hashSeed(`${event.id}:${event.text.slice(0, 40)}`), { shout: event.flags.includes('shout') });
  const caret = el('span', 'caret');
  caret.setAttribute('aria-hidden', 'true');
  let lastCount = -1;
  return {
    total: prep.total,
    revealAt(elapsedMs) {
      const count = options.reducedMotion ? prep.total : charsAt(schedule, elapsedMs, prep.total);
      if (count === lastCount) return;
      lastCount = count;
      applyReveal(prep, count, caret);
    },
    complete() {
      if (lastCount === prep.total) return;
      lastCount = prep.total;
      applyReveal(prep, prep.total, caret);
    },
    reset() {
      lastCount = -1;
      applyReveal(prep, 0, caret);
    },
  };
}

// ---------------------------------------------------------------------------
// Node builders
// ---------------------------------------------------------------------------

function speakerFor(ctx, id) {
  return (id && ctx.speakers[id]) || { id: id || 'narrator', name: id || '', role: 'narrator', depth: 0 };
}

// Contamination classes for EconomyCoder (CAD/§5): stage comes from the state snapshot
// after the event, so seeking in either direction restores the right styling.
function contaminationClass(event, speaker) {
  if (!speaker || speaker.role !== 'delegate') return '';
  const stage = event.state ? Number(event.state.contamination || 0) : 0;
  return stage > 0 ? ` contaminated stage-${stage}` : '';
}

function cadenceBadge(event, speaker) {
  const n = event.narrative || {};
  if (!n.tokens_per_sec || !speaker || speaker.role === 'developer') return null;
  const badge = el('span', `cadence-badge${n.cpu_only ? ' cpu' : ''}`);
  const parts = [`${Number(n.tokens_per_sec).toFixed(1)} tok/s`];
  if (n.first_token_s !== undefined) parts.push(`first token ${Number(n.first_token_s).toFixed(1)} s`);
  if (n.cpu_only) parts.unshift('CPU');
  badge.textContent = parts.join(' · ');
  badge.title = `Simulated telemetry: ${n.output_tokens || '?'} output tokens over ${n.generation_s || '?'} s of fictional time${n.compressed ? ' (presentation compressed)' : ''}`;
  return badge;
}

function buildMessage(event, ctx) {
  const speaker = speakerFor(ctx, event.speaker);
  if (speaker.role === 'system') return buildNotice(event, ctx, speaker);
  const fraktur = speaker.font === 'fraktur' ? ' fraktur' : '';
  const article = el('article', `msg depth-${speaker.depth || 0}${event.flags.includes('shout') ? ' shout' : ''}${fraktur}${contaminationClass(event, speaker)}`);
  article.dataset.speaker = speaker.id;
  article.dataset.index = String(event.index);
  const avatar = el('span', 'avatar', escapeHtml(INITIALS[speaker.id] || speaker.name.slice(0, 2).toUpperCase()));
  avatar.setAttribute('aria-hidden', 'true');
  const col = el('div');
  const head = el('div', 'msg-head');
  head.appendChild(el('span', 'speaker-name', escapeHtml(speaker.name)));
  const roleLabel = ROLE_LABELS[speaker.role];
  if (roleLabel) head.appendChild(el('span', 'role-tag', escapeHtml(roleLabel)));
  if (event.target) {
    const target = speakerFor(ctx, event.target);
    head.appendChild(el('span', 'target-chip', escapeHtml(target.name)));
  }
  const badge = cadenceBadge(event, speaker);
  if (badge) head.appendChild(badge);
  head.appendChild(el('span', 'stamp', escapeHtml(shortTime(event.state && event.state.story_time))));
  col.appendChild(head);
  const bubble = el('div', 'bubble');
  const body = el('div', 'body', renderMarkdown(event.text));
  bubble.appendChild(body);
  const extras = buildPresentationExtras(event, ctx);
  if (extras) bubble.appendChild(extras.el);
  col.appendChild(bubble);
  article.appendChild(avatar);
  article.appendChild(col);
  const reveal = makeRevealable(body, event, ctx);
  return {
    el: article,
    kind: 'message',
    setPhase(phase, progress, elapsed) {
      if (phase === 'prepare') { article.classList.add('preparing'); reveal.reset(); }
      else if (phase === 'typing') { article.classList.remove('preparing'); reveal.revealAt(elapsed); }
      if (extras) extras.setPhase(phase, progress);
    },
    complete(instant) {
      article.classList.remove('preparing');
      reveal.complete();
      if (extras) extras.complete(instant);
    },
  };
}

function buildPresentationExtras(event, ctx) {
  const style = event.presentation && event.presentation.style;
  if (style === 'deliverables' && event.state && event.state.deliverables && event.state.deliverables.length) {
    const board = el('div', 'deliverables-board');
    board.appendChild(el('span', 'label', 'Reported completion (simulated)'));
    const list = el('ul', 'progress-list');
    const previous = new Map(((ctx.previousState && ctx.previousState.deliverables) || []).map((d) => [d.name, d.progress]));
    const fills = [];
    for (const d of event.state.deliverables) {
      const li = el('li');
      li.appendChild(el('span', 'name', escapeHtml(d.name)));
      const bar = el('div', 'bar');
      const fill = el('div', 'bar-fill');
      fill.style.width = `${previous.get(d.name) || 0}%`;
      bar.appendChild(fill);
      li.appendChild(bar);
      const pct = el('span', 'pct', `${(previous.get(d.name) || 0).toFixed(1)}%`);
      li.appendChild(pct);
      list.appendChild(li);
      fills.push({ fill, pct, target: d.progress, from: previous.get(d.name) || 0 });
    }
    board.appendChild(list);
    let started = false;
    return {
      el: board,
      setPhase(phase) {
        if ((phase === 'typing' || phase === 'hold') && !started) {
          started = true;
          requestAnimationFrame(() => {
            for (const f of fills) { f.fill.style.width = `${f.target}%`; }
          });
          animateNumbers(fills, ctx.reducedMotion ? 0 : 2400);
        }
      },
      complete(instant) {
        started = true;
        for (const f of fills) {
          if (instant) f.fill.style.transition = 'none';
          f.fill.style.width = `${f.target}%`;
          f.pct.textContent = `${f.target.toFixed(1)}%`;
        }
      },
    };
  }
  if (style === 'confidence' && Array.isArray(event.presentation.badges)) {
    const badges = el('div', 'badges');
    for (const text of event.presentation.badges) badges.appendChild(el('span', 'badge', escapeHtml(text)));
    badges.hidden = true;
    return {
      el: badges,
      setPhase(phase) { if (phase === 'hold') badges.hidden = false; },
      complete() { badges.hidden = false; },
    };
  }
  return null;
}

function animateNumbers(fills, durationMs) {
  if (durationMs <= 0) {
    for (const f of fills) f.pct.textContent = `${f.target.toFixed(1)}%`;
    return;
  }
  const start = performance.now();
  function tick(now) {
    const t = Math.min(1, (now - start) / durationMs);
    const eased = 1 - Math.pow(1 - t, 3);
    for (const f of fills) f.pct.textContent = `${(f.from + (f.target - f.from) * eased).toFixed(1)}%`;
    if (t < 1) requestAnimationFrame(tick);
  }
  requestAnimationFrame(tick);
}

function buildNotice(event, ctx, speaker) {
  const style = event.presentation && event.presentation.style;
  const isBlocker = event.flags.includes('blocker');
  const isTerminated = event.kind === 'system' && /SESSION/i.test(event.title || '') && /TERMINAT/i.test(event.title || '');
  const classes = ['notice'];
  if (isBlocker) classes.push('blocker');
  if (style === 'deadpan') classes.push('deadpan');
  if (style === 'quiet') classes.push('quiet');
  if (isTerminated) classes.push('terminated');
  const section = el('section', classes.join(' '));
  section.dataset.speaker = speaker.id;
  section.dataset.index = String(event.index);
  const tag = el('span', 'tag', escapeHtml(isBlocker ? 'Blocker' : (speaker.name === 'Platform' ? 'Platform notice' : speaker.name)));
  section.appendChild(tag);
  const content = el('div');
  if (isTerminated) {
    content.appendChild(el('div', 'notice-title', escapeHtml(`[ ${event.title} ]`)));
  } else if (event.title && event.kind === 'system' && style !== 'quiet') {
    content.appendChild(el('div', 'notice-title', escapeHtml(event.title)));
  }
  const body = el('div', 'body', renderMarkdown(event.text));
  content.appendChild(body);
  section.appendChild(content);
  return { el: section, kind: 'notice', setPhase() {}, complete() {} };
}

function buildSection(event, ctx) {
  const wrapper = el('div');
  const prevDay = ctx.previousState && ctx.previousState.story_time ? ctx.previousState.story_time.day : null;
  const day = event.story_time ? event.story_time.day : null;
  const dayChange = Boolean(day && (prevDay !== day || ctx.firstSection));
  const bar = el('div', `section${dayChange ? ' day-change' : ''}`);
  bar.dataset.index = String(event.index);
  bar.setAttribute('role', 'separator');
  bar.appendChild(el('span', 'section-title', escapeHtml(event.title || '')));
  if (event.story_time) bar.appendChild(el('span', 'section-time', escapeHtml(event.story_time.label)));
  wrapper.appendChild(bar);
  const note = event.payload && event.payload.note;
  if (note) wrapper.appendChild(el('p', 'section-note', renderInlineSafe(note)));
  return { el: wrapper, kind: 'section', setPhase() {}, complete() {} };
}

function renderInlineSafe(text) {
  const html = renderMarkdown(text);
  return html.replace(/^<p>|<\/p>$/g, '');
}

function buildNarration(event) {
  const p = el('p', 'narration', renderInlineSafe(event.text));
  p.dataset.index = String(event.index);
  if (event.story_time) p.prepend(el('span', 'section-time', escapeHtml(event.story_time.label)), ' ');
  return { el: p, kind: 'narration', setPhase() {}, complete() {} };
}

function buildPlanningLog(event, ctx) {
  const speaker = speakerFor(ctx, event.speaker);
  const details = el('details', `plan${speaker.font === 'fraktur' ? ' fraktur' : ''}${contaminationClass(event, speaker)}`);
  details.open = true;
  details.dataset.speaker = speaker.id;
  details.dataset.index = String(event.index);
  const summary = el('summary');
  summary.appendChild(el('span', 'plan-kicker', 'Agent planning log'));
  summary.appendChild(el('span', 'plan-title', escapeHtml(`${speaker.name}: ${titleCase(event.title || 'Planning log')}`)));
  summary.appendChild(el('span', 'plan-time', escapeHtml(shortTime((event.story_time) || (event.state && event.state.story_time)))));
  details.appendChild(summary);
  const body = el('div', 'plan-body body', renderMarkdown(event.text));
  details.appendChild(body);
  details.appendChild(el('div', 'plan-foot', 'Simulated planning log: authored fiction, not model reasoning.'));
  const reveal = makeRevealable(body, event, ctx);
  return {
    el: details,
    kind: 'planning_log',
    setPhase(phase, progress, elapsed) { if (phase === 'typing') reveal.revealAt(elapsed); else if (phase === 'prepare') reveal.reset(); },
    complete() { reveal.complete(); },
  };
}

function titleCase(text) {
  return text.toLowerCase().replace(/\b([a-z])/g, (m) => m.toUpperCase());
}

function buildActivity(event, ctx) {
  const activity = event.activity || { kind: 'generic', label: 'Working...', steps: [] };
  const card = el('div', 'activity running');
  card.dataset.kind = activity.kind;
  card.dataset.index = String(event.index);
  card.setAttribute('role', 'status');
  card.appendChild(el('span', 'act-icon'));
  const main = el('div');
  const labelRow = el('div');
  labelRow.appendChild(el('span', 'act-label', escapeHtml(activity.label)));
  const sub = el('span', 'act-sub', '');
  labelRow.appendChild(sub);
  main.appendChild(labelRow);
  let fill = null;
  let blocks = [];
  if (activity.kind === 'compression') {
    const row = el('div', 'act-blocks');
    for (let i = 0; i < 14; i += 1) { const b = el('i'); row.appendChild(b); blocks.push(b); }
    main.appendChild(row);
  } else {
    const bar = el('div', 'act-bar');
    fill = el('div', 'act-bar-fill');
    bar.appendChild(fill);
    main.appendChild(bar);
  }
  const steps = (activity.steps || []).map((s) => (typeof s === 'string' ? { label: s } : s));
  const stepEls = [];
  if (steps.length) {
    const list = el('ul', 'act-steps');
    for (const step of steps) {
      const li = el('li');
      li.appendChild(el('span', 'step-label', escapeHtml(step.label)));
      if (step.result) li.appendChild(el('span', 'step-result', escapeHtml(step.result)));
      list.appendChild(li);
      stepEls.push({ li, step });
    }
    main.appendChild(list);
  }
  card.appendChild(main);
  const unresolved = event.presentation && event.presentation.style === 'unresolved';
  const totalMs = event.timing.think || 1;

  function paint(progress, finished) {
    const p = Math.max(0, Math.min(1, progress));
    if (fill) fill.style.width = `${(unresolved && finished ? 0.96 : p) * 100}%`;
    blocks.forEach((b, i) => b.classList.toggle('gone', i < Math.floor(p * (blocks.length - 2))));
    const activeIndex = finished && !unresolved ? steps.length : Math.min(steps.length - 1, Math.floor(p * steps.length));
    stepEls.forEach(({ li, step }, i) => {
      li.classList.toggle('done', i < activeIndex);
      li.classList.toggle('active', i === activeIndex && !(finished && !unresolved));
      li.classList.toggle('fail', i < activeIndex && step.result === 'fail');
      const result = li.querySelector('.step-result');
      if (result) result.style.visibility = i < activeIndex ? 'visible' : 'hidden';
    });
    const elapsed = (p * totalMs) / 1000;
    if (finished) sub.textContent = unresolved ? 'still running...' : `completed in ${(totalMs / 1000).toFixed(1)} s`;
    else sub.textContent = `${elapsed.toFixed(1)} s`;
  }

  return {
    el: card,
    kind: 'activity',
    setPhase(phase, progress) {
      if (phase === 'think') { card.className = 'activity running'; paint(progress, false); }
      else if (phase === 'wait') { paint(0, false); }
      else { this.complete(); }
    },
    complete() {
      card.className = `activity ${unresolved ? 'unresolved' : 'done'}`;
      paint(1, true);
    },
  };
}

function buildDocument(event) {
  const p = event.payload || {};
  const available = Boolean(p.available && p.url);
  const card = el('div', `card document${available ? ' available' : ''}`);
  card.dataset.index = String(event.index);
  card.appendChild(el('span', 'card-icon', 'MD'));
  const main = el('div', 'card-main');
  const verb = p.action || 'Generated';
  main.appendChild(el('span', 'card-title', `<span class="verb">${escapeHtml(verb)}:</span> ${escapeHtml(p.filename || '')}`));
  const meta = [p.doc_type, p.revision ? `Rev ${p.revision}` : null, p.status].filter(Boolean).join(' · ');
  if (meta) main.appendChild(el('span', 'card-meta', escapeHtml(meta)));
  if (Number(p.count) > 1) main.appendChild(el('span', 'card-badge', escapeHtml(`+${Number(p.count) - 1} more`)));
  card.appendChild(main);
  if (available) {
    const link = el('a', 'card-link', 'Open document');
    link.href = p.url;
    link.target = '_blank';
    link.rel = 'noopener';
    card.appendChild(link);
    card.appendChild(el('span', 'card-badge available', 'Available'));
  } else {
    card.appendChild(el('span', 'card-badge simulated', 'Simulated — no file produced'));
  }
  return { el: card, kind: 'document', setPhase() {}, complete() {} };
}

function buildFileChange(event) {
  const p = event.payload || {};
  const action = String(p.action || 'modified');
  const card = el('div', `card file ${escapeHtml(action)}`);
  card.dataset.index = String(event.index);
  const letter = { modified: 'M', restored: 'R', reverted: 'R', deleted: 'D', created: 'A' }[action] || 'M';
  card.appendChild(el('span', 'card-icon', letter));
  const main = el('div', 'card-main');
  main.appendChild(el('span', 'card-title', `<span class="verb">${escapeHtml(titleCase(action))}:</span> ${escapeHtml(p.path || '')}`));
  card.appendChild(main);
  card.appendChild(el('span', 'card-badge', 'Workspace change'));
  return { el: card, kind: 'file_change', setPhase() {}, complete() {} };
}

function buildModelChange(event) {
  const p = event.payload || {};
  const card = el('div', 'card model');
  card.dataset.index = String(event.index);
  card.appendChild(el('span', 'card-icon', 'AI'));
  const main = el('div', 'card-main');
  main.appendChild(el('span', 'card-title', `<span class="verb">${escapeHtml(p.label || 'Model loaded')}:</span> ${escapeHtml(p.model || '')}`));
  const cost = p.cost_per_1k === undefined || p.cost_per_1k === null ? null : `${formatNumber(p.cost_per_1k)} credits / 1,000 output tokens`;
  const meta = [p.classification ? `Model classification: ${p.classification}` : null, cost].filter(Boolean).join(' · ');
  if (meta) main.appendChild(el('span', 'card-meta', escapeHtml(meta)));
  card.appendChild(main);
  return { el: card, kind: 'model_change', setPhase() {}, complete() {} };
}

function buildReport(event, ctx) {
  const speaker = speakerFor(ctx, event.speaker);
  const style = (event.presentation && event.presentation.style) || 'report';
  const section = el('section', `report ${escapeHtml(style)}`);
  section.dataset.speaker = speaker.id;
  section.dataset.index = String(event.index);
  const head = el('div', 'report-head');
  head.appendChild(el('span', 'report-title', escapeHtml(event.title || 'Report')));
  const sub = speaker.role === 'system' ? 'Automated record' : `Recovered output · ${speaker.name}`;
  head.appendChild(el('span', 'report-sub', escapeHtml(sub)));
  section.appendChild(head);
  const body = el('div', 'body', renderMarkdown(event.text));
  section.appendChild(body);
  const reveal = makeRevealable(body, event, ctx);
  return {
    el: section,
    kind: 'report',
    setPhase(phase, progress, elapsed) {
      if (phase === 'prepare') { section.classList.add('preparing'); reveal.reset(); }
      else if (phase === 'typing') { section.classList.remove('preparing'); reveal.revealAt(elapsed); }
    },
    complete() { section.classList.remove('preparing'); reveal.complete(); },
  };
}

function buildTelemetry(event, ctx) {
  const p = event.payload || {};
  const speaker = p.speaker ? speakerFor(ctx, p.speaker) : null;
  const card = el('div', `card telemetry${p.cpu_only ? ' cpu' : ''}`);
  card.dataset.index = String(event.index);
  card.setAttribute('role', 'status');
  card.appendChild(el('span', 'card-icon', 'TPS'));
  const main = el('div', 'card-main');
  main.appendChild(el('span', 'card-title', `<span class="verb">${escapeHtml(speaker ? `${speaker.name} telemetry` : 'Delegate telemetry')}:</span>`));
  const fields = Array.isArray(p.fields) && p.fields.length ? p.fields : [event.text];
  for (const field of fields) main.appendChild(el('span', 'telemetry-field mono', escapeHtml(field)));
  card.appendChild(main);
  card.appendChild(el('span', 'card-badge simulated', 'Simulated'));
  return { el: card, kind: 'telemetry', setPhase() {}, complete() {} };
}

function buildGitEvent(event) {
  const p = event.payload || {};
  const after = p.git_after || {};
  const level = p.badge_level || (after.badge_level) || 'neutral';
  const card = el('div', `card git level-${escapeHtml(level)}`);
  card.dataset.index = String(event.index);
  card.setAttribute('role', 'status');
  card.appendChild(el('span', 'card-icon', 'GIT'));
  const main = el('div', 'card-main');
  main.appendChild(el('span', 'card-title', `<span class="verb">Repository:</span> ${renderInlineSafe(p.summary || event.text)}`));
  if (after.head) main.appendChild(el('span', 'card-meta mono', escapeHtml(`HEAD ${after.head} · default ${after.default_branch} · ${Object.keys(after.branches || {}).length} branches · ${Object.keys(after.tags || {}).length} tags`)));
  card.appendChild(main);
  if (after.badge) card.appendChild(el('span', `card-badge git-badge level-${escapeHtml(after.badge_level || 'neutral')}`, escapeHtml(after.badge)));
  card.appendChild(el('span', 'card-badge simulated', 'Simulated Git'));
  return { el: card, kind: 'git_event', setPhase() {}, complete() {} };
}

/** Render a model-card field list; struck-through values keep their <del> markup. */
export function renderModelCardFields(fields, revealedCount, options = {}) {
  const dl = el('dl', 'model-card-fields');
  fields.forEach((field, i) => {
    const row = el('div', `mc-row group-${field.group || 0}${field.struck ? ' struck' : ''}${i < revealedCount ? ' revealed' : ' pending'}`);
    row.appendChild(el('dt', 'mc-key', escapeHtml(field.key)));
    row.appendChild(el('dd', `mc-value${/`/.test(field.value) ? ' has-code' : ''}`, renderInlineSafe(field.value)));
    dl.appendChild(row);
  });
  if (options.reducedMotion) dl.classList.add('no-anim');
  return dl;
}

function buildModelCard(event, ctx) {
  const p = event.payload || {};
  const fields = p.fields || [];
  const card = el('section', 'model-card-inline');
  card.dataset.index = String(event.index);
  card.setAttribute('aria-label', `${p.model || 'Model'} model card`);
  const head = el('div', 'mc-head');
  head.appendChild(el('span', 'mc-kicker', 'Model card'));
  head.appendChild(el('span', 'mc-model fraktur-label', escapeHtml(p.model || event.title || 'Model')));
  head.appendChild(el('span', 'mc-sub', 'Opened in the diagnostics panel · fields appear as retrieved'));
  card.appendChild(head);
  const list = renderModelCardFields(fields, 0, ctx);
  card.appendChild(list);
  const rows = Array.from(list.children);
  let shown = -1;
  function reveal(count) {
    if (count === shown) return;
    shown = count;
    rows.forEach((row, i) => { row.classList.toggle('revealed', i < count); row.classList.toggle('pending', i >= count); });
  }
  return {
    el: card,
    kind: 'model_card',
    fields,
    revealedAt(elapsed) {
      let count = 0;
      for (const f of fields) if (elapsed >= (f.reveal_at || 0)) count += 1;
      return count;
    },
    setPhase(phase, progress, elapsed) {
      if (phase === 'typing') reveal(ctx.reducedMotion ? fields.length : this.revealedAt(elapsed));
      else if (phase === 'prepare') reveal(0);
    },
    complete() { reveal(fields.length); },
  };
}

function buildModelCardClose(event) {
  const p = event.payload || {};
  const card = el('div', 'card model-close');
  card.dataset.index = String(event.index);
  card.appendChild(el('span', 'card-icon', 'MC'));
  const main = el('div', 'card-main');
  main.appendChild(el('span', 'card-title', `<span class="verb">Model card:</span> ${escapeHtml(p.dismissed ? 'dismissed (pinned in diagnostics)' : 'updated')}`));
  main.appendChild(el('span', 'card-meta', renderInlineSafe(event.text)));
  card.appendChild(main);
  return { el: card, kind: 'model_card_close', setPhase() {}, complete() {} };
}

export function buildEventNode(event, ctx) {
  switch (event.kind) {
    case 'message': return buildMessage(event, ctx);
    case 'system': return buildNotice(event, ctx, speakerFor(ctx, event.speaker || 'platform'));
    case 'section': return buildSection(event, ctx);
    case 'narration': return buildNarration(event);
    case 'planning_log': return buildPlanningLog(event, ctx);
    case 'activity': return buildActivity(event, ctx);
    case 'document': return buildDocument(event);
    case 'file_change': return buildFileChange(event);
    case 'model_change': return buildModelChange(event);
    case 'report': return buildReport(event, ctx);
    case 'telemetry': return buildTelemetry(event, ctx);
    case 'git_event': return buildGitEvent(event);
    case 'model_card': return buildModelCard(event, ctx);
    case 'model_card_close': return buildModelCardClose(event);
    default: return null; // state, annotation and visual_cue events are invisible
  }
}

export { formatNumber };
