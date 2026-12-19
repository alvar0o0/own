#!/usr/bin/env python3
"""own — take ownership of repos built by agents.

Two pieces, zero external dependencies (Python 3.11+ stdlib):
  * per-repo ownership state in <repo>/.own/state.json (subskills 0-5, computed repo
    level 0-3, misconceptions, next steps, drills);
  * deterministic drills in an isolated git worktree: hunt surviving test gaps
    (`drill gap`) or debug injected bugs (`drill new`). The test suite is the judge,
    never an LLM.
"""
from __future__ import annotations

import argparse
import ast
import io
import json
import keyword
import os
import random
import shutil
import subprocess
import sys
import time
import tokenize
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path

STATE_DIR = ".own"
STATE_FILE = "state.json"
LEVEL_NAMES = {0: "Black box", 1: "Operator", 2: "Verifier", 3: "Author"}
SKILL_SCALE = "0 unknown · 1 heard of · 2 follows · 3 with help · 4 solo · 5 teaches"
DRILLS_FOR_VERIFIER = 3
DRILLS_FOR_MECHANIC = DRILLS_FOR_VERIFIER
GAP_PRIORITY_KINDS = ("guard", "compare", "logic", "not")
HINT_STEPS = ("change kind", "file", "function", "line")
KIND_LABEL = {
    "compare": "comparison",
    "arith": "arithmetic",
    "logic": "boolean logic",
    "const": "numeric constant",
    "not": "negation",
    "guard": "removed guard",
}


def data_home() -> Path:
    return Path(os.environ.get("OWN_HOME", Path.home() / ".local/state/own"))


def drills_home() -> Path:
    return Path(os.environ.get("OWN_DRILLS", Path.home() / "own-drills"))


def now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def die(msg: str, code: int = 1) -> None:
    print(f"own: {msg}", file=sys.stderr)
    sys.exit(code)


def git(cwd: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    r = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True)
    if check and r.returncode != 0:
        die(f"git {' '.join(args)} failed:\n{r.stderr.strip()}")
    return r


def repo_root(path: str | Path) -> Path:
    r = git(Path(path).expanduser(), "rev-parse", "--show-toplevel", check=False)
    if r.returncode != 0:
        die(f"{path} is not a git repo")
    return Path(r.stdout.strip())


# --------------------------------------------------------------------------- state

def state_path(root: Path) -> Path:
    return root / STATE_DIR / STATE_FILE


def load_state(root: Path) -> dict:
    p = state_path(root)
    if not p.exists():
        die(f"{root.name} has no {STATE_DIR}/{STATE_FILE}. Start with: own.py init {root} --target N")
    return json.loads(p.read_text())


def compute_level(st: dict) -> int:
    skills = st.get("subskills", [])
    if not skills:
        return 0
    low = min(s["level"] for s in skills)
    solved = sum(1 for d in st.get("drills", []) if d.get("result") == "solved")
    if low >= 4 and st.get("authored_feature"):
        return 3
    if low >= 3 and solved >= DRILLS_FOR_VERIFIER:
        return 2
    if low >= 2:
        return 1
    return 0


def save_state(root: Path, st: dict) -> None:
    st["updated"] = now()
    st["level"] = compute_level(st)
    p = state_path(root)
    p.parent.mkdir(exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(st, indent=2, ensure_ascii=False) + "\n")
    os.replace(tmp, p)


def _uses_pytest(root: Path) -> bool:
    if (root / "pytest.ini").exists() or (root / "conftest.py").exists() or (root / "tests" / "conftest.py").exists():
        return True
    pyproj = root / "pyproject.toml"
    if pyproj.exists():
        try:
            return "pytest" in pyproj.read_text()
        except OSError:
            return False
    return False


def detect_config(root: Path) -> dict:
    cfg: dict = {"test_cmd": [], "pytest": False, "src": []}
    py = "python3" if shutil.which("python3") else sys.executable
    if (root / "uv.lock").exists():
        cfg["test_cmd"] = ["uv", "run", "--quiet", "pytest", "-p", "no:cacheprovider"]
        cfg["pytest"] = True
    elif _uses_pytest(root):
        cfg["test_cmd"] = [py, "-m", "pytest", "-p", "no:cacheprovider"]
        cfg["pytest"] = True
    elif (root / "tests").is_dir():
        cfg["test_cmd"] = [py, "-m", "unittest", "discover", "-s", "tests", "-q"]
        cfg["pytest"] = False
    elif (root / "pyproject.toml").exists():
        cfg["test_cmd"] = [py, "-m", "pytest", "-p", "no:cacheprovider"]
        cfg["pytest"] = True
    cfg["src"] = ["src"] if (root / "src").is_dir() else ["."]
    return cfg


def find_skill(st: dict, sid: str) -> dict:
    for s in st["subskills"]:
        if s["id"] == sid:
            return s
    die(f"unknown subskill {sid}. Available: {', '.join(s['id'] for s in st['subskills']) or '(none)'}")
    raise AssertionError


