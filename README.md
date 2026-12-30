<p align="center">
  <img src="logo.png" alt="Crest: jester with a 99.7% complete scroll, weary scribe, comedy and tragedy masks, motto Semper Prope Perfectum" width="75%">
</p>

<h1 align="center">The Prompt That Ate the Project</h1>

*An AI-Assisted Software Development Experience* — **Semper prope perfectum.**

An interactive, fully simulated AI coding-agent session. You pick a story from
the library, press **Play from Beginning**, and watch a developer, a capable
primary agent and two increasingly economical delegates work on *Project Atlas*
in real time: thinking indicators, character-by-character typing, planning
logs, document-generation claims, file-change notices, context compression,
model loading, a benchmark, a budget that melts, a deadline that passes, and a
delivery that converges on 99.7% forever.

**Nothing here talks to an AI.** Every agent, token, credit, document and
blocker is scripted from Markdown story files and played back deterministically.

---

## Quick start

Requirements: Python 3.15 or newer (the project baseline; `pyproject.toml` enforces it).
Node.js is optional (only for the browser-module tests).

### One-command launch (recommended for testing)

```powershell
.\run.ps1                 # Windows: creates .venv, installs, starts the server, opens the browser
.\run.ps1 -Tests          # ...after running pytest, node tests and story validation
.\run.ps1 -Port 8765 -NoBrowser -NoReload
```

```bash
./run.sh                  # macOS / Linux equivalent
./run.sh --tests --port 8765 --no-browser
```

Options: `-Port/--port`, `-BindHost/--host`, `-Tests/--tests`, `-NoBrowser/--no-browser`,
`-NoReload/--no-reload`, `-ContentDir/--content-dir DIR`. The server runs with auto-reload on
the `promptsim/` package by default; press `Ctrl+C` to stop.

