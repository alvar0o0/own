# own

> Agents write the code. Tests check if it passes. **`own`** tracks whether you actually own what was built.

`own` is an Agent Skill + zero-dependency Python CLI for taking real ownership of a repo built by coding agents.

Instead of quizzing you on syntax line by line, it focuses on **Verification Engineering**:
- Builds a syllabus from your repo's existing docs, CLI, and test suite (whatever you have — `README`, specs, scripts, tests).
- Makes you **predict observable behavior** before running commands.
- Runs **deterministic test-gap drills (`drill gap`)** in an isolated copy of your repo (a `git worktree` — your real files are never touched): it finds a real code change your tests missed, and asks you to close the gap — by hand or by directing an agent. The test suite is the judge, never an LLM.
- Saves your progress in `<repo>/.own/state.json`, so it travels with the repo.

## Why I built this

I built a working project in an overnight agent run, and the next morning I wanted to deeply understand what had been built — in a smart way, without sitting down to read every file line by line.

I started from Jane Street's [`socratic-tutor`](https://github.com/janestreet/agent_skills) and adapted it for agent-built repos: less syntax quizzing, more contracts, observable behavior, and deterministic drills judged by the repo's own test suite.

## See it in action

Running `own` on itself caught a real blind spot in its own test suite — if worktree cleanup stopped tolerating missing/unregistered directories (`check=False` → `check=True`), all 18 tests still passed:

```text
$ python3 skills/own/scripts/own.py drill gap .
Verification drill ready: own-gap-1219-195931
Isolated copy (clean repo): ~/own-drills/own-gap-1219-195931

The current test suite did NOT catch this change (boolean logic):
  skills/own/scripts/own.py:512 in `remove_worktree`: `False` → `True`
     511: def remove_worktree(root: Path, wt: Path) -> None:
  >  512:     git(root, "worktree", "remove", "--force", str(wt), check=False)
     513:     if wt.exists():
     514:         shutil.rmtree(wt, ignore_errors=True)
```

After adding a test for missing/orphan worktrees inside `~/own-drills/own-gap-1219-195931/tests/` (by hand or by directing an agent):

```text
$ python3 skills/own/scripts/own.py drill check own-gap-1219-195931
✅ Gap closed. Your test passes on clean code and fails when the rule breaks:
  ERROR: test_remove_worktree_ignores_missing_or_unregistered_path (...)
  FAILED (errors=1)
recorded in .own/state.json  (0 hints)
```

## Install

Works with any agent harness that supports the [Agent Skills](https://agentskills.io) format (Claude Code, Codex, Antigravity, OpenCode, Cursor, etc.).

**Option 1 — Universal CLI (recommended):**

```bash
npx skills add alvar0o0/own
```

**Option 2 — Manual clone (no Node required):**

```bash
git clone https://github.com/alvar0o0/own.git ~/own
~/own/control-app install
~/own/control-app doctor
```

`./control-app install` symlinks `skills/own` into any local agent skill directories it finds (`~/.claude/skills`, `~/.gemini/config/skills`, `~/.codex/skills`, `~/.config/opencode/skills`, `~/.agents/skills`), or pass a custom path: `./control-app install /path/to/skills`.

**Requirements:** Python 3.11+ (stdlib only, no pip packages) and `git`.

> **Current scope (v0.1):** mutation drills currently support **Python repos** (`pytest`, `uv`, or stdlib `unittest`). The Socratic tutor and state tracking work on any repo.

## Usage

Open your coding agent inside any repo and say:

> *"own: I want to take ownership of this repo"* or *"continue own"*

The tutor handles the CLI calls for you, or you can run `scripts/own.py` directly:

```bash
OWN="python3 skills/own/scripts/own.py"
```

| Command | What it does |
| :--- | :--- |
| `$OWN init <repo> --target N` | Creates `<repo>/.own/state.json` with target level 0–3 |
| `$OWN show [repo]` · `$OWN scan` | Shows one repo's ownership map · table of all repos |
| `$OWN drill gap <repo> [--file X]` | Finds a mutation the test suite missed and opens an isolated `git worktree` |
| `$OWN drill check <id>` | Verifies test-only edits, `clean = PASS`, and `mutated = FAIL` |
| `$OWN drill dismiss <id> --reason "…"` | Dismisses an equivalent mutant / non-contract gap |
| `$OWN drill new <repo> [--file X]` | *(Optional)* Injects 1 bug that breaks tests so you can hunt and fix it |
| `$OWN gaps <repo>` | Lists surviving mutations recorded in the repo |

### Ownership levels (computed, never set manually)

| Level | Name | Requirement |
| :---: | :--- | :--- |
| **0** | Black box | Starting point |
| **1** | Operator | All subskills ≥ 2 (contracts, E2E flow, verification commands) |
| **2** | Verifier | All subskills ≥ 3 + ≥ 3 solved drills (`gap` or `fix`) |
| **3** | Author | All subskills ≥ 4 + defended spec/verification (`$OWN author`) |

Not every repo needs level 3. Pick the target that makes sense for that repo, and stop once you hit it.

## Where files live

```text
skills/own/                  the Agent Skill (SKILL.md + scripts/own.py)
<repo>/.own/state.json       your progress in THAT repo (commit it)
~/own-drills/<id>/           isolated git worktree per drill (deleted on close)
~/.local/state/own/          local drill metadata and secrets
```

## Development & checks

```bash
./control-app doctor && ./control-app test
```

## License & credits

MIT License — see [LICENSE](./LICENSE).

The teaching rules in `skills/own/SKILL.md` are adapted from Jane Street's [`socratic-tutor`](https://github.com/janestreet/agent_skills) (MIT). See [NOTICE](./NOTICE).