def bar(value: int, total: int) -> str:
    return "█" * value + "░" * (total - value)


def render(root: Path, st: dict) -> str:
    lvl, target = st["level"], st["target_level"]
    skills = st.get("subskills", [])
    pct = round(100 * sum(s["level"] for s in skills) / (5 * len(skills))) if skills else 0
    solved = sum(1 for d in st.get("drills", []) if d.get("result") == "solved")
    out = [
        f"{root.name}   level {lvl} {LEVEL_NAMES[lvl]}  →  target {target} {LEVEL_NAMES[target]}"
        + ("   ✅ target reached" if lvl >= target else ""),
        f"subskills ({SKILL_SCALE})",
        f"{'':<46}overall {bar(round(pct / 10), 10)} {pct}%",
        "-" * 66,
    ]
    for s in skills:
        mark = "  <- focus" if s.get("focus") else ""
        out.append(f"  {s['id']}. {s['name'][:40]:<40} [{bar(s['level'], 5)}] {s['level']}/5{mark}")
    if not skills:
        out.append("  (no subskills yet: the tutor builds the syllabus in your first session)")
    out.append("-" * 66)
    out.append(f"solved drills: {solved}  ·  open test gaps: {len(st.get('test_gaps', []))}")
    if st.get("misconceptions"):
        out.append("watch out for:")
        out += [f"  - {m['text']}" for m in st["misconceptions"][-5:]]
    if st.get("next"):
        out.append("next steps:")
        out += [f"  {i}. {n}" for i, n in enumerate(st["next"], 1)]
    return "\n".join(out)


def cmd_init(a) -> None:
    root = repo_root(a.repo)
    if state_path(root).exists() and not a.force:
        die(f"{root.name} already has state. Use --force to reset it.")
    st = {
        "version": 1,
        "repo": root.name,
        "target_level": a.target,
        "level": 0,
        "created": now(),
        "config": detect_config(root),
        "subskills": [],
        "misconceptions": [],
        "covered": [],
        "next": [],
        "drills": [],
        "test_gaps": [],
        "authored_feature": None,
        "history": [{"date": now(), "event": f"init target={a.target}"}],
    }
    save_state(root, st)
    print(render(root, st))
    print(f"\ndetected config: {json.dumps(st['config'], ensure_ascii=False)}")


def cmd_show(a) -> None:
    root = repo_root(a.repo)
    print(render(root, load_state(root)))


def cmd_skill_add(a) -> None:
    root = repo_root(a.repo)
    st = load_state(root)
    if any(s["id"] == a.id for s in st["subskills"]):
        die(f"subskill {a.id} already exists")
    st["subskills"].append({"id": a.id, "name": a.name, "level": 0, "focus": False, "evidence": []})
    save_state(root, st)
    print(f"+ {a.id}. {a.name}")


def cmd_skill_set(a) -> None:
    root = repo_root(a.repo)
    st = load_state(root)
    s = find_skill(st, a.id)
    if not 0 <= a.level <= 5:
        die("level must be between 0 and 5")
    if a.level > s["level"] + 1 and not a.diagnostic:
        die(f"{a.id} is at {s['level']}: move up 1 level at a time. For initial placement use --diagnostic.")
    if not a.evidence.strip():
        die("every level change needs concrete evidence (--evidence)")
    s["evidence"].append({"date": now(), "from": s["level"], "to": a.level, "text": a.evidence})
    before = compute_level(st)
    s["level"] = a.level
    st["history"].append({"date": now(), "event": f"{a.id} {s['evidence'][-1]['from']}→{a.level}"})
    save_state(root, st)
    after = st["level"]
    print(f"{a.id}: {s['evidence'][-1]['from']} → {a.level}")
    if after != before:
        print(f"repo level: {before} {LEVEL_NAMES[before]} → {after} {LEVEL_NAMES[after]}")


def cmd_focus(a) -> None:
    root = repo_root(a.repo)
    st = load_state(root)
    find_skill(st, a.id)
    for s in st["subskills"]:
        s["focus"] = s["id"] == a.id
    save_state(root, st)
    print(f"focus: {a.id}")


def cmd_note(a) -> None:
    root = repo_root(a.repo)
    st = load_state(root)
    if a.kind == "next":
        if a.clear:
            st["next"] = []
        if a.text:
            st["next"].append(a.text)
    elif a.text:
        key = "misconceptions" if a.kind == "misconception" else "covered"
        st[key].append({"date": now(), "text": a.text})
    else:
        die("missing text")
    save_state(root, st)
    print(f"note saved ({a.kind})")


def cmd_author(a) -> None:
    root = repo_root(a.repo)
    st = load_state(root)
    st["authored_feature"] = {"date": now(), "evidence": a.evidence}
    save_state(root, st)
    print(render(root, st))