### Manual launch

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
.\.venv\Scripts\python.exe -m promptsim
```

Then open <http://127.0.0.1:8000/>. On macOS/Linux use `python3 -m venv .venv`,
`.venv/bin/pip install -e ".[dev]"`, `.venv/bin/python -m promptsim`. For auto-reload:
`python -m uvicorn promptsim.main:app --reload`.

### Docker

```powershell
.\run-docker.ps1                      # build promptsim:latest and run attached on http://127.0.0.1:8000/
.\run-docker.ps1 -Mount -Detach       # bind-mount .\dialogs (stories you prepare/publish persist), run in background
.\run-docker.ps1 -Port 9000 -NoBuild  # reuse the existing image on another port
```

```bash
./run-docker.sh                       # macOS / Linux equivalent
./run-docker.sh --mount --detach --port 9000
```

Equivalent raw commands:

```bash
docker build -t promptsim .
docker run --rm -p 8000:8000 promptsim                         # baked-in stories
docker run --rm -p 8000:8000 -v "$PWD/dialogs:/app/dialogs" promptsim   # host stories, persistent staging
```

The container listens on `0.0.0.0:8000` (`PROMPTSIM_HOST`/`PROMPTSIM_PORT` are preset in the
image); without `--mount` anything published from the UI lives only inside the container.
Stop a detached container with `docker rm -f promptsim`; follow logs with `docker logs -f promptsim`.

### Configuration

| Variable | Default | Purpose |
|---|---|---|
| `PROMPTSIM_CONTENT_DIR` | `./dialogs` | Directory scanned for story Markdown files |
| `PROMPTSIM_DOCUMENTS_SUBDIR` | `documents` | Sub-directory of the content dir holding real supporting documents |
| `PROMPTSIM_HOST` | `127.0.0.1` | Bind address |
| `PROMPTSIM_PORT` | `8000` | Port |

---

## Using the application

* **Left panel – Story Library.** Every `*.md` file at the top level of the content
  directory is listed with its title, revision, estimated playback length and
  description. Invalid stories are shown greyed out with their diagnostics; they
  never prevent valid stories from loading. Click a story, then **Play from Beginning**.
* **Main panel – Conversation.** Messages stream progressively with per-participant
  typing speed and punctuation-aware pauses. Delegation depth is shown by indentation
  and a `→ Target` chip. Planning logs are collapsible grey cards labelled
  *Agent planning log* (authored fiction; the UI says so). Documents, file changes,
  model loads and long-running operations have their own compact cards.
* **Right panel – Session Diagnostics.** Current agent/task/stage, tokens, credits,
  estimated completion, acceptance criteria, blockers, documents, files modified,
  deliverables and the delivery-progress board. Everything is labelled *simulated*.
* **Header.** Playback status, story clock and elapsed session time, tokens, credits
  remaining, current agent activity and the delivery-deadline countdown, which turns
  amber, then red, then **DEADLINE MISSED**.
* **Controls.** Play/Pause, Restart, Skip delay, Previous, Next, a position scrubber,
  speed (0.5x – 4x), reduced motion, light/dark theme, collapsible side panels.
  Keyboard: `Space` play/pause, `←`/`→` previous/next, `S` skip delay, `R` restart.

Speed changes affect both typing and waiting. Pausing freezes everything. Seeking
backwards rebuilds the conversation and diagnostics exactly, because every event
carries a full state snapshot. Nothing restarts automatically at the end.

---

## Adding a story (no code changes required)

There are two routes. The **Prepare Story** workflow (UI or CLI) is the recommended one: it
reads your Markdown without changing it, reports what it recognised and what needs review,
generates a companion file keyed by stable event ids, lets you preview, and publishes only
when validation passes. The manual route (drop a file + hand‑write a companion) still works.

### Route A — Prepare Story (UI)

1. In the library panel click **Prepare Story…**, choose a `.md` file, pick a story id and a
   timing preset (**Natural**, **Fast preview**, **Dramatic** or **Custom** JSON) and press **Prepare**.
2. Review the drawer:
   * **Events** — every recognised event with its source line; click a row to highlight the
     Markdown on the right. Unknown speaker labels get a mapping dropdown (existing speaker,
     new speaker, or keep as narration); messages/narration can have their event type overridden.
   * **Warnings & errors** — parser problems, items flagged for review (heuristic compositions,
     Git events without structured ops, inferred contamination stages), orphaned overrides,
     missing assets.
   * **Companion YAML** and **Diff** (dry‑run against the published companion, if any).
3. Press **Re‑prepare** after corrections (manual overrides are preserved), **Preview** to play the
   staged package in the main player, and **Publish** when validation passes. Publishing a story
   whose document id + revision already exists asks before replacing it; staged work is kept
   under `dialogs/_staging/<id>/` until discarded.

### Route B — CLI

```powershell
$py = ".\.venv\Scripts\python.exe"
& $py -m promptsim.cli prepare  .\incoming\story.md --id my-story --preset natural     # stage + report
& $py -m promptsim.cli prepare  .\incoming\story.md --id my-story --corrections fixes.json   # apply review fixes
& $py -m promptsim.cli diff     .\incoming\story.md --id my-story                      # dry-run vs existing companion
& $py -m promptsim.cli staged                                                           # list staged packages
& $py -m promptsim.cli publish  my-story [--replace]                                    # copy into the library
& $py -m promptsim.cli discard  my-story
& $py -m promptsim.cli validate [.\dialogs] [--strict] [--json]
```

`corrections.json` shape:

```json
{
  "speakers": { "The Oracle": "architect",
                "Scribe": { "id": "scribe", "name": "Scribe", "role": "specialist", "color": "teal" } },
  "events":   { "msg-5e66135e": { "kind": "narration", "hold_ms": 4000 } },
  "sections": { "APPENDIX": { "kind": "dialogue" } },
  "story":    { "deadline": "Friday 17:00" }
}
```

Event ids (`msg-…`, `log-…`, `sec-…`) are a hash of kind + speaker + text plus an occurrence
counter, so they survive re‑preparation and unrelated edits. If a line changes, any override
anchored to it is reported as **orphaned** rather than silently dropped.

### Package layout

```
dialogs/
  <id>.md                        original source (never modified)
  <id>.playback.yaml|.json       companion playback metadata
  <id>.preparation-report.json   optional report copied on publish
  documents/<file>.md            optional real supporting documents
  _staging/<id>/                 work in progress (not discovered by the library)
```

### Markdown conventions recognised by the parser

```markdown
# TITLE
## Subtitle
**Document:** PRJ-XYZ-0001 | **Revision:** 2 | **Status:** DRAFT

### ACT I: SOMETHING HOPEFUL            ← ACT/PART/SCENE/CHAPTER/EPISODE/DAY/INTERLUDE = dialogue
*Monday, 08:00. Optional scene note.*   ← story clock anchor

**Me:** Developer line.
**Primary Agent:** Agent line with **bold**, `code`, ~~strikethrough~~, tables and lists.
**Primary Agent to EconomyCoder:** A directed (delegation) message.
**EconomyCoder:** BLOCKER: anything starting with BLOCKER is flagged.
**Platform Notice:** A system notice.

**[PRIMARY AGENT: PLANNING LOG, MONDAY 08:17]**
*Italic planning-log body.*

