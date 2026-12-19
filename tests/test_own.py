"""Test suite for own.py: mutations, config detection, state rules, and full drill flows."""
from __future__ import annotations

import ast
import contextlib
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "skills" / "own" / "scripts" / "own.py"
spec = importlib.util.spec_from_file_location("own", SCRIPT)
own = importlib.util.module_from_spec(spec)
sys.modules["own"] = own
spec.loader.exec_module(own)

CORE = textwrap.dedent(
    '''\
    def clamp(x, lo, hi):
        if lo > hi:
            raise ValueError("lo > hi")
        if x < lo:
            return lo
        if x > hi:
            return hi
        return x


    def total(items):
        return sum(i * 2 for i in items) + 1
    '''
)
TESTS = textwrap.dedent(
    '''\
    import unittest
    from calc.core import clamp, total


    class T(unittest.TestCase):
        def test_clamp(self):
            self.assertEqual(clamp(5, 0, 10), 5)
            self.assertEqual(clamp(-1, 0, 10), 0)
            self.assertEqual(clamp(11, 0, 10), 10)

        def test_guard(self):
            with self.assertRaises(ValueError):
                clamp(1, 2, 1)

        def test_total(self):
            self.assertEqual(total([1, 2]), 7)
    '''
)


def run(*argv: str) -> str:
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        own.main(list(argv))
    return buf.getvalue()


def kinds(src: str) -> list[tuple[str, str, str]]:
    return [(m.kind, m.original, m.replacement) for m in own.token_mutations(src, "x.py")]


class MutationTests(unittest.TestCase):
    def test_binary_vs_unary_minus(self):
        self.assertIn(("arith", "-", "+"), kinds("a = b - 1\n"))
        self.assertNotIn("arith", [k for k, _, _ in kinds("a = -1\n")])
        self.assertNotIn("arith", [k for k, _, _ in kinds("a = x[-1]\n")])

    def test_string_concat_is_skipped(self):
        self.assertEqual([k for k, _, _ in kinds("a = b + 'x'\n")], [])

    def test_fstring_interior_is_skipped(self):
        self.assertEqual(kinds('a = f"{b + c:>10}"\n'), [])

    def test_compare_and_logic(self):
        ks = kinds("ok = a < b and c == d\n")
        self.assertIn(("compare", "<", "<="), ks)
        self.assertIn(("logic", "and", "or"), ks)
        self.assertIn(("compare", "==", "!="), ks)

    def test_not_removal_but_not_is_not_or_not_in(self):
        self.assertIn(("not", "not ", ""), kinds("if not ok:\n    pass\n"))
        self.assertEqual([k for k, _, _ in kinds("if a is not b:\n    pass\n")], [])
        self.assertEqual([k for k, _, _ in kinds("if a not in b:\n    pass\n")], [])

    def test_skip_marker(self):
        self.assertEqual(kinds("a = b - 1  # own: skip\n"), [])

    def test_guard_removal_keeps_valid_python(self):
        muts = own.guard_mutations(CORE, "core.py")
        self.assertEqual(len(muts), 1)
        mutated = own.apply_mutation(CORE, muts[0])
        ast.parse(mutated)
        self.assertNotIn("raise", mutated)

    def test_apply_checks_original_text(self):
        m = own.Mutation("x.py", 1, 0, 1, 1, "z", "y", "compare")
        with self.assertRaises(ValueError):
            own.apply_mutation("a < b\n", m)


class ConfigTests(unittest.TestCase):
    def test_detect_unittest_when_no_pytest_config(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "tests").mkdir()
            cfg = own.detect_config(root)
            self.assertFalse(cfg["pytest"])
            self.assertIn("unittest", cfg["test_cmd"])

    def test_detect_pytest_from_pyproject(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "tests").mkdir()
            (root / "pyproject.toml").write_text("[tool.pytest.ini_options]\n")
            cfg = own.detect_config(root)
            self.assertTrue(cfg["pytest"])
            self.assertIn("pytest", cfg["test_cmd"])

    def test_detect_uv_lock(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "uv.lock").write_text("")
            (root / "src").mkdir()
            cfg = own.detect_config(root)
            self.assertTrue(cfg["pytest"])
            self.assertEqual(cfg["test_cmd"][0], "uv")
            self.assertEqual(cfg["src"], ["src"])