def cmd_scan(a) -> None:
    base = Path(a.root).expanduser()
    rows = []
    for p in sorted(base.glob(f"*/{STATE_DIR}/{STATE_FILE}")):
        st = json.loads(p.read_text())
        skills = st.get("subskills", [])
        pct = round(100 * sum(s["level"] for s in skills) / (5 * len(skills))) if skills else 0
        solved = sum(1 for d in st.get("drills", []) if d.get("result") == "solved")
        rows.append((st["repo"], st["level"], st["target_level"], pct, solved, st.get("updated", "")[:10]))
    if not rows:
        print(f"no repos with {STATE_DIR}/{STATE_FILE} under {base}")
        return
    print(f"{'repo':<28}{'level':<16}{'target':<14}{'overall':>8}{'drills':>8}  updated")
    for name, lvl, tgt, pct, solved, upd in rows:
        done = " ✅" if lvl >= tgt else ""
        print(f"{name:<28}{lvl} {LEVEL_NAMES[lvl]:<14}{tgt} {LEVEL_NAMES[tgt]:<12}{pct:>7}%{solved:>8}  {upd}{done}")


def cmd_gaps(a) -> None:
    root = repo_root(a.repo)
    st = load_state(root)
    if not st.get("test_gaps"):
        print("no test gaps recorded")
        return
    print("Changes the test suite did NOT catch (good candidates for new tests):")
    for g in st["test_gaps"]:
        print(f"  {g['file']}:{g['line']}  {KIND_LABEL[g['kind']]}: `{g['original']}` → `{g['replacement']}`")


# --------------------------------------------------------------------------- mutations

@dataclass
class Mutation:
    file: str
    line: int
    col: int
    end_line: int
    end_col: int
    original: str
    replacement: str
    kind: str


SWAP_OP = {"<": "<=", "<=": "<", ">": ">=", ">=": ">", "==": "!=", "!=": "==", "+": "-", "-": "+"}
SWAP_NAME = {"and": "or", "or": "and", "True": "False", "False": "True"}
SKIP_MARKERS = ("own: skip", "pragma: no mutate")
_IGNORED = {tokenize.NL, tokenize.COMMENT, tokenize.INDENT, tokenize.DEDENT, tokenize.ENCODING, tokenize.ENDMARKER}
_STR_START = {getattr(tokenize, n) for n in ("FSTRING_START", "TSTRING_START") if hasattr(tokenize, n)}
_STR_END = {getattr(tokenize, n) for n in ("FSTRING_END", "TSTRING_END") if hasattr(tokenize, n)}


def _offset(lines: list[str], line: int, col: int) -> int:
    return sum(len(x) for x in lines[: line - 1]) + col


def apply_mutation(src: str, m: Mutation) -> str:
    lines = src.splitlines(keepends=True)
    a, b = _offset(lines, m.line, m.col), _offset(lines, m.end_line, m.end_col)
    if src[a:b] != m.original:
        raise ValueError(f"text at {m.file}:{m.line} does not match mutation")
    return src[:a] + m.replacement + src[b:]


def _is_operand_end(t: tokenize.TokenInfo | None) -> bool:
    if t is None:
        return False
    if t.type == tokenize.NUMBER:
        return True
    if t.type == tokenize.NAME:
        return not keyword.iskeyword(t.string)
    return t.string in (")", "]", "}")


def token_mutations(src: str, rel: str) -> list[Mutation]:
    try:
        toks = list(tokenize.generate_tokens(io.StringIO(src).readline))
    except (tokenize.TokenError, SyntaxError, IndentationError):
        return []
    lines = src.splitlines()
    sig = [t for t in toks if t.type not in _IGNORED]
    out: list[Mutation] = []
    depth = 0
    for i, t in enumerate(sig):
        if t.type in _STR_START:
            depth += 1
            continue
        if t.type in _STR_END:
            depth -= 1
            continue
        if depth or t.type == tokenize.NEWLINE:
            continue
        row, col = t.start
        if any(mk in lines[row - 1] for mk in SKIP_MARKERS):
            continue
        prev = sig[i - 1] if i > 0 and sig[i - 1].type != tokenize.NEWLINE else None
        nxt = sig[i + 1] if i + 1 < len(sig) and sig[i + 1].type != tokenize.NEWLINE else None
        s = t.string
        if t.type == tokenize.OP and s in SWAP_OP:
            if s in "+-":
                if not _is_operand_end(prev) or (nxt and (nxt.type == tokenize.STRING or nxt.type in _STR_START)):
                    continue
                kind = "arith"
            else:
                kind = "compare"
            out.append(Mutation(rel, row, col, t.end[0], t.end[1], s, SWAP_OP[s], kind))
        elif t.type == tokenize.NAME and s in SWAP_NAME:
            kind = "logic"
            out.append(Mutation(rel, row, col, t.end[0], t.end[1], s, SWAP_NAME[s], kind))
        elif t.type == tokenize.NAME and s == "not":
            if (prev and prev.string == "is") or (nxt and nxt.string == "in") or nxt is None:
                continue
            if nxt.start[0] != row:
                continue
            end_col = nxt.start[1]
            out.append(Mutation(rel, row, col, row, end_col, lines[row - 1][col:end_col], "", "not"))
        elif t.type == tokenize.NUMBER:
            digits = s.replace("_", "")
            if digits.isdigit() and not (len(digits) > 1 and digits.startswith("0")):
                out.append(Mutation(rel, row, col, t.end[0], t.end[1], s, str(int(digits) + 1), "const"))
    return out