**[PLAYBACK: Developer types “draft”, deletes it, types “final”, sends.]**   ← composition (CAD-07)
**[PLAYBACK: Primary Agent thinking, 6 seconds. Status: Retrieving provenance...]**
**[DELEGATE TELEMETRY: CPU inference | 1.8 output tokens/sec | first-token latency 14.2s]**
**[GIT: `main` protected; `feature/x` active]**           ← sidebar event (structure via companion)
**[VISUAL CUE: EconomyCoder now uses UnifrakturCook throughout.]**  ← contamination stage
**[MODEL CARD REVEAL: CodeSquire-0.3B-Open. Fields appear one at a time.]**
### CodeSquire-0.3B-Open: Model Card    ← card block; `**Key:** value` lines are fields
**Original purpose:** ~~General-purpose code generator~~
**[PLAYBACK: Pause 2 seconds. Final field appears without correction.]**  ← field group break
**Capabilities:** **Coding Specialist** *(legacy field, not updated)*
**[MODEL CARD: Dismissed. Conversation resumes.]**
**[SESSION TERMINATED]**

### FINAL REPORT                         ← other headings = formal report sections
```

Recognised speakers: `Me`/`Developer`, `Primary Agent`, `EconomyCoder`/`Delegate Agent`,
`Architecture Agent`, `CodeSquire`, `Platform Notice`/`System`. Unknown labels are kept as
narration and reported rather than discarded. Directions are heuristically resolved and shown
in the preparation report; the generated companion makes every proposal explicit and editable.

### Companion metadata schema

See [`dialogs/REV20.playback.yaml`](dialogs/REV20.playback.yaml) for a complete example and
[`dialogs/REV12.playback.json`](dialogs/REV12.playback.json) for a minimal one.

```yaml
story:
  title: "My Story"            # overrides the H1
  order: 1                     # library ordering (then filename)
  hidden: false
  project: "Project Atlas"
  preset: natural              # natural | fast_preview | dramatic | custom
  credits_limit: 8000
  deadline: "Friday 17:00"
  acceptance_total: 6
  deliverables: [CSV export, Release archive]
  git: { default_branch: main, branches: { main: { protected: true } } }   # optional initial repo

speakers:                      # override or add participants
  squire: { thinking_labels: ["CodeSquire is consulting the royal charter..."] }
  oracle: { name: Oracle, aliases: [The Oracle], role: specialist, color: teal, cps: [60, 90],
            model: Oracle-1, cost_per_1k: 5, tokens_per_sec: 12, first_token_ms: [800, 1500], font: fraktur }

sections:                      # per-heading task/stage labels and report styling
  "ACT I: SOMETHING HOPEFUL": { task: "CSV export", stage: "Delegation" }
  "FINAL REPORT": { kind: report, speaker: EconomyCoder, presentation: ledger }

timing: { type_cap_ms: 9000, slow_type_cap_ms: 10000, first_token_cap_ms: 4000, think_cap_ms: 12000 }

documents:                     # real files the viewer may open (must exist)
  - { filename: PRJ-XYZ-QA-0001.md, path: documents/PRJ-XYZ-QA-0001.md, type: Report, revision: "00", status: Complete }

events:
  # Match by id (stable), or speaker/kind/title/contains/starts_with/section/line/index (+ occurrence).
  - match: { id: msg-5e66135e }
    set:
      think_ms: 8000                      # also wait_ms, prepare_ms, type_ms, hold_ms, cps
      complexity: investigation           # none|simple|technical|architectural|investigation|absurd
      thinking_label: "Primary Agent is compiling the budget report..."
      narrative_think_s: 18               # fictional thinking time shown on the indicator (presentation capped)
      tokens_per_sec: 1.6                 # fictional cadence (CAD-01/02); first_token_ms: 14200 (CAD-03)
      compose:                            # human composition (CAD-06/07); only the final text is "sent"
        steps:
          - { op: type, text: "just fix the damn thing," }
          - { op: pause, ms: 900 }
          - { op: erase }
          - { op: type, text: "Please correct the mapping only." }
      presentation: deterioration         # budget | deliverables | confidence | benchmark | deadpan | quiet | deterioration
      git:                                # structured ops for a git_event (fictional, never real git)
        - { op: rename_branch, from: main, to: main-old }
        - { op: branch, name: master, from: main-old }
        - { op: rename_tag, from: v4.2.18, to: v4.2.18-FINAL-ROYAL }
        - { op: merge, into: house/atlas-unified, from: [a, b], files_changed: 17, verified: false }
        - { op: set, badge: "MERGE COMPLETE", badge_level: ok, release_status: "RELEASE VALIDATION BLOCKED" }
    state:                                # authoritative diagnostics after this event
      tokens_premium: 126000
      tokens_delegate: 320000
      credits_used: 5680                  # or credits_remaining; jump: true applies the delta here
      contamination: 2                    # 0 normal … 3 full UnifrakturCook for EconomyCoder
      blockers: ["..."]
      deliverables: { "CSV export": 15 }

  - insert: after                         # playback-only events: activity, document, file_change,
    match: { speaker: EconomyCoder, contains: "matrix" }          # model_change, system, narration,
    event: { kind: document, filename: PRJ-XYZ-CM-MTX-0063-REV00.md }   # telemetry, git_event, model_card
