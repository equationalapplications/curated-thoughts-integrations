"""Store-lifecycle conformance gate: Docker Agent vs Claude Code hooks.

Spec 2026-12-05-store-lifecycle-concurrency-design.md, D7 (#128, #129).

ct_wisdom_da.py and ct_wisdom_cc.py are host-specific, so the byte-parity gate
(test_shared_script_parity.py) does not cover them, yet both carry the same
store-lifecycle contract. This gate parses each hook and fails if either one
drops part of it. Like the parity gate, it lives in tests/tools so the policy
job runs it on every PR. The hooks are only read and parsed, never run.
"""
from __future__ import annotations

import ast
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
# log prefix -> hook file
HOOKS = {
    "wisdom-da": REPO / "integrations" / "docker-agent" / "hooks" / "ct_wisdom_da.py",
    "wisdom-cc": REPO / "integrations" / "claude-code" / "hooks" / "ct_wisdom_cc.py",
}
MARKER = "# unlocked-read: rule-2 fallback"
READ_RETRY = {"_READ_TRIES": 5, "_READ_RETRY_WAIT": 0.02}
# The functions the host dispatches to that must never raise (D4.1). Docker
# Agent swallows once in handle(); Claude Code swallows per handler.
SWALLOWERS = {
    "wisdom-da": ("handle",),
    "wisdom-cc": ("session_start", "user_prompt_submit", "post_tool_use",
                  "record_executed", "post_tool_batch"),
}
SCOPES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)


def _is_call(node, name):
    return (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
            and node.func.id == name)


def _load_store_calls(node, locked=False):
    """Yield (call, locked) for every load_store call under node. `locked` is
    lexical: a function defined inside a `with` does not inherit the lock."""
    if isinstance(node, SCOPES):
        locked = False
    if _is_call(node, "load_store"):
        yield node, locked
    if isinstance(node, (ast.With, ast.AsyncWith)):
        for item in node.items:
            yield from _load_store_calls(item, locked)
        inner = locked or any(_is_call(i.context_expr, "locked") for i in node.items)
        for child in node.body:
            yield from _load_store_calls(child, inner)
        return
    for child in ast.iter_child_nodes(node):
        yield from _load_store_calls(child, locked)


def unlocked_read_problems(source):
    lines = source.splitlines()
    problems = []
    for call, locked in _load_store_calls(ast.parse(source)):
        if not locked and MARKER not in lines[call.lineno - 1]:
            problems.append("line %d: load_store outside `with locked(...)`" % call.lineno)
    return problems


def _compares_name(node, name, other):
    """True for `<name> is <other>`; `other` is None or a global's name."""
    if not (isinstance(node, ast.Compare) and isinstance(node.left, ast.Name)
            and node.left.id == name and isinstance(node.ops[0], ast.Is)):
        return False
    right = node.comparators[0]
    if other is None:
        return isinstance(right, ast.Constant) and right.value is None
    return isinstance(right, ast.Name) and right.id == other