def guard_mutations(src: str, rel: str) -> list[Mutation]:
    try:
        tree = ast.parse(src)
    except SyntaxError:
        return []
    lines = src.splitlines()
    out = []
    for node in ast.walk(tree):
        if not (isinstance(node, ast.If) and len(node.body) == 1 and isinstance(node.body[0], ast.Raise) and not node.orelse):
            continue
        r = node.body[0]
        if r.lineno == node.lineno or any(mk in lines[r.lineno - 1] for mk in SKIP_MARKERS):
            continue
        first = lines[r.lineno - 1]
        indent = first[: len(first) - len(first.lstrip())]
        original = "\n".join(lines[r.lineno - 1 : r.end_lineno])
        out.append(Mutation(rel, r.lineno, 0, r.end_lineno, len(lines[r.end_lineno - 1]), original, indent + "pass", "guard"))
    return out


def source_files(root: Path, cfg: dict) -> list[Path]:
    files: set[Path] = set()
    for d in cfg.get("src", ["."]):
        for p in (root / d).rglob("*.py"):
            rel = p.relative_to(root)
            parts = set(rel.parts)
            if parts & {".venv", "venv", "__pycache__", "tests", "test", ".own", "node_modules", "build", "dist"}:
                continue
            if p.name.startswith("test_") or p.name == "conftest.py":
                continue
            files.add(p)
    return sorted(files)


def all_mutations(root: Path, cfg: dict) -> list[Mutation]:
    muts: list[Mutation] = []
    for p in source_files(root, cfg):
        src = p.read_text()
        rel = str(p.relative_to(root))
        for m in token_mutations(src, rel) + guard_mutations(src, rel):
            try:
                ast.parse(apply_mutation(src, m))
            except (SyntaxError, ValueError):
                continue
            muts.append(m)
    return muts


def enclosing_function(src: str, line: int) -> str:
    best = None
    for node in ast.walk(ast.parse(src)):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.lineno <= line <= (node.end_lineno or node.lineno):
            if best is None or node.lineno > best.lineno:
                best = node
    return best.name if best else "(module level)"


# --------------------------------------------------------------------------- drills

def run_tests(cfg: dict, cwd: Path, mode: str, timeout: float = 900) -> tuple[int, str]:
    cmd = list(cfg["test_cmd"])
    if cfg.get("pytest"):
        cmd += ["-q", "-x", "--tb=no"] if mode == "search" else ["-q", "--tb=no", "-rfE"]
    env = dict(os.environ)
    env.pop("VIRTUAL_ENV", None)
    # A cached .pyc can survive a same-size mutation written in the same second
    # (Python checks mtime + size) and run stale code: disable bytecode cache always.
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    for cache in cwd.rglob("__pycache__"):
        if ".venv" not in cache.parts:
            shutil.rmtree(cache, ignore_errors=True)
    try:
        r = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=timeout, env=env)
    except subprocess.TimeoutExpired:
        return 124, "TIMEOUT"
    return r.returncode, r.stdout + r.stderr


def failing_summary(out: str, limit: int = 15) -> str:
    lines = [ln for ln in out.splitlines() if ln.startswith(("FAILED ", "ERROR ", "FAIL: ", "ERROR: "))]
    tail = [ln for ln in out.splitlines() if ln.strip()][-1:] if out.strip() else []
    if not lines:
        return "\n".join(out.strip().splitlines()[-25:])
    shown = lines[:limit]
    extra = [f"  … and {len(lines) - limit} more"] if len(lines) > limit else []
    tail = [t for t in tail if t not in shown]
    return "\n".join([f"  {ln}" for ln in shown] + extra + [f"  {t}" for t in tail])


def meta_path(did: str) -> Path:
    return data_home() / "drills" / f"{did}.json"


def secret_path(did: str) -> Path:
    return data_home() / "secrets" / f"{did}.json"


def write_json(p: Path, obj: dict) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(obj, indent=2, ensure_ascii=False) + "\n")


def load_drill(did: str) -> tuple[dict, dict]:
    if not meta_path(did).exists():
        die(f"unknown drill {did}. Open drills: own.py drill list")
    return json.loads(meta_path(did).read_text()), json.loads(secret_path(did).read_text())


def remove_worktree(root: Path, wt: Path) -> None:
    git(root, "worktree", "remove", "--force", str(wt), check=False)
    if wt.exists():
        shutil.rmtree(wt, ignore_errors=True)
    git(root, "worktree", "prune", check=False)