```

Git op vocabulary: `init`, `branch`, `commit`, `rename_branch`, `delete_branch`, `tag`, `rename_tag`,
`move_tag`, `merge`, `cherry_pick`, `set`, `connect`, `block`, `note`. Ops that reference an
unknown branch or tag are validation errors ("Git‑event dependencies").

### How the economics and clocks work

Three clocks are modelled separately:

* **Human composition** — characters typed, deleted and retyped from `compose` steps, timed at
  the developer's characters/sec. The transient draft lives in the compose area; only the final
  text becomes a chat entry.
* **AI generation** — thinking → first‑token latency → output cadence. Fictional telemetry
  (`tokens_per_sec`, `first_token_s`, generation seconds) comes from the speaker profile or
  authored `[DELEGATE TELEMETRY: …]` lines and is displayed as such; presentation durations are
  **compressed** by caps (`first_token_cap_ms` 4 s, `slow_type_cap_ms` 10 s, `think_cap_ms` 12 s) so
  nobody waits four real minutes (CAD‑10). Telemetry is scoped to its act/interlude.
* **Narrative time** — scene markers, planning‑log timestamps and `story_time` values anchor the
  story clock; the deadline countdown follows.

Token and credit counters grow at natural rates and are interpolated to hit companion `state`
anchors exactly, never double counting (CAD‑11).

**Cadence defaults** (speaker profiles): Primary Agent 48 tok/s, first token 0.35–0.8 s ·
EconomyCoder 11 tok/s, 0.9–1.8 s (REV20's CPU interlude authors 1.4–2.1 tok/s and 11.8–14.2 s) ·
Architecture Agent 40 tok/s · CodeSquire 4.5 tok/s, 1.5–3 s.

**Director's Mode** (header → *Director*) exposes five presentation multipliers — human typing,
AI generation, first‑token latency, thinking pauses, dramatic timing (0–3×). They rescale the
timeline while keeping the current event and phase fraction; authored telemetry is never
rewritten. Playback speed (0.5–4×) additionally scales the whole clock.

### CodeSquire typography

CodeSquire's nameplate, dialogue and planning logs use **UnifrakturCook** (bundled at
`promptsim/static/fonts/UnifrakturCook-Bold.ttf`, SIL Open Font License 1.1 — see `OFL.txt` and
`FONTLOG.txt` alongside; no runtime font fetching). Inline code, filenames, hashes, tables and
diagnostic values stay in the UI/monospace fonts. The **Plain CodeSquire text** toggle renders
body text in the standard font while keeping the fraktur nameplate. If the font file is missing
the CSS falls back to Old English Text MT / Georgia.

After the corrupted instruction snapshot, EconomyCoder's messages acquire the styling in
authored stages (`contamination` 1 → gold accent, 2 → fraktur first line + nameplate note,
3 → full fraktur) driven by `[VISUAL CUE: …]` lines or `state.contamination`; the speaker label
never changes and seeking restores the right stage. The CodeSquire model card is a timed
`model_card` event: fields reveal progressively in an overlay (complete at once in reduced
motion), the struck‑through original purpose is preserved, and the card stays pinned in the
diagnostics panel after it is dismissed. Seeking before the reveal hides it again.

---

## Project structure

```
promptsim/
  __init__.py        version
  __main__.py        python -m promptsim
  config.py          environment-driven settings
  speakers.py        participant registry (aliases, colours, typing speeds, model costs)
  models.py          StoryTime, Problem, RawEvent, ParsedStory
  parser.py          tolerant Markdown dialogue parser
  metadata.py        companion playback file loading, validation and application
  timeline.py        deterministic timeline compiler (timing, story clock, economics, snapshots)
  playback.py        reference playback model (virtual clock projection, Director scaling, draft projection)
  compose.py         human-composition heuristics and step timing (CAD-06/07)
  gitsim.py          deterministic fictional Git state machine (no real git)
  prepare.py         prepare/stage/diff/publish workflow and preparation reports
  library.py         story discovery, packaging, validation, safe document access
  main.py            FastAPI app, playback and authoring routes
  cli.py             `validate`, `prepare`, `diff`, `staged`, `publish`, `discard`
  static/
    index.html       three-panel layout
    css/app.css      dark/light themes, participant identities, cards, reduced motion
    js/engine.js     browser playback engine (mirrors playback.py)
    js/typing.js     seeded, punctuation-aware typing schedule
    js/markdown.js   small safe Markdown renderer
    js/render.js     event DOM builders and progressive reveal
    js/app.js        controller: library, loop, controls, diagnostics, compose area, Director's Mode,
                     model-card overlay, Prepare Story drawer
    fonts/           UnifrakturCook-Bold.ttf + OFL.txt + FONTLOG.txt
    img/logo.png     crest shown in the header and used as favicon (copy of ./logo.png)
