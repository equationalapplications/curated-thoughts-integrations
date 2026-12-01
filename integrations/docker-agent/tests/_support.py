"""Shared test support: import paths, a fake `ct`, payload builders.

The fake replaces the four CT entry points the adapter reaches through the
vendored modules (discovery, capability probe, recall, match), so no `ct`
binary, brain or network is touched. Stdlib only.
"""

from __future__ import annotations

import atexit
import contextlib
import inspect
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

TESTS = Path(__file__).resolve().parent
INTEGRATION = TESTS.parent

HOOKS = INTEGRATION / "hooks"
SCRIPTS = INTEGRATION / "scripts"
for _p in (str(SCRIPTS), str(HOOKS)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import ct_wisdom  # noqa: E402
import ct_wisdom_da  # noqa: E402
import ct_wisdom_live  # noqa: E402

# A real project directory (hermes 0.6.5: activity targets need a project
# root marker on disk). Every payload's cwd defaults to it.
PROJECT = os.path.realpath(tempfile.mkdtemp(prefix="ct-da-project-"))
atexit.register(shutil.rmtree, PROJECT, True)
os.makedirs(os.path.join(PROJECT, ".git"))
for _rel in ("src/a.py", "src/b.py", "src/billing/invoice.py", "README.md", "README",
             "docs/x.md", "Makefile", "a/b.py", "x.py", "f1", "f2", "f3", "f4", "f5",
             "f6", "f7", "x", "fleet.md"):
    os.makedirs(os.path.dirname(os.path.join(PROJECT, _rel)), exist_ok=True)
    open(os.path.join(PROJECT, _rel), "a").close()


# The scripted `ct` needs a real file: the ct.json cache records its size and
# mtime, and records nothing for a missing file.
FAKE_CT = os.path.join(PROJECT, "fake-ct")
open(FAKE_CT, "w").close()


def fact(fid, title=None, text=None, provenance="user_stated", supersedes=None, score=0.8):
    return {"id": fid, "title": title or ("Title " + fid), "text": text or ("Text of " + fid),
            "provenance": provenance, "supersedes": list(supersedes or []), "score": score}


class FakeCT:
    """Scripted CT. `match` maps a query to a list of facts (or a callable
    query -> facts); `recall` is the bootstrap's wiki entries."""

    PATH = FAKE_CT

    def __init__(self, recall=(), match=None, corrections=None, fail=None,
                 discover=True, capable=True, honor_exclude=True, brief=None,
                 brief_capable=None, brief_fail=None, flags=None,
                 probe_sets_flags=None):
        self.recall = list(recall)
        self.match = match if match is not None else {}
        self.corrections = corrections or {}
        self.fail = fail          # failure class returned by match, or None
        self.discover = discover
        self.capable = capable
        self.honor_exclude = honor_exclude
        self.calls = []           # (kind, query, max_n, exclude)
        self.kinds = []           # (kind, cwd) of each match (Task 10)
        # (path, answer) passed to settle_flag_exit (spec 2026-12-01 D1/D2).
        self.settled = []
        # Paths holding the "flags failed" mark: set only by a (True, True)
        # settle, like the real memo's `_targets_failed`.
        self.marked = set()
        # What the check probe (`probe_match_help`) answers: (capable, flags),
        # or None for "said nothing" (timeout / OSError).
        self.check_answer = (True, True)
        # The in-process target-flag memo answer (None: unknown → probe).
        self.flags = flags
        # Honest-probe pattern (Tasks 8/9): when not None, the capability
        # probe LEARNS this answer into the target-flag memo, like the real
        # `has_match_capability` fills `_targets`.
        self.probe_sets_flags = probe_sets_flags
        # `brief` is a ct_wisdom.Brief (or None); the brief is capable when
        # one is scripted unless brief_capable says otherwise.
        self.brief = brief
        self.brief_capable = (brief is not None) if brief_capable is None else brief_capable
        self.brief_fail = brief_fail   # failure class returned by run_brief

    def has_brief_capability(self, path):
        self.calls.append(("brief_probe", None, None, None))
        return self.brief_capable

    def run_brief(self, path, cwd):
        self.calls.append(("brief", None, None, None))
        if self.brief_fail:
            return None, self.brief_fail
        return self.brief, None

    def discover_ct(self, env=None):
        self.calls.append(("discover", None, None, None))
        return (self.PATH, None) if self.discover else (None, None)

    def has_target_flags(self, path):
        self.calls.append(("target_flags", None, None, None))
        return self.flags

    def settle_flag_exit(self, path, answer):
        self.settled.append((path, answer))
        if path == self.PATH:
            self.flags = None if answer is None else False
        if answer == (True, True):
            self.marked.add(path)

    def targets_failed(self, path):
        return path in self.marked and self.flags is False

    def probe_match_help(self, path):
        self.calls.append(("check", None, None, None))
        return self.check_answer

    def new_hook(self):
        """A new hook process: an empty in-process memo (spec item 3)."""
        self.flags = None
        self.marked.clear()

    def has_match_capability(self, path):
        self.calls.append(("probe", None, None, None))
        if self.probe_sets_flags is not None:
            self.flags = self.probe_sets_flags  # the honest probe learns the flags
        return self.capable

    def recall_wiki(self, path, query):
        self.calls.append(("recall", query, None, None))
        return [(f["title"], f["text"], f["id"]) for f in self.recall], None

    def match_wisdom(self, path, text, max_n, exclude, kind=None, cwd=None):
        self.calls.append(("match", text, max_n, list(exclude)))
        self.kinds.append((kind, cwd))
        # honest report: same decision as the real match_wisdom
        sent = kind is not None and (
            kind != "path" or ct_wisdom.root_cwd_ok(cwd, path, os.environ))
        if self.fail:
            return None, self.fail, sent
        facts = self._call_match(text, kind) if callable(self.match) else self.match.get(text, [])
        if self.honor_exclude:
            facts = [f for f in facts if f["id"] not in exclude]
        corr = self.corrections.get(text, []) if isinstance(self.corrections, dict) else []
        return {"entries": [dict(f) for f in facts][:max_n],
                "corrections": [dict(c) for c in corr], "gate": "semantic-v1:test"}, None, sent

    def _call_match(self, text, kind):
        # D6.1: pass kind= only when the callable accepts it (inspect.signature);
        # one-argument callables keep working unchanged.
        try:
            accepts_kind = "kind" in inspect.signature(self.match).parameters
        except (TypeError, ValueError):
            accepts_kind = False
        return self.match(text, kind=kind) if accepts_kind else self.match(text)

    def queries(self, kind="match"):
        return [c[1] for c in self.calls if c[0] == kind]


@contextlib.contextmanager
def patched(fake):
    saved = (ct_wisdom.discover_ct, ct_wisdom_live.has_match_capability,
             ct_wisdom.recall_wiki, ct_wisdom_live.match_wisdom,
             ct_wisdom.has_brief_capability, ct_wisdom.run_brief,
             ct_wisdom_live.has_target_flags, ct_wisdom_live.settle_flag_exit,
             ct_wisdom_live.probe_match_help, ct_wisdom_live.targets_failed)
    ct_wisdom.has_brief_capability = fake.has_brief_capability
    ct_wisdom.run_brief = fake.run_brief
    ct_wisdom.discover_ct = fake.discover_ct
    ct_wisdom_live.has_match_capability = fake.has_match_capability
    ct_wisdom.recall_wiki = fake.recall_wiki
    ct_wisdom_live.match_wisdom = fake.match_wisdom
    ct_wisdom_live.has_target_flags = fake.has_target_flags
    ct_wisdom_live.settle_flag_exit = fake.settle_flag_exit
    ct_wisdom_live.probe_match_help = fake.probe_match_help
    ct_wisdom_live.targets_failed = fake.targets_failed
    try:
        yield fake
    finally:
        (ct_wisdom.discover_ct, ct_wisdom_live.has_match_capability,
         ct_wisdom.recall_wiki, ct_wisdom_live.match_wisdom,
         ct_wisdom.has_brief_capability, ct_wisdom.run_brief,
         ct_wisdom_live.has_target_flags, ct_wisdom_live.settle_flag_exit,
         ct_wisdom_live.probe_match_help, ct_wisdom_live.targets_failed) = saved


class Env:
    """A temp data dir and the env view a hook would see."""

    def __init__(self, **extra):
        self.root = tempfile.mkdtemp(prefix="ct-da-test-")
        self.env = {"DOCKER_AGENT_DATA_DIR": self.root, "PATH": os.environ.get("PATH", ""),
                    "HOME": os.environ.get("HOME", self.root)}
        self.env.update(extra)

    @property
    def wdir(self):
        return ct_wisdom_da.wisdom_dir(self.env)

    def store(self, sid):
        return ct_wisdom_da.load_store(self.wdir, sid)

    def cleanup(self):
        shutil.rmtree(self.root, ignore_errors=True)


def prime_brief(env, brief=False):
    """Record the brief capability in ct.json, as an earlier session would
    have (user_prompt_submit never probes for it)."""
    ct_wisdom_da.write_ct_cache(env.wdir, env.env, FAKE_CT, brief=brief)


# ---------------------------------------------------------------------------
# payload builders (shapes recorded from the pinned binary, spec P5-P7, P15)
# ---------------------------------------------------------------------------

BASE_MESSAGES = [
    {"role": "system", "content": "You are a test agent."},
    {"role": "system", "content": "## Filesystem Tools\n...", "cache_control": True},
]


def llm(sid, messages=None, iteration=1, cwd=PROJECT, agent="root"):
    msgs = [dict(m) for m in (messages if messages is not None else BASE_MESSAGES)]
    if messages is None:
        msgs.append({"role": "user", "content": "hello"})
    return {"hook_event_name": "before_llm_call", "session_id": sid, "cwd": cwd,
            "agent_name": agent, "iteration": iteration, "model_id": "mock/m",
            "messages": msgs}


def prompt(sid, text, event="user_prompt_submit"):
    return {"hook_event_name": event, "session_id": sid, "cwd": PROJECT,
            "agent_name": "root", "prompt": text}


_IDS = [0]


def tool(sid, name="read_file", args=None, response="file text\n", category="filesystem",
         error=False, cwd=PROJECT, use_id=None):
    if use_id is None:  # the host gives every tool call its own id
        _IDS[0] += 1
        use_id = "call_auto_%d" % _IDS[0]
    payload = {"hook_event_name": "tool_response_transform", "session_id": sid, "cwd": cwd,
               "agent_name": "root", "tool_name": name, "tool_use_id": use_id,
               "tool_input": args if args is not None else {"path": "src/a.py"},
               "tool_category": category, "tool_response": response}
    if error:
        payload["tool_error"] = True
    return payload


def updated_messages(out):
    return out["hook_specific_output"]["updated_messages"] if out else None


def updated_response(out):
    return out["hook_specific_output"]["updated_tool_response"] if out else None


def manifest_version():
    """The plugin manifest's version — the single source both installer and
    doctor tests assert against (T3 c2 m3: keep them in step)."""
    with open(INTEGRATION / "plugin.json", encoding="utf-8") as f:
        return json.load(f)["version"]