def record_gaps(root: Path, survivors: list[Mutation]) -> None:
    if not survivors:
        return
    st = load_state(root)
    seen = {(g["file"], g["line"], g["kind"], g["original"]) for g in st["test_gaps"]}
    for m in survivors:
        key = (m.file, m.line, m.kind, m.original)
        if key not in seen:
            st["test_gaps"].append({**asdict(m), "date": now()})
            seen.add(key)
    save_state(root, st)


def _changed_files(wt: Path) -> list[str]:
    r = git(wt, "status", "--porcelain")
    files: list[str] = []
    for ln in r.stdout.splitlines():
        if not ln.strip():
            continue
        path = ln[3:].strip()
        if " -> " in path:
            path = path.split(" -> ", 1)[1]
        files.append(path.strip('"'))
    return files


def _is_test_file(rel: str) -> bool:
    p = Path(rel)
    if set(p.parts) & {"tests", "test"}:
        return True
    return p.name.startswith("test_") or p.name.endswith("_test.py") or p.name == "conftest.py"


def _mutation_key(obj: dict | Mutation) -> tuple[str, int, str, str]:
    if isinstance(obj, Mutation):
        return (obj.file, obj.line, obj.kind, obj.original)
    return (obj["file"], obj["line"], obj["kind"], obj["original"])


def _snippet(root: Path, m: Mutation, context: int = 2) -> str:
    lines = (root / m.file).read_text().splitlines()
    start = max(1, m.line - context)
    end = min(len(lines), m.end_line + context)
    out = []
    for ln in range(start, end + 1):
        mark = ">" if m.line <= ln <= m.end_line else " "
        out.append(f"  {mark} {ln:>4}: {lines[ln - 1]}")
    return "\n".join(out)


def _remove_gap(st: dict, sec: dict) -> None:
    target = _mutation_key(sec)
    st["test_gaps"] = [g for g in st.get("test_gaps", []) if _mutation_key(g) != target]


def cmd_drill_new(a) -> None:
    root = repo_root(a.repo)
    st = load_state(root)
    cfg = st["config"]
    if not cfg.get("test_cmd"):
        die("config.test_cmd is empty in .own/state.json: set how to run tests")
    cands = all_mutations(root, cfg)
    if a.file:
        cands = [m for m in cands if a.file in m.file]
    if a.kind:
        cands = [m for m in cands if m.kind == a.kind]
    if not cands:
        die("no mutation candidates match those filters")
    rng = random.Random(a.seed)
    rng.shuffle(cands)

    did = f"{root.name}-{datetime.now():%m%d-%H%M%S}"
    wt = drills_home() / did
    wt.parent.mkdir(parents=True, exist_ok=True)
    git(root, "worktree", "add", "--detach", str(wt), "HEAD")
    survivors: list[Mutation] = []
    try:
        print(f"preparing isolated copy at {wt} and checking clean baseline…", flush=True)
        t0 = time.time()
        rc, out = run_tests(cfg, wt, "search")
        if rc != 0:
            raise RuntimeError("test suite does NOT pass on clean HEAD. Fix that first:\n" + failing_summary(out))
        timeout = max(60.0, (time.time() - t0) * 5)
        chosen = None
        for m in cands[: a.tries]:
            path = wt / m.file
            src = path.read_text()
            path.write_text(apply_mutation(src, m))
            rc, out = run_tests(cfg, wt, "search", timeout)
            if rc not in (0, 124):
                chosen = m
                break
            path.write_text(src)
            if rc == 0:
                survivors.append(m)
        if chosen is None:
            raise RuntimeError(
                f"none of {min(a.tries, len(cands))} mutations were caught by the test suite. "
                "They were logged as test gaps (own.py gaps)."
            )
        rc, report = run_tests(cfg, wt, "report", timeout)
    except BaseException as e:
        remove_worktree(root, wt)
        record_gaps(root, survivors)
        if isinstance(e, RuntimeError):
            die(str(e))
        raise
    record_gaps(root, survivors)
    meta = {
        "id": did,
        "mode": "fix",
        "repo": str(root),
        "worktree": str(wt),
        "created": now(),
        "started_ts": time.time(),
        "hints": 0,
        "status": "open",
        "failing": failing_summary(report),
    }
    write_json(meta_path(did), meta)
    write_json(secret_path(did), asdict(chosen))
    me = Path(__file__).resolve()
    print(
        f"""
Drill ready: {did}
Isolated copy: {wt}   (your repo is untouched)

ONE small bug was injected into the source code.
These tests are now failing:
{meta['failing']}

Work inside the isolated copy. Commands:
  python3 {me} drill test   {did}    run tests in the copy
  python3 {me} drill hint   {did}    hint ({' → '.join(HINT_STEPS)})
  python3 {me} drill check  {did}    verify your fix and record it
  python3 {me} drill reveal {did}    give up and show the bug"""
    )
    if survivors:
        print(f"\n(note: {len(survivors)} tried mutation(s) slipped past the tests → own.py gaps {root})")