class LevelTests(unittest.TestCase):
    def st(self, levels, solved=0, authored=False):
        return {
            "subskills": [{"level": lv} for lv in levels],
            "drills": [{"result": "solved"}] * solved,
            "authored_feature": {"x": 1} if authored else None,
        }

    def test_levels(self):
        self.assertEqual(own.compute_level(self.st([])), 0)
        self.assertEqual(own.compute_level(self.st([2, 1])), 0)
        self.assertEqual(own.compute_level(self.st([2, 3])), 1)
        self.assertEqual(own.compute_level(self.st([3, 3], solved=2)), 1)
        self.assertEqual(own.compute_level(self.st([3, 3], solved=3)), 2)
        self.assertEqual(own.compute_level(self.st([4, 5], solved=3)), 2)
        self.assertEqual(own.compute_level(self.st([4, 5], solved=3, authored=True)), 3)


class SummaryTests(unittest.TestCase):
    def test_failing_summary_unittest_no_duplicate_and_shows_test(self):
        out = (
            "E\n"
            "======================================================================\n"
            "ERROR: test_remove (test_own.RepoTests.test_remove)\n"
            "----------------------------------------------------------------------\n"
            "Traceback (most recent call last):\n"
            "RuntimeError: boom\n\n"
            "----------------------------------------------------------------------\n"
            "Ran 19 tests in 0.1s\n\n"
            "FAILED (errors=1)\n"
        )
        summary = own.failing_summary(out)
        self.assertIn("ERROR: test_remove (test_own.RepoTests.test_remove)", summary)
        self.assertEqual(summary.count("FAILED (errors=1)"), 1)

    def test_failing_summary_pytest_keeps_tail(self):
        out = "FAILED tests/test_x.py::test_a - assert 1 == 2\n1 failed, 5 passed in 0.12s\n"
        summary = own.failing_summary(out)
        self.assertIn("FAILED tests/test_x.py::test_a", summary)
        self.assertIn("1 failed, 5 passed in 0.12s", summary)


class RepoTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        os.environ["OWN_HOME"] = str(base / "state")
        os.environ["OWN_DRILLS"] = str(base / "drills")
        self.repo = base / "toy"
        (self.repo / "calc").mkdir(parents=True)
        (self.repo / "tests").mkdir()
        (self.repo / "calc" / "__init__.py").write_text("")
        (self.repo / "calc" / "core.py").write_text(CORE)
        (self.repo / "tests" / "__init__.py").write_text("")
        (self.repo / "tests" / "test_core.py").write_text(TESTS)
        for cmd in (["init", "-q", "-b", "main"], ["add", "."],
                    ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "init"]):
            subprocess.run(["git", "-C", str(self.repo), *cmd], check=True)
        run("init", str(self.repo), "--target", "2")
        p = own.state_path(self.repo)
        st = json.loads(p.read_text())
        st["config"] = {"test_cmd": [sys.executable, "-m", "unittest", "-q"], "pytest": False, "src": ["calc"]}
        p.write_text(json.dumps(st))

    def tearDown(self):
        self.tmp.cleanup()

    def state(self):
        return json.loads(own.state_path(self.repo).read_text())

    def test_skill_rules(self):
        run("skill", "add", str(self.repo), "A", "Clamp flow")
        with self.assertRaises(SystemExit):
            run("skill", "set", str(self.repo), "A", "3", "--evidence", "x")
        run("skill", "set", str(self.repo), "A", "3", "--evidence", "diagnostic", "--diagnostic")
        run("skill", "set", str(self.repo), "A", "4", "--evidence", "predicted clamp(10,0,10) without looking")
        st = self.state()
        self.assertEqual(st["subskills"][0]["level"], 4)
        self.assertEqual(len(st["subskills"][0]["evidence"]), 2)
        self.assertEqual(st["level"], 1)

    def test_notes(self):
        run("note", str(self.repo), "next", "one")
        run("note", str(self.repo), "next", "two", "--clear")
        run("note", str(self.repo), "misconception", "mixes what it does vs what it should do")
        st = self.state()
        self.assertEqual(st["next"], ["two"])
        self.assertEqual(st["misconceptions"][0]["text"], "mixes what it does vs what it should do")

    def _new_drill(self) -> str:
        out = run("drill", "new", str(self.repo), "--seed", "3", "--tries", "40")
        did = next(ln.split(": ", 1)[1] for ln in out.splitlines() if ln.startswith("Drill ready: "))
        return did

    def test_drill_solve_flow(self):
        did = self._new_drill()
        meta = json.loads(own.meta_path(did).read_text())
        wt = Path(meta["worktree"])
        self.assertTrue(wt.exists())
        self.assertEqual((self.repo / "calc" / "core.py").read_text(), CORE, "original repo must stay untouched")
        with self.assertRaises(SystemExit):
            run("drill", "check", did)
        for _ in range(4):
            run("drill", "hint", did)
        subprocess.run(["git", "-C", str(wt), "checkout", "--", "."], check=True)
        out = run("drill", "check", did)
        self.assertIn("Solved", out)
        self.assertIn("matches the original code exactly", out)
        self.assertFalse(wt.exists(), "isolated copy is removed on close")
        drill = self.state()["drills"][0]
        self.assertEqual((drill["result"], drill["hints"], drill["exact_restore"]), ("solved", 4, True))

    def test_drill_reveal_and_gaps(self):
        did = self._new_drill()
        out = run("drill", "reveal", did)
        self.assertIn("The bug was calc/core.py:", out)
        self.assertEqual(self.state()["drills"][0]["result"], "revealed")
        self.assertIn("no open drills", run("drill", "list"))

    def test_drill_gap_solve_flow(self):
        # Add an untested guard so we have a clear contract gap.
        (self.repo / "calc" / "core.py").write_text(
            CORE + "\ndef check_positive(x):\n    if x < 0:\n        raise ValueError('neg')\n    return x\n"
        )
        subprocess.run(["git", "-C", str(self.repo), "add", "."], check=True)
        subprocess.run(
            ["git", "-C", str(self.repo), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "add guard"],
            check=True,
        )
        out = run("drill", "gap", str(self.repo), "--kind", "guard", "--seed", "1", "--tries", "20")
        did = next(ln.split(": ", 1)[1] for ln in out.splitlines() if ln.startswith("Verification drill ready: "))
        meta = json.loads(own.meta_path(did).read_text())
        wt = Path(meta["worktree"])
        self.assertEqual(meta["mode"], "gap")
        self.assertIn("check_positive", out)

        # No test edits yet -> check must fail
        with self.assertRaises(SystemExit):
            run("drill", "check", did)

        # Editing source code instead of tests must be rejected
        (wt / "calc" / "core.py").write_text((wt / "calc" / "core.py").read_text() + "\n# touch\n")
        with self.assertRaises(SystemExit):
            run("drill", "check", did)
        subprocess.run(["git", "-C", str(wt), "checkout", "--", "calc/core.py"], check=True)

        # A test that doesn't catch the gap passes clean but fails check
        (wt / "tests" / "test_gap.py").write_text(
            "import unittest\nfrom calc.core import check_positive\n"
            "class G(unittest.TestCase):\n    def test_ok(self): self.assertEqual(check_positive(1), 1)\n"
        )
        with self.assertRaises(SystemExit):
            run("drill", "check", did)

        # A test that checks the actual contract (negative -> ValueError) closes the gap
        (wt / "tests" / "test_gap.py").write_text(
            "import unittest\nfrom calc.core import check_positive\n"
            "class G(unittest.TestCase):\n    def test_neg(self):\n"
            "        with self.assertRaises(ValueError):\n"
            "            check_positive(-1)\n"
        )
        out = run("drill", "check", did)
        self.assertIn("Gap closed", out)
        self.assertFalse(wt.exists(), "isolated copy is removed on close")
        drill = self.state()["drills"][0]
        self.assertEqual((drill["result"], drill["mode"]), ("solved", "gap"))
        self.assertEqual(self.state()["test_gaps"], [])

    def test_drill_gap_dismiss_flow(self):
        out = run("drill", "gap", str(self.repo), "--kind", "compare", "--seed", "1", "--tries", "20")
        did = next(ln.split(": ", 1)[1] for ln in out.splitlines() if ln.startswith("Verification drill ready: "))
        out = run("drill", "dismiss", did, "--reason", "equivalent mutant in clamp")
        self.assertIn("Dismissed:", out)
        drill = self.state()["drills"][0]
        self.assertEqual((drill["result"], drill["mode"], drill["reason"]), ("dismissed", "gap", "equivalent mutant in clamp"))
        self.assertEqual(self.state()["test_gaps"], [])
        self.assertEqual(own.compute_level(self.state()), 0)

    def test_remove_worktree_ignores_missing_or_unregistered_path(self):
        missing = Path(self.tmp.name) / "missing-wt"
        own.remove_worktree(self.repo, missing)
        orphan = Path(self.tmp.name) / "orphan-wt"
        orphan.mkdir()
        (orphan / "file.txt").write_text("leftover")
        own.remove_worktree(self.repo, orphan)
        self.assertFalse(orphan.exists())


if __name__ == "__main__":
    unittest.main()
