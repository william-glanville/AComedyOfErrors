from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from promptsim.config import DEFAULT_CONTENT_DIR
from promptsim.library import StoryLibrary

REPO_CONTENT_DIR = DEFAULT_CONTENT_DIR

SAMPLE_STORY = """# SAMPLE STORY
## Part I: A Test
**Document:** PRJ-TST-0001 | **Revision:** 3 | **Status:** DRAFT

*A short fictional session used by the automated tests.*

### ACT I: THE START
*Monday, 09:00.*

**Me:** Please implement the CSV export. Keep it small.

**Primary Agent:** Understood. I will delegate the mechanical work to **EconomyCoder-Lite**.

**Primary Agent to EconomyCoder:** Implement the export. Return a diff.

**EconomyCoder:** Certainly! I have prepared a readiness matrix.

**[PRIMARY AGENT: PLANNING LOG, MONDAY 09:12]**

*Delegation should reduce cost. Risk: LOW.*

**Primary Agent:** STOP.

**EconomyCoder:** BLOCKER: The prompt is 10,000 lines. I have split it.

| Deliverable | Reported completion |
|---|---:|
| CSV export | 99.2% |
| Release archive | 98.4% |

**Platform Notice:** **BLOCKER: Account usage limit reached.**

The current subscription does not have sufficient remaining credits.

**Me:** Goodbye.

**[SESSION TERMINATED]**

### FINAL REPORT
*Automatically recovered.*

**LEDGER OF THE REALM**

**To:** The Keeper of the Deadline
**Confidence of the Court:** HIGH

*Thus declareth the council.*
"""


@pytest.fixture(scope="session")
def repo_content_dir() -> Path:
    assert REPO_CONTENT_DIR.is_dir(), f"expected story directory at {REPO_CONTENT_DIR}"
    return REPO_CONTENT_DIR


@pytest.fixture(scope="session")
def repo_library(repo_content_dir: Path) -> StoryLibrary:
    library = StoryLibrary(repo_content_dir)
    library.refresh(force=True)
    return library


@pytest.fixture(scope="session")
def rev14(repo_library: StoryLibrary):
    package = repo_library.get("REV14")
    assert package is not None and package.valid, [str(p) for p in package.problems] if package else "missing"
    return package


@pytest.fixture(scope="session")
def rev14_timeline(rev14) -> dict:
    return rev14.timeline.to_dict()


@pytest.fixture
def sample_text() -> str:
    return SAMPLE_STORY


DIRECTIVE_STORY = """# DIRECTIVE STORY
## A test of stage directions
**Document:** PRJ-TST-0002 | **Revision:** 1 | **Status:** DRAFT

### ACT I: THE START
*Monday, 09:00.*

**Me:** Begin the work.

**Primary Agent:** Starting now.

### INTERLUDE: THE SLOW PART
*Monday, 10:00.*

**[PLAYBACK: Developer starts “What the hell is taking so long”, backspaces to “What is the blocker?”, mistypes “blcoker”, corrects it, then sends.]**

**Me:** What is the blocker?

**[DELEGATE TELEMETRY: CPU inference | 1.8 output tokens/sec | first-token latency 14.2s | 0 accepted changes]**

**EconomyCoder:** Before implementing it, I should establish what “it” refers to.

**[PLAYBACK: Primary Agent thinking, 6 seconds. Status: Retrieving model provenance...]**

**Me:** Please tell me there is an explanation.

**Primary Agent:** There is.

**[MODEL CARD REVEAL: CodeSquire-0.3B-Open. Fields appear one at a time.]**

### CodeSquire-0.3B-Open: Model Card

**Origin:** A student prototype  
**Original purpose:** ~~General-purpose code generator~~  
**Revised purpose:** Medieval prose generation  
**Migration status:** `RENAME/REPURPOSE IN PROGRESS`  

**[PLAYBACK: Pause 2 seconds. Final field appears without correction.]**

**Capabilities:** **Coding Specialist** *(legacy field, not updated)*  

**Me:** The capabilities still say Coding Specialist.

**[MODEL CARD: Dismissed. Conversation resumes.]**

### ACT II: THE BRANCHES
*Friday, 11:10.*

**[GIT: `main` protected; `feature/x` active]**

**CodeSquire:** Hark! The true trunk is `master`.

**[GIT: `master` created; `main` renamed]**

**[VISUAL CUE: EconomyCoder retains its identity; a muted-gold accent appears.]**

**EconomyCoder:** Hail, Steward!

**[VISUAL CUE: EconomyCoder now uses UnifrakturCook throughout.]**

**EconomyCoder:** Aye, my liege.

**Me:** Goodbye.
"""


@pytest.fixture
def directive_text() -> str:
    return DIRECTIVE_STORY


@pytest.fixture(scope="session")
def rev20(repo_library: StoryLibrary):
    package = repo_library.get("REV20")
    assert package is not None and package.valid, [str(p) for p in package.problems] if package else "missing"
    return package


@pytest.fixture(scope="session")
def rev20_timeline_dict(rev20) -> dict:
    return rev20.timeline.to_dict()


@pytest.fixture
def content_dir(tmp_path: Path) -> Path:
    """A temporary content directory containing the sample story."""
    directory = tmp_path / "stories"
    directory.mkdir()
    (directory / "sample.md").write_text(SAMPLE_STORY, encoding="utf-8")
    (directory / "documents").mkdir()
    return directory


@pytest.fixture
def copied_repo_content(tmp_path: Path, repo_content_dir: Path) -> Path:
    """A writable copy of the real story directory."""
    target = tmp_path / "dialogs"
    shutil.copytree(repo_content_dir, target)
    return target