def cmd_drill_gap(a) -> None:
    root = repo_root(a.repo)
    st = load_state(root)
    cfg = st["config"]
    if not cfg.get("test_cmd"):
        die("config.test_cmd is empty in .own/state.json: set how to run tests")
    dismissed = {
        (d["file"], d["line"], d["kind"], d["original"])
        for d in st.get("drills", [])
        if d.get("result") == "dismissed" and all(k in d for k in ("file", "line", "kind", "original"))
    }
    cands = [m for m in all_mutations(root, cfg) if _mutation_key(m) not in dismissed]
    if a.file:
        cands = [m for m in cands if a.file in m.file]
    if a.kind:
        cands = [m for m in cands if m.kind == a.kind]
    if not cands:
        die("no mutation candidates match those filters")
    rng = random.Random(a.seed)
    if a.kind:
        rng.shuffle(cands)
    else:
        hi = [m for m in cands if m.kind in GAP_PRIORITY_KINDS]
        lo = [m for m in cands if m.kind not in GAP_PRIORITY_KINDS]
        rng.shuffle(hi)
        rng.shuffle(lo)
        cands = hi + lo

    did = f"{root.name}-gap-{datetime.now():%m%d-%H%M%S}"
    wt = drills_home() / did
    wt.parent.mkdir(parents=True, exist_ok=True)
    git(root, "worktree", "add", "--detach", str(wt), "HEAD")
    try:
        print(f"preparing isolated copy at {wt} and hunting for a verification gap…", flush=True)
        t0 = time.time()
        rc, out = run_tests(cfg, wt, "search")
        if rc != 0:
            raise RuntimeError("test suite does NOT pass on clean HEAD. Fix that first:\n" + failing_summary(out))
        timeout = max(60.0, (time.time() - t0) * 5)
        chosen = None
        for m in cands[: a.tries]:
            path = wt / m.file
            src = path.read_text()
            path.write_text(apply_mutation(src, m))
            try:
                rc, _ = run_tests(cfg, wt, "search", timeout)
            finally:
                path.write_text(src)
            if rc == 0:
                chosen = m
                break
        if chosen is None:
            raise RuntimeError(
                f"the test suite caught all {min(a.tries, len(cands))} tried changes. "
                "Try another module (--file) or bump --tries."
            )
    except BaseException as e:
        remove_worktree(root, wt)
        if isinstance(e, RuntimeError):
            die(str(e))
        raise

    record_gaps(root, [chosen])
    fn = enclosing_function((root / chosen.file).read_text(), chosen.line)
    meta = {
        "id": did,
        "mode": "gap",
        "repo": str(root),
        "worktree": str(wt),
        "created": now(),
        "started_ts": time.time(),
        "hints": 0,
        "status": "open",
        "function": fn,
    }
    write_json(meta_path(did), meta)
    write_json(secret_path(did), asdict(chosen))
    me = Path(__file__).resolve()
    print(
        f"""
Verification drill ready: {did}
Isolated copy: {wt}   (your repo is untouched; source code is clean)

The current test suite did NOT catch this change ({KIND_LABEL[chosen.kind]}):
  {chosen.file}:{chosen.line} in `{fn}`: `{chosen.original}` → `{chosen.replacement}`
{_snippet(root, chosen)}

Goal: add or strengthen a test in tests/ (by hand or by directing an agent) that:
  1) PASSES on clean code, and
  2) FAILS when this change is applied.
If this change doesn't break any real contract, dismiss it with `drill dismiss`.

Commands:
  python3 {me} drill test    {did}                   run tests on clean copy
  python3 {me} drill check   {did}                   check clean=PASS and mutated=FAIL
  python3 {me} drill dismiss {did} --reason "…"      dismiss (equivalent mutant / not a contract)"""
    )


def cmd_drill_test(a) -> None:
    meta, _ = load_drill(a.id)
    st = load_state(Path(meta["repo"]))
    rc, out = run_tests(st["config"], Path(meta["worktree"]), "report")
    if rc == 0:
        if meta.get("mode") == "gap":
            print("✅ all tests pass on clean code: run `drill check` to verify they catch the gap")
        else:
            print("✅ all tests pass: run `drill check`")
    else:
        print("Failing:\n" + failing_summary(out))


def cmd_drill_hint(a) -> None:
    meta, sec = load_drill(a.id)
    if meta.get("mode") == "gap":
        m = Mutation(**sec)
        print(f"This is a verification drill (the change is already shown): {_reveal_text(m)}")
        return
    m = Mutation(**sec)
    n = min(meta["hints"] + 1, len(HINT_STEPS))
    meta["hints"] = n
    write_json(meta_path(a.id), meta)
    root = Path(meta["repo"])
    if n == 1:
        print(f"hint 1/4 · change kind: {KIND_LABEL[m.kind]}")
    elif n == 2:
        print(f"hint 2/4 · file: {m.file}")
    elif n == 3:
        print(f"hint 3/4 · function: {enclosing_function((root / m.file).read_text(), m.line)}  (in {m.file})")
    else:
        print(f"hint 4/4 · line: {m.file}:{m.line}")