def conflation_problems(source):
    """The F3 shapes: "could not read" turned into a fresh store.

    `load_store(...) or new_store(...)` is never allowed. `if x is None:
    x = new_store(...)` after `x = load_store(...)` is how the fix handles an
    absent store (D1 table: A3, A6, A8, C4), so it is allowed only when the
    same function also tests `x is INVALID`, keeping invalid apart from absent.
    """
    tree = ast.parse(source)
    problems = []
    for node in ast.walk(tree):
        if (isinstance(node, ast.BoolOp) and isinstance(node.op, ast.Or)
                and any(_is_call(v, "load_store") for v in node.values)
                and any(_is_call(v, "new_store") for v in node.values)):
            problems.append("line %d: load_store(...) or new_store(...)" % node.lineno)
    for func in ast.walk(tree):
        if not isinstance(func, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        nodes = list(ast.walk(func))
        loaded = {t.id for n in nodes
                  if isinstance(n, ast.Assign) and _is_call(n.value, "load_store")
                  for t in n.targets if isinstance(t, ast.Name)}
        for name in sorted(loaded):
            if any(_compares_name(n, name, "INVALID") for n in nodes):
                continue
            for n in nodes:
                if (isinstance(n, ast.If) and _compares_name(n.test, name, None)
                        and any(isinstance(s, ast.Assign) and _is_call(s.value, "new_store")
                                and any(isinstance(t, ast.Name) and t.id == name
                                        for t in s.targets)
                                for s in n.body)):
                    problems.append("line %d: `%s is None` -> new_store without an "
                                    "INVALID test" % (n.lineno, name))
    return problems


def _functions(tree):
    return {n.name: n for n in tree.body if isinstance(n, ast.FunctionDef)}


def _strings(node):
    return [n.value for n in ast.walk(node)
            if isinstance(n, ast.Constant) and isinstance(n.value, str)]


def _swallows(func):
    """True when func has an `except Exception` that never re-raises."""
    return any(
        isinstance(h.type, ast.Name) and h.type.id == "Exception"
        and not any(isinstance(n, ast.Raise) for n in ast.walk(h))
        for h in ast.walk(func) if isinstance(h, ast.ExceptHandler))


class _HookContract:
    """The contract, run once per hook by the two subclasses below."""

    prefix = None  # key into HOOKS

    def setUp(self):
        self.source = HOOKS[self.prefix].read_text(encoding="utf-8")
        self.tree = ast.parse(self.source)

    # D7.1
    def test_every_store_read_is_locked(self):
        self.assertTrue(list(_load_store_calls(self.tree)), "no load_store calls found")
        self.assertEqual(unlocked_read_problems(self.source), [])

    def test_exactly_one_marked_rule_2_fallback(self):
        lines = self.source.splitlines()
        marked = [n for n, line in enumerate(lines, 1) if MARKER in line]
        self.assertEqual(len(marked), 1, "marker lines: %s" % marked)
        self.assertIn(marked[0], [c.lineno for c, _ in _load_store_calls(self.tree)])

    # D7.2
    def test_unreadable_or_invalid_never_becomes_a_fresh_store(self):
        self.assertEqual(conflation_problems(self.source), [])

    # D7.3
    def test_tri_state_load_store_with_the_same_read_retry(self):
        classes = {n.name: n for n in self.tree.body if isinstance(n, ast.ClassDef)}
        self.assertTrue("StoreUnreadable" in classes, "missing %s" % "StoreUnreadable")
        self.assertEqual([ast.unparse(b) for b in classes["StoreUnreadable"].bases],
                         ["Exception"])  # not an OSError (D2)
        values = {t.id: n.value for n in self.tree.body if isinstance(n, ast.Assign)
                  for t in n.targets if isinstance(t, ast.Name)}
        self.assertTrue("INVALID" in values, "missing %s" % "INVALID")
        for name, expected in READ_RETRY.items():
            self.assertTrue(name in values, "missing %s" % name)
            self.assertEqual(ast.literal_eval(values[name]), expected, name)
        load = _functions(self.tree)["load_store"]
        used = {n.id for n in ast.walk(load) if isinstance(n, ast.Name)}
        self.assertLessEqual(set(READ_RETRY) | {"StoreUnreadable", "INVALID"}, used)

    # D2 / O-A
    def test_invalid_store_latches_off(self):
        functions = _functions(self.tree)
        self.assertTrue("_latch_invalid" in functions, "missing %s" % "_latch_invalid")
        latch = functions["_latch_invalid"]
        self.assertIn("invalid_store", _strings(latch))
        self.assertIn("off", _strings(latch))
        self.assertTrue(any(_is_call(n, "save_store") for n in ast.walk(latch)))
        self.assertTrue(any(_is_call(n, "_latch_invalid") for n in ast.walk(self.tree)),
                        "_latch_invalid is never called")

    # D4.2
    def test_store_io_failures_are_classified_and_logged(self):
        strings = _strings(self.tree)
        self.assertTrue("%s: store io failed (%%s)" % self.prefix in strings,
                        "no `store io failed` log line")
        for failure_class in ("store_busy", "store_failed"):
            self.assertTrue(failure_class in strings, "missing %s" % failure_class)

    # D4.1
    def test_hook_entry_points_swallow(self):
        functions = _functions(self.tree)
        for name in SWALLOWERS[self.prefix]:
            self.assertTrue(name in functions, "missing %s" % name)
            self.assertTrue(_swallows(functions[name]),
                            "%s no longer swallows Exception" % name)


class DockerAgentConformanceTests(_HookContract, unittest.TestCase):
    prefix = "wisdom-da"


class ClaudeCodeConformanceTests(_HookContract, unittest.TestCase):
    prefix = "wisdom-cc"


class DetectorTests(unittest.TestCase):
    """The detectors themselves, so a refactor cannot make the gate vacuous."""

    def test_unlocked_read_is_found(self):
        self.assertEqual(len(unlocked_read_problems("x = load_store(d, s)\n")), 1)
        self.assertEqual(len(unlocked_read_problems(
            "with locked(p):\n    def f():\n        return load_store(d, s)\n")), 1)
        self.assertEqual(unlocked_read_problems(
            "with locked(p):\n    x = load_store(d, s)\n"), [])
        self.assertEqual(unlocked_read_problems("x = load_store(d, s)  %s\n" % MARKER), [])

    def test_conflation_is_found(self):
        self.assertEqual(len(conflation_problems(
            "x = load_store(d, s) or new_store(s)\n")), 1)
        bare = ("def f():\n    x = load_store(d, s)\n"
                "    if x is None:\n        x = new_store(s)\n")
        self.assertEqual(len(conflation_problems(bare)), 1)
        self.assertEqual(conflation_problems(
            bare + "    if x is INVALID:\n        return\n"), [])


if __name__ == "__main__":
    unittest.main()
