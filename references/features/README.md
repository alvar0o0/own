# Feature Map — `own`

Global check: `./control-app doctor && ./control-app test`

| Feature | Module | Verification | Status |
| :--- | :--- | :--- | :--- |
| Socratic verification-engineering tutor (contract-first syllabus, anti-syntax, predict/run, defend, auto-save) | `skills/own/SKILL.md` | `./control-app doctor` (frontmatter + local install) | ✅ v0.1 |
| Per-repo ownership state: subskills 0–5 with evidence, computed repo level 0–3 (`Black box · Operator · Verifier · Author`), notes, next steps | `own.py` `init/show/skill/focus/note/author/scan` | `tests/test_own.py::LevelTests`, `RepoTests.test_skill_rules`, `test_notes` | ✅ v0.1 |
| Config auto-detection for Python repos (`uv`, `pytest`, stdlib `unittest`) | `own.py` `detect_config` | `tests/test_own.py::ConfigTests` | ✅ v0.1 |
| Token mutations (comparisons, binary arithmetic, boolean logic, numeric constants, `not`) and guard removals (`if …: raise`) | `own.py` `token_mutations/guard_mutations` | `tests/test_own.py::MutationTests` | ✅ v0.1 |
| Verification gap drill (`drill gap`): finds a surviving mutant in a clean `git worktree`; `drill check` enforces test-only edits, clean=PASS and mutated=FAIL; `drill dismiss` rejects equivalent mutants | `own.py` `drill gap/test/check/dismiss/abandon/list` | `RepoTests.test_drill_gap_solve_flow`, `test_drill_gap_dismiss_flow` | ✅ v0.1 |
| Classic break-and-fix drill (`drill new`) in an isolated `git worktree`, required clean baseline, bytecode cache disabled, 4-step hints | `own.py` `drill new/test/hint/check/reveal/abandon/list` | `RepoTests.test_drill_solve_flow`, `test_drill_reveal_and_gaps` | ✅ v0.1 |
| Surviving test gaps log | `own.py` `gaps` | Recorded automatically during `drill new` and `drill gap` | ✅ v0.1 |

## User Flow

Invoke `own` in your coding agent → `show` (or `init` + syllabus from repo contracts + quick diagnostic) → predict & run observable behavior → `drill gap` (hunt real verification gaps in `~/own-drills/<id>`) → `drill check` (clean=PASS, mutated=FAIL) → `Defend` + `author` → updated `<repo>/.own/state.json` committed with the repo.