def _close(meta: dict, sec: dict, result: str, extra: dict | None = None) -> None:
    root = Path(meta["repo"])
    st = load_state(root)
    minutes = round((time.time() - meta["started_ts"]) / 60, 1)
    entry = {
        "id": meta["id"],
        "mode": meta.get("mode", "fix"),
        "date": now(),
        "file": sec["file"],
        "line": sec["line"],
        "kind": sec["kind"],
        "original": sec["original"],
        "result": result,
        "minutes": minutes,
        "hints": meta["hints"],
        **(extra or {}),
    }
    st["drills"].append(entry)
    if meta.get("mode") == "gap" and result in ("solved", "dismissed"):
        _remove_gap(st, sec)
    save_state(root, st)
    remove_worktree(root, Path(meta["worktree"]))
    meta["status"] = result
    write_json(meta_path(meta["id"]), meta)
    print(f"recorded in {state_path(root)}  ({minutes} min, {meta['hints']} hints)")


def _reveal_text(m: Mutation) -> str:
    return f"{m.file}:{m.line} ({KIND_LABEL[m.kind]}): `{m.original}` → `{m.replacement}`"


def cmd_drill_check(a) -> None:
    meta, sec = load_drill(a.id)
    if meta["status"] != "open":
        die(f"drill is already closed ({meta['status']})")
    root = Path(meta["repo"])
    wt = Path(meta["worktree"])
    st = load_state(root)

    if meta.get("mode") == "gap":
        changed = _changed_files(wt)
        if not changed:
            print("No test changes yet. Add or edit a test in tests/ that catches this gap.")
            sys.exit(1)
        non_tests = [f for f in changed if not _is_test_file(f)]
        if non_tests:
            print(f"In a verification drill you can only edit test files, not: {', '.join(non_tests)}")
            sys.exit(1)
        rc, out = run_tests(st["config"], wt, "report")
        if rc != 0:
            print("Your tests FAIL on clean code (they must pass on clean code):\n" + failing_summary(out))
            sys.exit(1)
        m = Mutation(**sec)
        target = wt / m.file
        clean_src = target.read_text()
        target.write_text(apply_mutation(clean_src, m))
        try:
            rc_mut, out_mut = run_tests(st["config"], wt, "report")
        finally:
            target.write_text(clean_src)
        if rc_mut == 0:
            print("Your tests passed on clean code, but STILL pass with the change applied. Gap is still open.")
            sys.exit(1)
        if rc_mut == 124:
            print("Timeout running the test suite on the mutated code.")
            sys.exit(1)
        print("✅ Gap closed. Your test passes on clean code and fails when the rule breaks:")
        print(failing_summary(out_mut))
        _close(meta, sec, "solved", {"test_files": changed})
        return

    rc, out = run_tests(st["config"], wt, "report")
    if rc != 0:
        print("Still failing:\n" + failing_summary(out))
        sys.exit(1)
    exact = git(wt, "diff", "--quiet", check=False).returncode == 0
    diff = "" if exact else git(wt, "diff").stdout
    print("✅ Solved. All tests pass.")
    print(f"The bug was {_reveal_text(Mutation(**sec))}")
    if exact:
        print("Your fix matches the original code exactly.")
    else:
        print("Your fix differs from the original. Compare them (equivalent, or weak tests?):")
        print(diff)
    _close(meta, sec, "solved", {"exact_restore": exact})


def cmd_drill_dismiss(a) -> None:
    meta, sec = load_drill(a.id)
    if meta["status"] != "open":
        die(f"drill is already closed ({meta['status']})")
    if not a.reason.strip():
        die("explain why this change isn't a real contract (--reason)")
    print(f"Dismissed: {_reveal_text(Mutation(**sec))}")
    print(f"Reason: {a.reason}")
    _close(meta, sec, "dismissed", {"reason": a.reason})


def cmd_drill_reveal(a) -> None:
    meta, sec = load_drill(a.id)
    if meta["status"] != "open":
        die(f"drill is already closed ({meta['status']})")
    print(f"The bug was {_reveal_text(Mutation(**sec))}")
    _close(meta, sec, "revealed")


def cmd_drill_abandon(a) -> None:
    meta, sec = load_drill(a.id)
    if meta["status"] != "open":
        die(f"drill is already closed ({meta['status']})")
    _close(meta, sec, "abandoned")


def cmd_drill_list(a) -> None:
    d = data_home() / "drills"
    rows = [json.loads(p.read_text()) for p in sorted(d.glob("*.json"))] if d.exists() else []
    rows = [r for r in rows if r["status"] == "open"]
    if not rows:
        print("no open drills")
    for r in rows:
        mode = r.get("mode", "fix")
        print(f"{r['id']:<40} [{mode:<3}] {r['worktree']}  hints={r['hints']}")