dialogs/             content directory (stories, companions, documents/, _staging/)
run.ps1 / run.sh             local launch scripts (venv, install, optional tests, server, browser)
run-docker.ps1 / run-docker.sh   build + run the container (optional bind-mount of dialogs/)
logo.png                     project crest ("Semper prope perfectum")
tests/               pytest suite; tests/js/ holds node --test suites
```

### HTTP API

| Route | Description |
|---|---|
| `GET /` | The application |
| `GET /api/health` | Liveness |
| `GET /api/stories` | Story summaries (including invalid ones with diagnostics) |
| `GET /api/stories/{id}` | Compiled timeline: story meta, speakers, events with timing and state snapshots |
| `GET /api/stories/{id}/validate` | Diagnostics for one story |
| `GET /api/stories/{id}/documents/{filename}` | A declared supporting document (only files listed in the companion, inside the content dir) |
| `POST /api/prepare` | Stage a Markdown dialogue `{filename, text, id?, preset?, corrections?, timing?}` |
| `GET /api/staging` · `GET /api/staging/{id}` | Staged packages; detail includes report, events with line refs, source and companion |
| `POST /api/staging/{id}/prepare` | Re-prepare with corrections (manual overrides preserved) |
| `GET /api/staging/{id}/timeline` · `GET /api/staging/{id}/diff` | Preview timeline; dry-run diff against the published companion |
| `POST /api/staging/{id}/publish` `{replace}` · `DELETE /api/staging/{id}` | Publish (409 on duplicate revision unless `replace`) / discard |

Story ids come from filenames and must match `[A-Za-z0-9][A-Za-z0-9._-]*`; lookups go
through the discovered map only, so no request can be turned into an arbitrary path.

---

## Tests

```powershell
.\.venv\Scripts\python.exe -m pytest        # 95 tests: parsing, directives, compose, cadence, git, model card, prepare/publish, API, CLI
node --test tests/js/                        # 17 tests: browser engine, Director scaling, compose projection, markdown, typing
```

---

## Design notes

* **Single authoritative clock.** Playback is a pure projection of one virtual
  position onto a pre-compiled timeline. Play advances the position by
  `real_elapsed × speed`; pause stops it; skip/next/previous/seek move it. The
  DOM is reconciled from the projection each frame, so there are no per-message
  timers to orphan and seeking in either direction is exact.
* **Story state is separate from presentation.** The server compiles timing and a
  full diagnostics snapshot per event; the browser only decides how to show it.
* **Original story files are never modified.** All playback behaviour lives in
  companion files; the Markdown is read-only input.
* **Accessibility.** No audio. Every state has visible text. Keyboard shortcuts,
  focus styles, ARIA roles on the log/toolbar/listbox, `prefers-reduced-motion`
  support plus an explicit toggle that replaces character animation with paced
  complete-message presentation.

## Known limitations

* The deterministic typing variation is generated in the browser from a seeded PRNG;
  the Python reference model exposes typing progress as a linear fraction only.
* Composition sequences inferred from prose directions are heuristics; anything below
  high confidence is flagged in the preparation report and should be authored explicitly.
* `[GIT: …]` lines only log their text until structured ops are added in the companion;
  the preparation report lists each one.
* The Prepare Story UI edits speaker mappings and event types; other overrides are made in
  the generated companion YAML (or via `--corrections` JSON).
* Supporting documents are served as Markdown downloads; there is no in-app viewer.
* Story files are re-scanned on each request based on directory mtimes, which is
  appropriate for local use but not tuned for very large content directories.