def cmd_candidates(a) -> None:
    root = repo_root(a.repo)
    cfg = load_state(root)["config"] if state_path(root).exists() else detect_config(root)
    muts = all_mutations(root, cfg)
    by_file: dict[str, int] = {}
    for m in muts:
        by_file[m.file] = by_file.get(m.file, 0) + 1
    for f, n in sorted(by_file.items()):
        print(f"{n:>5}  {f}")
    print(f"{len(muts):>5}  total")


# --------------------------------------------------------------------------- CLI

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="own.py", description="Take ownership of repos: progress state + deterministic drills.")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("init", help="create .own/state.json")
    s.add_argument("repo")
    s.add_argument("--target", type=int, required=True, choices=range(4), help="target level 0-3")
    s.add_argument("--force", action="store_true")
    s.set_defaults(fn=cmd_init)

    s = sub.add_parser("show", help="show repo ownership map")
    s.add_argument("repo", nargs="?", default=".")
    s.set_defaults(fn=cmd_show)

    s = sub.add_parser("scan", help="table of all repos with .own/")
    s.add_argument("--root", default="~")
    s.set_defaults(fn=cmd_scan)

    sk = sub.add_parser("skill", help="manage subskills").add_subparsers(dest="skill_cmd", required=True)
    s = sk.add_parser("add")
    s.add_argument("repo")
    s.add_argument("id")
    s.add_argument("name")
    s.set_defaults(fn=cmd_skill_add)
    s = sk.add_parser("set")
    s.add_argument("repo")
    s.add_argument("id")
    s.add_argument("level", type=int)
    s.add_argument("--evidence", required=True)
    s.add_argument("--diagnostic", action="store_true", help="allow jumps during initial diagnostic")
    s.set_defaults(fn=cmd_skill_set)

    s = sub.add_parser("focus", help="set the focused subskill")
    s.add_argument("repo")
    s.add_argument("id")
    s.set_defaults(fn=cmd_focus)

    s = sub.add_parser("note", help="record a misconception, covered topic, or next step")
    s.add_argument("repo")
    s.add_argument("kind", choices=["misconception", "covered", "next"])
    s.add_argument("text", nargs="?", default="")
    s.add_argument("--clear", action="store_true", help="with next: clear existing next steps first")
    s.set_defaults(fn=cmd_note)

    s = sub.add_parser("author", help="record an authored feature/verification (Author level)")
    s.add_argument("repo")
    s.add_argument("--evidence", required=True)
    s.set_defaults(fn=cmd_author)

    s = sub.add_parser("gaps", help="changes the test suite didn't catch")
    s.add_argument("repo", nargs="?", default=".")
    s.set_defaults(fn=cmd_gaps)

    s = sub.add_parser("candidates", help="mutation candidates per file")
    s.add_argument("repo", nargs="?", default=".")
    s.set_defaults(fn=cmd_candidates)

    dr = sub.add_parser("drill", help="verification gap drill (gap) or break-and-fix drill (new)").add_subparsers(
        dest="drill_cmd", required=True
    )
    s = dr.add_parser("gap", help="find a change the test suite missed so you can write a test for it")
    s.add_argument("repo")
    s.add_argument("--file", help="filter by path substring, e.g. validators")
    s.add_argument("--kind", choices=sorted(KIND_LABEL))
    s.add_argument("--seed", type=int)
    s.add_argument("--tries", type=int, default=12)
    s.set_defaults(fn=cmd_drill_gap)
    s = dr.add_parser("new", help="inject a bug that breaks the test suite so you can hunt and fix it")
    s.add_argument("repo")
    s.add_argument("--file", help="filter by path substring, e.g. validators")
    s.add_argument("--kind", choices=sorted(KIND_LABEL))
    s.add_argument("--seed", type=int)
    s.add_argument("--tries", type=int, default=8)
    s.set_defaults(fn=cmd_drill_new)
    for name, fn in (
        ("test", cmd_drill_test),
        ("hint", cmd_drill_hint),
        ("check", cmd_drill_check),
        ("reveal", cmd_drill_reveal),
        ("abandon", cmd_drill_abandon),
    ):
        s = dr.add_parser(name)
        s.add_argument("id")
        s.set_defaults(fn=fn)
    s = dr.add_parser("dismiss", help="dismiss a gap that doesn't protect a real contract")
    s.add_argument("id")
    s.add_argument("--reason", required=True)
    s.set_defaults(fn=cmd_drill_dismiss)
    s = dr.add_parser("list")
    s.set_defaults(fn=cmd_drill_list)
    return p


def main(argv: list[str] | None = None) -> None:
    args = build_parser().parse_args(argv)
    args.fn(args)


if __name__ == "__main__":
    main()
