#!/usr/bin/env python3
"""ct_wisdom_cc.py — Intuitive Wisdom live delivery for Claude Code.

Spec: docs/superpowers/specs/2026-10-16-claude-code-wisdom-parity-leg-design.md
(parent: 2026-10-09-cross-harness-wisdom-parity-design.md, decision 4, annex A).

The algorithm is the Hermes reference, run from the byte-identical copies in
../scripts/ (ct_ledger, ct_wisdom, ct_wisdom_live — kept identical by
tests/tools/test_shared_script_parity.py). This module is only the Claude
Code adapter:

  * SessionStart     -> bootstrap block + per-session store rules (D7)
  * UserPromptSubmit -> one live block per genuine main-thread user turn,
                        as hookSpecificOutput.additionalContext (D5, D6, D8)
  * PostToolUse      -> dedup stubs inside `*__curated_recall_context`
                        results, via hookSpecificOutput.updatedToolOutput (D9);
                        in a subagent the recall ids are recorded, never
                        stubbed. For the activity tools: the executed record
  * PostToolUseFailure -> the executed record (a call that ran and failed)
  * PostToolBatch    -> autonomous-work delivery: one activity fact per model
                        step, as hookSpecificOutput.additionalContext (spec
                        2026-10-17-claude-code-autonomous-work-wisdom-design.md)

The ledger is ONLY the ${CLAUDE_PLUGIN_DATA} store keyed by session_id (D3),
shared by the main thread and its subagents (they carry the parent's
session_id): the session transcript is never opened. Every unclear state
fails closed — no store, a corrupt store, a resumed/forked session, unclear
prompt provenance, a call with no executed record — and costs at most a
missed delivery, never a duplicate. Stdlib only; every public entry point is
non-raising; the hook process always exits 0.

Run by hooks/hooks.json as `python3 ct_wisdom_cc.py` with the hook payload on
stdin; imported by hooks/session-start.py for the bootstrap.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import sys
import time
from pathlib import Path

# Same self-location rule as session-start.py: never read CLAUDE_PLUGIN_ROOT.
_HOOKS = Path(__file__).resolve().parent
_SCRIPTS = _HOOKS.parent / "scripts"
for _p in (str(_SCRIPTS), str(_HOOKS)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import ct_hook_store  # noqa: E402
import ct_env  # noqa: E402
import ct_ledger  # noqa: E402
import ct_wisdom  # noqa: E402
import ct_wisdom_activity  # noqa: E402
import ct_wisdom_cc_activity as cc_activity  # noqa: E402
import ct_wisdom_live  # noqa: E402
import ct_wisdom_verbose  # noqa: E402


logger = logging.getLogger(__name__)

HOST = "claude-code"
STORE_VERSION = 1
DATA_ENV = "CLAUDE_PLUGIN_DATA"
LOCK_WAIT = ct_hook_store.LOCK_WAIT
STORE_MAX_AGE = ct_hook_store.STORE_MAX_AGE
RECALL_TOOL_SUFFIX = "__curated_recall_context"

# Autonomous-work delivery (spec 2026-10-17, D3, D5, D10).
ACTIVITY_TOOLS = cc_activity.ACTIVITY_TOOLS
ACTIVITY_CT_BUDGET = 9.0  # seconds of ct time per PostToolBatch (hook timeout 15 s)
EXECUTED_MAX = 256        # executed tool_use_ids kept per session
AGENTS_MAX = 128          # agents (main thread "" + subagents) tracked per session
EVICTED_MAX = 1024        # subagent ids whose tracking was evicted (stub-everything rule)
RECENT_KEYS_MAX = ct_wisdom_activity.RECENT_KEYS_MAX
CT_CACHE_MAX_AGE = 86400
SESSION_START_BUDGET = 14.0  # seconds of ct time at SessionStart, from render_bootstrap entry
CT_MISS_TTL = 300         # a discovery miss is remembered (and reported) once per 5 min
MISS_CACHED = "discovery_miss_cached"
_USE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
_clock = time.monotonic

# A harness envelope (`<agent-message from=…>`, `<task-notification>`, …) at
# the very start of the prompt means the text was not typed by the user (D5).
_ENVELOPE_RE = re.compile(r"^<[A-Za-z][A-Za-z0-9_-]*(?=[\s>/])")
_LIST_FIELDS = ("bootstrap_ids", "live_ids", "tool_ids", "order", "activity_ids", "executed",
                "evicted_agents")
# Fields added in 0.4.0; a 0.3.x store (same `v`) loads with these defaults,
# its ledger being exact without them (spec D9).
_NEW_FIELDS = {"activity_ids": list, "executed": list, "agents": dict, "evicted_agents": list}


LockTimeout = ct_hook_store.LockTimeout


# ---------------------------------------------------------------------------
# store (D3)
# ---------------------------------------------------------------------------


def data_dir(view):
    """The plugin data dir from an env view, or None when unset/empty."""
    value = view.get(DATA_ENV) if hasattr(view, "get") else None
    return value if isinstance(value, str) and value.strip() else None


session_key = ct_hook_store.session_key


def _sessions_dir(ddir):
    return os.path.join(ddir, "wisdom", "sessions")


def session_path(ddir, session_id):
    return os.path.join(_sessions_dir(ddir), session_key(session_id) + ".json")


def breaker_path(ddir):
    return os.path.join(ddir, "wisdom", "breaker.json")


def new_store(session_id, state, block, boot_ids, off_reason=None):
    store = {
        "v": STORE_VERSION,
        "session_id": session_id,
        "state": state,
        "off_reason": off_reason,
        "bootstrap_block": block or "",
        "bootstrap_ids": [],
        "live_ids": [],
        "tool_ids": [],
        "order": [],
        # Autonomous-work delivery (spec 2026-10-17): the facts delivered to
        # a step, the tool calls that really ran (D3), and per agent ("" =
        # the main thread) its recent activity keys (D5) and the ids in its
        # own context (D8); subagents whose entry was evicted.
        "activity_ids": [],
        "executed": [],
        "agents": {},
        "evicted_agents": [],
        "updated": time.time(),
    }
    return note_ids(store, "bootstrap_ids", boot_ids)


def note_ids(store, field, ids):
    """Append valid, not-yet-listed ids to store[field] and to store['order']."""
    for fid in ids:
        if ct_ledger.valid_id(fid) and fid not in store[field]:
            store[field].append(fid)
            store["order"].append(fid)
    return store


def ledger_of(store):
    return (set(store["bootstrap_ids"]) | set(store["live_ids"]) | set(store["tool_ids"])
            | set(store["activity_ids"]))


def is_evicted(store, agent):
    return agent != "" and agent in store["evicted_agents"]


def agent_entry(store, agent):
    """The tracking entry of `agent` ("" = main thread), created on first use
    and moved to the LRU end; None for an evicted subagent. Its entry is
    NEVER re-created: what is in its context is no longer known, so it is
    stubbed against the whole ledger and gets no activity (D8)."""
    if is_evicted(store, agent):
        return None
    entry = store["agents"].pop(agent, None) or {"keys": [], "ids": []}
    store["agents"][agent] = entry
    while len(store["agents"]) > AGENTS_MAX:
        oldest = next(k for k in store["agents"] if k != "")
        store["agents"].pop(oldest)
        store["evicted_agents"] = (store["evicted_agents"] + [oldest])[-EVICTED_MAX:]
    return entry


def note_agent_ids(store, agent, ids):
    entry = agent_entry(store, agent)
    if entry is None:  # evicted: the shared ledger still records the ids
        return
    for fid in ids:
        if ct_ledger.valid_id(fid) and fid not in entry["ids"]:
            entry["ids"].append(fid)


def context_ids(store, agent):
    """The ids that can be in `agent`'s OWN context (what its recall results
    are stubbed against). The session ledger is shared by the tree, so a
    delivery is never repeated anywhere in it; but a subagent cannot see the
    main thread's facts, nor the main thread a subagent's, so a stub there
    would hide a fact. Main thread: the ledger minus ids only subagents got.
    A subagent: its own ids; an evicted one: the whole ledger (safe side)."""
    ledger = ledger_of(store)
    if is_evicted(store, agent):  # first: once evicted, always the whole ledger
        return ledger
    if agent == "":
        main = store["agents"].get("")
        own = set(main["ids"]) if main else set()
        own |= set(store["bootstrap_ids"]) | set(store["live_ids"])
        sub_only = set()
        for key, entry in store["agents"].items():
            if key != "":
                sub_only |= set(entry["ids"])
        return ledger - (sub_only - own)
    if agent in store["agents"]:
        return set(store["agents"][agent]["ids"])
    return set()


def exclude_of(store):
    """Ledger ids, most recently noted first, capped at EXCLUDE_MAX (annex m8)."""
    out, seen = [], set()
    for fid in reversed(store["order"]):
        if fid not in seen:
            seen.add(fid)
            out.append(fid)
    return out[: ct_wisdom_live.EXCLUDE_MAX]


def _valid_store(data, session_id):
    if not isinstance(data, dict) or data.get("v") != STORE_VERSION:
        return False
    if data.get("session_id") != session_id or data.get("state") not in ("on", "off"):
        return False
    if not isinstance(data.get("bootstrap_block"), str):
        return False
    agents = data.get("agents")
    if not isinstance(agents, dict) or not all(
            isinstance(k, str) and isinstance(v, dict)
            and all(isinstance(v.get(f), list) and all(isinstance(x, str) for x in v[f])
                    for f in ("keys", "ids"))
            for k, v in agents.items()):
        return False
    return all(
        isinstance(data.get(f), list) and all(isinstance(i, str) for i in data[f])
        for f in _LIST_FIELDS
    )


_READ_TRIES = 5
_READ_RETRY_WAIT = 0.02  # seconds between tries


class StoreUnreadable(Exception):
    """The store file exists but could not be read. Deliberately not an
    OSError, so no `except OSError` swallows it by accident."""


# load_store's answer for a file that is there but cannot be interpreted.
INVALID = object()


def load_store(ddir, session_id):
    """The session's store; None when there is no file; INVALID when the file
    is bad JSON or fails _valid_store. Raises StoreUnreadable when the file is
    there but cannot be read, after a brief retry (on Windows a concurrent
    os.replace or a file scanner makes open() fail for a moment)."""
    path = session_path(ddir, session_id)
    for attempt in range(_READ_TRIES):
        try:
            with open(path, encoding="utf-8") as handle:
                data = json.load(handle)
            break
        except FileNotFoundError:
            return None
        except ValueError:
            return INVALID
        except OSError as exc:
            if attempt == _READ_TRIES - 1:
                raise StoreUnreadable(path) from exc
            time.sleep(_READ_RETRY_WAIT)
    if isinstance(data, dict):
        legacy = "agents" not in data
        for field, kind in _NEW_FIELDS.items():
            if field not in data:
                data[field] = kind()
        if legacy and isinstance(data.get("tool_ids"), list) and isinstance(data.get("live_ids"), list):
            # A 0.3.x store: every recall and live id it holds is the main
            # thread's (0.3.x never recorded subagent recalls), so the main
            # thread keeps stubbing them once a subagent records the same id.
            seeded = []
            for fid in data["tool_ids"] + data["live_ids"]:
                if ct_ledger.valid_id(fid) and fid not in seeded:
                    seeded.append(fid)
            data["agents"][""] = {"keys": [], "ids": seeded}
    return data if _valid_store(data, session_id) else INVALID


_atomic_write = ct_hook_store.atomic_write


def save_store(ddir, session_id, store):
    store["updated"] = time.time()
    _atomic_write(session_path(ddir, session_id), store)


def _forget(ddir, session_id):
    """Last-resort fail-closed: a store we could not latch OFF is removed."""
    try:
        os.remove(session_path(ddir, session_id))
    except OSError:
        pass


locked = ct_hook_store.locked


def _read_store(ddir, sid):
    """A short locked read, for callers that treat INVALID like no store."""
    with locked(session_path(ddir, sid)):
        store = load_store(ddir, sid)
    return None if store is INVALID else store


def _latch_invalid(ddir, sid, block="", boot_ids=()):
    """Mid-session INVALID store: its delivered ids are unknowable, so latch
    the session OFF. The caller holds the session lock."""
    store = new_store(sid, "off", block, list(boot_ids), off_reason="invalid_store")
    save_store(ddir, sid, store)
    return store


def _io_failed(env, sid, failure_class, channel="UserPromptSubmit", **detail):
    """An expected store I/O failure, called from its except block: one log
    line with the traceback, then the classified skip (spec D4)."""
    logger.debug("wisdom-cc: store io failed (%s)", failure_class, exc_info=True)
    return _skip(sid, failure_class, env, channel=channel, **detail)


def _act_io_failed(view, sid, failure_class, **detail):
    """_io_failed for the activity (PostToolBatch) skip path."""
    logger.debug("wisdom-cc: store io failed (%s)", failure_class, exc_info=True)
    return _act_skip(view, sid, failure_class, record=True, **detail)


def prune(ddir, now=None, max_age=STORE_MAX_AGE):
    """Remove session stores not touched in max_age (lock files are kept:
    see ct_hook_store)."""
    ct_hook_store.prune(_sessions_dir(ddir), now=now, max_age=max_age)


# ---------------------------------------------------------------------------
# persisted breaker (D8) — each hook is its own process
# ---------------------------------------------------------------------------


PersistedBreaker = ct_hook_store.PersistedBreaker


# ---------------------------------------------------------------------------
# provenance (D5) + main thread (D6)
# ---------------------------------------------------------------------------


def _nonempty_str(value):
    return isinstance(value, str) and bool(value.strip())


def _in_subagent(payload):
    return _nonempty_str(payload.get("agent_id"))


def is_genuine_user_turn(payload):
    """True only when the payload proves a main-thread, user-typed prompt."""
    if not isinstance(payload, dict):
        return False
    if payload.get("hook_event_name") != "UserPromptSubmit":
        return False
    if not _nonempty_str(payload.get("session_id")) or not _nonempty_str(payload.get("prompt_id")):
        return False
    if _in_subagent(payload):
        return False
    prompt = payload.get("prompt")
    if not _nonempty_str(prompt):
        return False
    return _ENVELOPE_RE.match(prompt.lstrip()) is None


def _skip(session_id, failure_class, env=None, channel="UserPromptSubmit", **detail):
    logger.debug("wisdom-cc: skip session=%s class=%s", session_id or "<empty>", failure_class)
    ct_wisdom_verbose.record_non_delivery(dict(detail, host="claude-code", channel=channel, session_id=session_id, reason=failure_class), env=ct_env.merged_env(env))
    return None


# ---------------------------------------------------------------------------
# SessionStart (D7)
# ---------------------------------------------------------------------------


def render_bootstrap(view, cwd, ddir=None):
    """The bootstrap block for this session (the `ct wisdom brief`, else the
    seed recall; `ct-fact:` markers on titles), or "" on any failure class.
    The `ct` path and the learned brief capability come from the `ct.json`
    cache when `ddir` is set. A missing or unspawnable cached binary is
    dropped and re-resolved once."""
    try:
        deadline = _clock() + SESSION_START_BUDGET
        wdir = _wdir(ddir) if ddir else None
        session_cwd = cwd if isinstance(cwd, str) else ""
        result = path = None
        for attempt in (0, 1):
            cached = read_ct_cache(wdir, view) if wdir else None
            if cached is not None:
                path, brief_capable = cached["path"], cached["brief"]
            else:
                path, _dclass = ct_wisdom.discover_ct(env=view)
                brief_capable = None
                if path is None:
                    return ""
            sig = _file_sig(path)  # before the probe: the flag belongs to this binary
            # The child inherits os.environ, so that is what the cwd-safety
            # check must see.
            result = ct_wisdom.fetch_bootstrap(
                path, session_cwd, env=os.environ, deadline=deadline, brief_capable=brief_capable)
            if result.failure == "spawn" and attempt == 0:
                ct_wisdom.reset_discovery_cache()
                if wdir:
                    drop_ct_cache(wdir)
                continue
            break
        # Learned in this call. Not after a spawn failure: the cache was just
        # dropped, and rewriting it would send the next session to the
        # binary that failed to start (one more failed spawn) first.
        if wdir and brief_capable is None and result.brief is not None and result.failure != "spawn":
            write_ct_cache(wdir, view, path, brief=result.brief, sig=sig)
        if result.failure is not None or not result.entries:
            return ""
        return ct_wisdom.render_block(result.entries, result.index, whole_only=(result.source == "brief"))
    except Exception:
        logger.debug("wisdom-cc: bootstrap render failed", exc_info=True)
        return ""


def session_start(payload, env=None, render=None):
    """Apply the SessionStart source rules; return the bootstrap text to
    append after the status section ("" for none). Never raises."""
    try:
        return _session_start(payload, env, render)
    except Exception:
        logger.debug("wisdom-cc: session start failed", exc_info=True)
        return ""


def _session_start(payload, env, render):
    if not isinstance(payload, dict):
        return ""
    sid = payload.get("session_id")
    if not _nonempty_str(sid):
        return ""
    view = ct_env.merged_env(env)
    source = payload.get("source")
    rendered = []
    ddir = data_dir(view)

    def block():
        if not rendered:
            fn = render or (lambda: render_bootstrap(view, payload.get("cwd"), ddir))
            text = fn()
            rendered.append(text if isinstance(text, str) else "")
        return rendered[0]

    if ddir is None:
        # No store: the block still renders; live delivery stays off because
        # every later trigger finds no store.
        return block()
    unreadable = False
    try:
        try:
            store = _read_store(ddir, sid)
        except LockTimeout:
            store = load_store(ddir, sid)  # unlocked-read: rule-2 fallback
            if store is INVALID:
                store = None
    except StoreUnreadable:
        # Unknown, not absent: nothing below may treat it as a new session.
        _io_failed(env, sid, "store_busy", channel='SessionStart')
        store, unreadable = None, True

    if source == "compact":
        # The store survives compaction (D7): delivery continues and the
        # stored block is replayed byte-identically — the original went out
        # with the pre-boundary history. No store: render, record nothing.
        return store["bootstrap_block"] if store is not None else block()

    try:
        if source == "startup" or (source == "clear" and store is None and not unreadable):
            text = block()
            new = new_store(sid, "on", text, ct_ledger.scan_ids(text))
            with locked(session_path(ddir, sid)):
                save_store(ddir, sid, new)
            prune(ddir)
            return text
        if source == "resume" and store is not None:
            # The original block is in the replayed transcript (F7): do not
            # emit it again. OFF for life; there is no re-arm path.
            with locked(session_path(ddir, sid)):
                try:
                    current = load_store(ddir, sid) or store
                except StoreUnreadable:
                    _io_failed(env, sid, "store_busy", channel='SessionStart')
                    current = store
                if current is INVALID:
                    # opus-review m1: the first read was valid — carry its
                    # block and ids into the OFF latch so a later compact
                    # can still replay the original delivery (rule 2).
                    _latch_invalid(ddir, sid, store["bootstrap_block"],
                                   store["bootstrap_ids"])
                    return ""
                if current["state"] != "off":
                    current["state"] = "off"
                    current["off_reason"] = "resume"
                save_store(ddir, sid, current)
            return ""
        if source == "clear":
            reason = "clear_same_id"
        elif source == "resume":
            reason = "resume"
        elif source == "fork":
            reason = "fork"
        else:
            reason = "unknown_source"
        text = block()
        with locked(session_path(ddir, sid)):
            current = load_store(ddir, sid)
            if current is INVALID:
                _latch_invalid(ddir, sid, text, ct_ledger.scan_ids(text))
                # F7/rule 1: on resume the original block is already in
                # the replayed transcript — emit nothing rather than the
                # fresh re-render of the same facts (Opus-review M1).
                return "" if source == "resume" else text
            if current is None:
                current = new_store(sid, "off", text, ct_ledger.scan_ids(text), off_reason=reason)
            else:
                if current["state"] != "off":
                    current["state"] = "off"
                    current["off_reason"] = reason
                current["bootstrap_block"] = text
                note_ids(current, "bootstrap_ids", ct_ledger.scan_ids(text))
            save_store(ddir, sid, current)
        return text
    except Exception:
        # Could not record the rule: remove the store so every later trigger
        # fails closed instead of trusting a stale ON record.
        logger.debug("wisdom-cc: store update failed", exc_info=True)
        _forget(ddir, sid)
        return block()


# ---------------------------------------------------------------------------
# UserPromptSubmit (D8)
# ---------------------------------------------------------------------------


def user_prompt_submit(payload, env=None):
    """Return the UserPromptSubmit directive, or None to inject nothing."""
    try:
        return _user_prompt_submit(payload, env)
    except Exception:
        logger.debug("wisdom-cc: live hook failed", exc_info=True)
        return None


def _user_prompt_submit(payload, env):
    if not is_genuine_user_turn(payload):
        return _skip(payload.get("session_id") if isinstance(payload, dict) else None, "provenance", env)
    sid = payload["session_id"]
    view = ct_env.merged_env(env)
    ddir = data_dir(view)
    if ddir is None:
        return _skip(sid, "no_data_dir", env)
    try:
        store = _read_store(ddir, sid)
    except LockTimeout:
        return _skip(sid, "lock_timeout", env)
    except StoreUnreadable:
        return _io_failed(env, sid, "store_busy", channel='UserPromptSubmit')
    if store is None:
        return _skip(sid, "no_store", env)
    if store["state"] != "on":  # latching OFF switch, before anything else
        return _skip(sid, "delivery_off", env)
    breaker = PersistedBreaker(breaker_path(ddir))
    if breaker.is_open():
        return _skip(sid, "breaker_open", env)
    query = ct_wisdom_live.user_text(payload["prompt"])
    if not query:
        return _skip(sid, "empty_query", env)
    path, dclass = ct_wisdom.discover_ct(env=view)
    if path is None:
        return _skip(sid, dclass or "discovery_miss", env)
    capable = ct_wisdom_live.has_match_capability(path)
    if not capable:
        return _skip(sid, "probe_timeout" if capable is None else "capability_missing", env)

    result, rclass, _sent = ct_wisdom_live.match_wisdom(
        path, query, ct_wisdom_live.LIVE_MAX_PER_TURN, exclude_of(store)
    )
    if rclass is not None:
        if rclass in ("timeout", "exit"):
            breaker.record_failure()
        elif rclass == "spawn":
            ct_wisdom.reset_discovery_cache()
            ct_wisdom_live.reset_capability_cache()
        return _skip(sid, rclass, env)
    breaker.record_success()

    # Re-read under the lock: a parallel PostToolUse may have noted ids while
    # `ct wisdom match` ran; the post-filter must see them. The store is
    # written BEFORE the block is emitted (D4: at-most-once).
    try:
        with locked(session_path(ddir, sid)):
            current = load_store(ddir, sid)
            if current is None or current is INVALID or current["state"] != "on":
                return _skip(sid, "store_changed", env)
            block, delivered = ct_wisdom_live.render_live_block(
                result["entries"], result["corrections"], ledger_of(current)
            )
            if not block:
                return _skip(sid, "zero_hits", env, query=query, result=result, ledger=ledger_of(current))
            try:
                save_store(ddir, sid, note_ids(current, "live_ids", delivered))
            except OSError:
                return _io_failed(env, sid, "store_failed", channel='UserPromptSubmit')
    except StoreUnreadable:
        return _io_failed(env, sid, "store_busy", channel='UserPromptSubmit')
    logger.debug("wisdom-cc: deliver session=%s ids=%s", sid, ",".join(delivered))
    ct_wisdom_verbose.record_delivery({"host": "claude-code", "channel": "UserPromptSubmit", "session_id": sid, "query": query, "result": result, "ledger": ledger_of(current) - set(delivered), "delivered": list(delivered), "block": block}, env=view)
    return {"hookSpecificOutput": {"hookEventName": "UserPromptSubmit",
                                   "additionalContext": block}}


# ---------------------------------------------------------------------------
# PostToolUse (D9)
# ---------------------------------------------------------------------------


def _stub(fact_id):
    # Same stub as Hermes ct_tool_dedup (option A: the agent still sees the hit).
    return {"id": fact_id, "in_context": True,
            "note": "already in context: ct-fact:%s" % fact_id}


def _rewrite_text(text, ledger, new_ids):
    """Rewrite one CT recall JSON text; returns (new_text | None, stubbed)."""
    try:
        inner = json.loads(text)
    except ValueError:
        return None, 0
    if not isinstance(inner, dict) or not isinstance(inner.get("wiki_entries"), list):
        return None, 0
    rewritten, stubbed = [], 0
    for entry in inner["wiki_entries"]:
        fact_id = entry.get("id") if isinstance(entry, dict) else None
        if not ct_ledger.valid_id(fact_id):
            rewritten.append(entry)
        elif fact_id in ledger:
            rewritten.append(_stub(fact_id))
            stubbed += 1
        else:
            rewritten.append(entry)
            if fact_id not in new_ids:
                new_ids.append(fact_id)
    if not stubbed:
        return None, 0
    inner["wiki_entries"] = rewritten
    return json.dumps(inner, ensure_ascii=False), stubbed


def _rewrite_blocks(blocks, ledger, new_ids):
    out, stubbed = [], 0
    for block in blocks:
        if isinstance(block, dict) and block.get("type") == "text" and isinstance(block.get("text"), str):
            text, count = _rewrite_text(block["text"], ledger, new_ids)
            if text is not None:
                block = dict(block, text=text)
                stubbed += count
        out.append(block)
    return out, stubbed


def rewrite_response(response, ledger):
    """(updated_response | None, new_ids): the ONE parser of a CT recall
    result. The response keeps its shape: the MCP content-block list
    (PostToolUse, F8), a dict with a `content` list, a raw JSON envelope
    string, or a string holding a serialized block list (the PostToolBatch
    `tool_response`, H2). new_ids are the valid ids not in `ledger`."""
    new_ids = []
    if isinstance(response, list):
        blocks, stubbed = _rewrite_blocks(response, ledger, new_ids)
        return (blocks if stubbed else None), new_ids
    if isinstance(response, dict) and isinstance(response.get("content"), list):
        blocks, stubbed = _rewrite_blocks(response["content"], ledger, new_ids)
        return (dict(response, content=blocks) if stubbed else None), new_ids
    if isinstance(response, str):
        try:
            parsed = json.loads(response)
        except ValueError:
            return None, new_ids
        if isinstance(parsed, list):
            blocks, stubbed = _rewrite_blocks(parsed, ledger, new_ids)
            return (json.dumps(blocks, ensure_ascii=False) if stubbed else None), new_ids
        text, _stubbed = _rewrite_text(response, ledger, new_ids)
        return text, new_ids
    return None, new_ids


is_recall_tool = cc_activity.is_recall_tool


def post_tool_use(payload, env=None):
    """Return the PostToolUse directive, or None to leave the output as is."""
    try:
        return _post_tool_use(payload, env)
    except Exception:
        logger.debug("wisdom-cc: tool dedup failed", exc_info=True)
        return None


def _post_tool_use(payload, env):
    if not isinstance(payload, dict):
        return None
    if payload.get("tool_name") in ACTIVITY_TOOLS:
        return record_executed(payload, env)
    if not is_recall_tool(payload.get("tool_name")):
        return None
    sid = payload.get("session_id")
    if not _nonempty_str(sid):
        return None
    ddir = data_dir(ct_env.merged_env(env))
    if ddir is None:
        return None
    agent = payload.get("agent_id") if _in_subagent(payload) else ""
    try:
        with locked(session_path(ddir, sid)):
            store = load_store(ddir, sid)
            if store is None or store is INVALID or store["state"] != "on":
                return None
            # Stub only what is in THIS agent's own context; record every new id
            # in the shared ledger and in the agent's context (spec 2026-10-17 D8).
            updated, new_ids = rewrite_response(payload.get("tool_response"),
                                                context_ids(store, agent))
            if new_ids:
                note_ids(store, "tool_ids", new_ids)
                note_agent_ids(store, agent, new_ids)
                try:
                    save_store(ddir, sid, store)
                except OSError:
                    # The stub only removes repeats, so still return it (R1).
                    _io_failed(env, sid, "store_failed", channel='PostToolUse')
    except StoreUnreadable:
        return _io_failed(env, sid, "store_busy", channel='PostToolUse')
    if updated is None:
        return None
    return {"hookSpecificOutput": {"hookEventName": "PostToolUse",
                                   "updatedToolOutput": updated}}


# ---------------------------------------------------------------------------
# executed record (spec 2026-10-17 D3)
# ---------------------------------------------------------------------------


def record_executed(payload, env=None):
    """PostToolUse / PostToolUseFailure of an activity tool: remember that
    this tool_use_id really ran (a denied call fires neither event, H3).
    Emits nothing; never raises."""
    try:
        sid, use_id = payload.get("session_id"), payload.get("tool_use_id")
        if not _nonempty_str(sid) or not isinstance(use_id, str) or not _USE_ID_RE.match(use_id):
            return None
        if payload.get("tool_name") not in ACTIVITY_TOOLS:
            return None
        ddir = data_dir(ct_env.merged_env(env))
        if ddir is None:
            return None
        with locked(session_path(ddir, sid)):
            store = load_store(ddir, sid)
            if (store is None or store is INVALID or store["state"] != "on"
                    or use_id in store["executed"]):
                return None
            store["executed"] = (store["executed"] + [use_id])[-EXECUTED_MAX:]
            save_store(ddir, sid, store)
    except StoreUnreadable:
        _io_failed(env, sid, "store_busy", channel='PostToolUse')
    except LockTimeout:
        logger.debug("wisdom-cc: executed record failed", exc_info=True)
    except OSError:
        _io_failed(env, sid, "store_failed", channel='PostToolUse')
    except Exception:
        logger.debug("wisdom-cc: executed record failed", exc_info=True)
    return None


# ---------------------------------------------------------------------------
# ct cache (spec 2026-10-17 D10; the Docker Agent rule) — every hook is a
# fresh process, so the accepted ct path and its capability are persisted
# ---------------------------------------------------------------------------


def _ct_cache_path(wdir):
    return os.path.join(wdir, "ct.json")


def _file_sig(path):
    try:
        st = os.stat(path)
    except (OSError, TypeError, ValueError):
        return None
    return [st.st_size, int(st.st_mtime)]


def discovery_key(view):
    """A digest of what `ct` discovery depends on, so a cache written under
    one environment view is never trusted under another."""
    parts = [view.get(k) or "" for k in ("PATH", "HOME", "USERPROFILE", "LOCALAPPDATA")]
    return hashlib.sha256("\0".join(parts).encode("utf-8", "replace")).hexdigest()


def _read_ct_record(wdir, view, now):
    """The raw cache record when valid (path, sig, at, view) and unexpired,
    else None. The binary is not stat-checked here."""
    try:
        with open(_ct_cache_path(wdir), encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    path, sig, at = data.get("path"), data.get("sig"), data.get("at")
    if not isinstance(path, str) or not isinstance(sig, list) or not isinstance(at, (int, float)):
        return None
    if data.get("view") != discovery_key(view) or now - at > CT_CACHE_MAX_AGE:
        return None
    return data


def read_ct_cache(wdir, view, now=None):
    """{"path", "capable", "brief", "targets"} from a fresh cache written
    under this view whose binary still exists unchanged, else None. `capable`
    (`wisdom match`), `brief` and `targets` (the three target flags) are each
    True/False, or None when not yet learned."""
    now = time.time() if now is None else now
    data = _read_ct_record(wdir, view, now)
    if data is None:
        return None
    current = _file_sig(data["path"])
    if current is None or data["sig"] != current:
        return None
    targets = data["targets"] if isinstance(data.get("targets"), bool) else None
    marker = data.get("targets_failed_at")
    if isinstance(marker, (int, float)) and not isinstance(marker, bool):
        # A numeric marker decides `targets`; any stored `targets` is ignored.
        targets = False if 0 <= now - marker < ct_wisdom_live.TARGETS_FAIL_TTL else None
    return {"path": data["path"],
            "capable": data["capable"] if isinstance(data.get("capable"), bool) else None,
            "brief": data["brief"] if isinstance(data.get("brief"), bool) else None,
            "targets": targets}


def write_ct_cache(wdir, view, path, capable=None, brief=None, targets=None, sig=None,
                   targets_failed_at=None):
    """Record what is known about `path`, merging into an unexpired record
    with the same path, sig and view; anything else replaces the record.

    `sig`, when given, is the binary's signature taken BEFORE the probe that
    learned `capable`/`brief`/`targets`: if the binary was replaced since,
    nothing is written, so an answer is only ever stored under the binary
    that reported it."""
    current = _file_sig(path)
    if current is None or (sig is not None and sig != current):
        return
    sig = current
    now = time.time()
    record = {"path": path, "sig": sig, "at": now, "view": discovery_key(view)}
    old = _read_ct_record(wdir, view, now)
    if old is not None and old["path"] == path and old["sig"] == sig:
        record["at"] = old["at"]  # a merge never extends the other field's life
        for key in ("capable", "brief", "targets"):
            if isinstance(old.get(key), bool):
                record[key] = old[key]
        old_mark = old.get("targets_failed_at")
        if (targets is None and isinstance(old_mark, (int, float))
                and not isinstance(old_mark, bool)):
            record["targets_failed_at"] = old_mark
    if capable is not None:
        record["capable"] = bool(capable)
    if brief is not None:
        record["brief"] = bool(brief)
    if targets is not None:
        record["targets"] = bool(targets)
    if targets_failed_at is not None:
        record["targets_failed_at"] = targets_failed_at
        record.pop("targets", None)
    try:
        _atomic_write(_ct_cache_path(wdir), record)
    except OSError:
        pass


def drop_ct_targets(wdir, view, path):
    """Rewrite a matching record without `targets`, keeping `at`, `capable`
    and `brief` (a flag call that exited non-zero: the stored target answer
    may be stale, so the next hook re-probes). Never raises.

    Bounds: the read-modify-write assumes single-flight per workspace — a
    concurrent hook's update between the read and the write is lost
    (bounded: a lost `targets` answer is healed by the next probe write,
    normally in `activity_targets` — after a drop the record still carries
    `capable`, so `find_ct` returns on the cache hit and never writes); a
    lost concurrent `brief` update is re-learned by the next SessionStart
    brief probe. The drop does not re-check expiry/signature; that is
    harmless, since `read_ct_cache` still treats an expired record as
    expired.

    An existing `targets_failed_at` marker is intentionally KEPT here:
    a confirmed flag failure stays positional until TTL even when the
    follow-up check probe times out and this drop runs (PR #118 rung-3).
    """
    try:
        with open(_ct_cache_path(wdir), encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return
    if (not isinstance(data, dict) or data.get("path") != path
            or data.get("view") != discovery_key(view)):
        return
    data.pop("targets", None)
    try:
        _atomic_write(_ct_cache_path(wdir), data)
    except OSError:
        pass


def mark_ct_targets_failed(wdir, view, path, sig):
    """Record that a flag call on `path` exited non-zero although the check
    probe says the flags exist: write `targets_failed_at` (no `targets`
    field) with `capable=True`, under the pre-probe signature `sig`. While
    the marker is younger than TARGETS_FAIL_TTL `read_ct_cache` reports
    `targets` False. `sig is None` writes nothing. Never raises.

    Bounds: the write is read-modify-write and a concurrent hook's update can
    lose it; a lost mark costs one more probe, flag call and breaker charge
    (the breaker opens from this cause only if two marks in a row are lost).
    When the marker ages out, `targets` reads as unknown and the next hook
    re-probes. Flag calls already in flight when the mark lands may still
    fail and charge the breaker once each. A mark written into an old
    record keeps that record's `at`, so it can expire with the record at
    CT_CACHE_MAX_AGE before its own TTL (same cost class as the lost-write
    bound: one extra probe, flag call and charge)."""
    if sig is None:
        return
    try:
        write_ct_cache(wdir, view, path, capable=True, sig=sig,
                       targets_failed_at=time.time())
    except Exception:
        logger.debug("wisdom-cc: mark_ct_targets_failed failed", exc_info=True)


def settle_ct_flag_exit(wdir, view, path, answer, sig):
    """React to a flag call that exited non-zero, given the check probe's
    `answer` (capable, targets) or None when it did not run/finish. None →
    drop the stored targets answer; no `sig` → nothing; (True, True) → mark
    the flags failed; else store the probe's answer. Never raises."""
    try:
        if answer is None:
            drop_ct_targets(wdir, view, path)
            return
        if sig is None:
            return
        if answer == (True, True):
            mark_ct_targets_failed(wdir, view, path, sig)
        else:
            capable = answer[0]
            write_ct_cache(wdir, view, path, capable, targets=False, sig=sig)
    except Exception:
        logger.debug("wisdom-cc: settle_ct_flag_exit failed", exc_info=True)


def read_ct_miss(wdir, view, now=None):
    """The failure class of a discovery miss recorded under this view less
    than CT_MISS_TTL ago, else None."""
    now = time.time() if now is None else now
    try:
        with open(_ct_cache_path(wdir), encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("miss"), str):
        return None
    at = data.get("at")
    if data.get("view") != discovery_key(view) or not isinstance(at, (int, float)):
        return None
    return data["miss"] if 0 <= now - at <= CT_MISS_TTL else None


def write_ct_miss(wdir, view, dclass):
    try:
        _atomic_write(_ct_cache_path(wdir), {"miss": dclass, "at": time.time(),
                                             "view": discovery_key(view)})
    except OSError:
        pass


def drop_ct_cache(wdir):
    try:
        os.remove(_ct_cache_path(wdir))
    except OSError:
        pass


def find_ct(wdir, view, deadline):
    """(path, failure_class): a `ct` with `wisdom match`, from the cache or
    discovered and probed (each probe started only while it fits before
    `deadline`)."""
    cached = read_ct_cache(wdir, view)
    if cached is not None and cached["capable"] is not None:
        return (cached["path"], None) if cached["capable"] else (None, "capability_missing")
    if cached is None and read_ct_miss(wdir, view) is not None:
        # A recent miss: no probe and no second notice until the TTL ends.
        return None, MISS_CACHED
    if deadline - _clock() < ct_wisdom.PROBE_TIMEOUT:
        return None, "budget"
    if cached is not None:
        path = cached["path"]  # capability unknown (only the brief was recorded)
    else:
        path, dclass = ct_wisdom.discover_ct(env=view)
        if path is None:
            write_ct_miss(wdir, view, dclass or "discovery_miss")
            return None, dclass or "discovery_miss"
    if deadline - _clock() < ct_wisdom.PROBE_TIMEOUT:
        return None, "budget"
    # The pre-probe signature: an answer is only stored under the binary
    # that reported it (a binary replaced mid-probe stores nothing).
    sig = _file_sig(path)
    capable = ct_wisdom_live.has_match_capability(path)
    if capable is not None:
        write_ct_cache(wdir, view, path, capable,
                       # Defensive only: a one-shot hook process never has the
                       # in-process mark set before find_ct runs.
                       targets=(None if ct_wisdom_live.targets_failed(path)
                                else ct_wisdom_live.has_target_flags(path)),
                       sig=sig)
    if not capable:
        return None, "probe_timeout" if capable is None else "capability_missing"
    return path, None


def activity_targets(wdir, view, path, deadline):
    """(flags, skip_class): whether this `ct` advertises the three target
    flags, learned in order — the in-process memo, the ct.json `targets`
    field, else a probe started only while PROBE_TIMEOUT + LIVE_TIMEOUT
    still fits before `deadline`. A non-None class is a skip. A capable
    probe writes `capable` and `targets` under the pre-probe signature and
    returns (flags, None); a not-capable probe writes `capable: False` and
    returns (False, "capability_missing"); a probe that times out or fails
    to spawn says nothing — (False, None), no write, no breaker charge."""
    flags = ct_wisdom_live.has_target_flags(path)
    if flags is not None:
        return flags, None
    cached = read_ct_cache(wdir, view)
    if cached is not None and cached["path"] == path and cached["targets"] is not None:
        return cached["targets"], None
    if deadline - _clock() < ct_wisdom.PROBE_TIMEOUT + ct_wisdom_live.LIVE_TIMEOUT:
        return False, None
    sig = _file_sig(path)
    capable = ct_wisdom_live.has_match_capability(path)
    flags = ct_wisdom_live.has_target_flags(path)
    if capable is None or flags is None:
        # The probe said nothing about the flags (timeout/OSError, or a
        # capability memo that predates the target-flag answer).
        return False, None
    write_ct_cache(wdir, view, path, capable, targets=flags, sig=sig)
    if not capable:
        return False, "capability_missing"
    return flags, None


# ---------------------------------------------------------------------------
# PostToolBatch: autonomous-work delivery (spec 2026-10-17)
# ---------------------------------------------------------------------------


def _wdir(ddir):
    return os.path.join(ddir, "wisdom")


def _record(kind, view, event):
    try:
        event = dict(event, host=HOST, channel="activity")
        if kind == "delivery":
            ct_wisdom_verbose.record_delivery(event, env=view)
        else:
            ct_wisdom_verbose.record_non_delivery(event, env=view)
    except Exception:  # pragma: no cover - the recorder never raises
        pass


def _act_skip(view, session_id, failure_class, record=False, **detail):
    logger.debug("wisdom-cc: activity skip session=%s class=%s",
                 session_id or "<empty>", failure_class)
    if record:
        _record("skip", view, dict(detail, session_id=session_id, reason=failure_class))
    return None


def recall_response_ids(response):
    """Valid wiki-entry ids of a CT recall result in any shape (the one
    parser, rewrite_response, with nothing to stub)."""
    return rewrite_response(response, set())[1]


def corrections_for(corrections, store, agent):
    """The corrections the RECEIVING agent may get: only those superseding a
    fact in its own context (context_ids), each limited to those ids. A
    correction for a fact only another context holds is left for that
    context (not delivered here, so not recorded)."""
    own = context_ids(store, agent)
    out = []
    for c in corrections if isinstance(corrections, list) else []:
        supersedes = c.get("supersedes") if isinstance(c, dict) else None
        kept = [s for s in supersedes if s in own] if isinstance(supersedes, list) else []
        if kept:
            out.append(dict(c, supersedes=kept))
    return out


def _release_key(ddir, sid, agent, key):
    """A started query got no genuine answer: forget its key so a later step
    can try again (DSH final review). Never raises."""
    try:
        with locked(session_path(ddir, sid)):
            cur = load_store(ddir, sid)
            entry = (cur["agents"].get(agent)
                     if cur is not None and cur is not INVALID else None)
            if entry is not None and key in entry["keys"]:
                entry["keys"].remove(key)
                save_store(ddir, sid, cur)
    except StoreUnreadable:
        _io_failed(None, sid, "store_busy", channel='PostToolUse')
    except LockTimeout:
        logger.debug("wisdom-cc: key release failed", exc_info=True)
    except OSError:
        _io_failed(None, sid, "store_failed", channel='PostToolUse')
    except Exception:
        logger.debug("wisdom-cc: key release failed", exc_info=True)


def _after_ct_failure(wdir, rclass, breaker):
    if rclass in ("timeout", "exit"):
        breaker.record_failure()
    elif rclass == "spawn":
        drop_ct_cache(wdir)
        ct_wisdom.reset_discovery_cache()
        ct_wisdom_live.reset_capability_cache()


def post_tool_batch(payload, env=None):
    """Return the PostToolBatch directive, or None to inject nothing."""
    try:
        return _post_tool_batch(payload, env)
    except Exception:
        logger.debug("wisdom-cc: activity hook failed", exc_info=True)
        return None


def _post_tool_batch(payload, env):
    sid, calls = payload.get("session_id"), payload.get("tool_calls")
    view = ct_env.merged_env(env)
    if not _nonempty_str(sid) or not isinstance(calls, list):
        return _act_skip(view, sid, "no_payload")
    ddir = data_dir(view)
    if ddir is None:
        return _act_skip(view, sid, "no_data_dir")
    try:
        store = _read_store(ddir, sid)
    except LockTimeout:
        return _act_skip(view, sid, "lock_timeout")
    except StoreUnreadable:
        return _act_io_failed(view, sid, "store_busy")
    if store is None:
        return _act_skip(view, sid, "no_store")
    if store["state"] != "on":  # the latch (resume, fork, clear_same_id), before anything
        return _act_skip(view, sid, "delivery_off")
    agent = payload.get("agent_id") if _in_subagent(payload) else ""
    cwd = payload.get("cwd")

    recall_ids, candidates = [], []
    for c in calls:
        if not isinstance(c, dict):
            continue
        name = c.get("tool_name")
        if cc_activity.is_ct_tool(name):  # decision 6: never a trigger
            if cc_activity.is_recall_tool(name):
                recall_ids += recall_response_ids(c.get("tool_response"))
            continue
        if name not in cc_activity.TOOL_MAP or not isinstance(c.get("tool_use_id"), str):
            continue
        args = c.get("tool_input")
        activity = cc_activity.activity_for(name, args if isinstance(args, dict) else None,
                                            cwd, view)
        if activity is not None and cc_activity.query_for(activity):
            candidates.append((c["tool_use_id"], name, activity))
    if not recall_ids and not candidates:
        return _act_skip(view, sid, "no_activity")
    breaker = PersistedBreaker(breaker_path(ddir))

    # Phase A (locked): ledger the batch's recall ids; claim this agent's key
    # for the first executed call with a new one. Never held across a ct call.
    chosen, why = None, "no_activity"
    try:
        with locked(session_path(ddir, sid)):
            cur = load_store(ddir, sid)
            if cur is None or cur is INVALID or cur["state"] != "on":
                return _act_skip(view, sid, "store_changed")
            changed = bool(recall_ids)
            note_ids(cur, "tool_ids", recall_ids)
            note_agent_ids(cur, agent, recall_ids)
            executed = set(cur["executed"])
            entry = agent_entry(cur, agent)
            if entry is None:
                # An evicted subagent: what its context holds is unknown, so
                # it gets no activity delivery (fail closed, spec D8).
                candidates, why = [], "agent_evicted"
            keys = entry["keys"] if entry is not None else []
            for use_id, name, activity in candidates:
                if use_id not in executed:
                    why = "not_executed" if why == "no_activity" else why
                    continue  # denied or never ran (D3)
                key = json.dumps(list(activity.key))
                if key in keys:
                    keys.remove(key)  # LRU: a seen key moves to the end (Hermes admit)
                    keys.append(key)
                    changed, why = True, "seen_key"
                    continue
                chosen = (name, activity, key)
                break
            if chosen is not None and breaker.is_open():
                why = "breaker_open"
                _act_skip(view, sid, why, record=True,
                          query=cc_activity.query_for(chosen[1]), activity=chosen[1].line)
                chosen = None
            if chosen is not None:
                keys.append(chosen[2])
                del keys[:-RECENT_KEYS_MAX]
                changed = True
            if changed:
                save_store(ddir, sid, cur)
            exclude = exclude_of(cur)
    except LockTimeout:
        return _act_skip(view, sid, "lock_timeout")
    except StoreUnreadable:
        return _act_io_failed(view, sid, "store_busy")
    except OSError:
        return _act_io_failed(view, sid, "store_failed")
    if chosen is None:
        return None if why == "breaker_open" else _act_skip(view, sid, why)
    name, activity, key = chosen
    query = cc_activity.query_for(activity)
    base = {"query": query, "activity": activity.line, "tool_name": name,
            "agent_id": agent or None}

    # Phase B: the CT call, outside the lock, inside one wall budget.
    wdir = _wdir(ddir)
    try:
        deadline = _clock() + ACTIVITY_CT_BUDGET
        path, fclass = find_ct(wdir, view, deadline)
        if path is None:
            _release_key(ddir, sid, agent, key)
            return _act_skip(view, sid, fclass, record=fclass != MISS_CACHED, **base)
        if deadline - _clock() < ct_wisdom_live.LIVE_TIMEOUT:
            breaker.record_failure()
            _release_key(ddir, sid, agent, key)
            return _act_skip(view, sid, "budget", record=True, **base)
        flags, tclass = activity_targets(wdir, view, path, deadline)
        if tclass is not None:
            _release_key(ddir, sid, agent, key)
            return _act_skip(view, sid, tclass, record=True, **base)
        kind = ct_wisdom_activity.target_kind(activity) if flags else None
        cwd = activity.root if kind == "path" else None
        # match_wisdom reports which form it actually sent (3-tuple): a
        # `--path=` match only ran the flags when the root passed the safety
        # check at spawn time; an exit from a positional fallback says nothing
        # about the flags. The report, not a pre-call guess, drives the
        # reaction below.
        result, rclass, flag_call = ct_wisdom_live.match_wisdom(
            path, query, ct_wisdom_activity.ACTIVITY_MAX_PER_STEP, exclude,
            kind=kind, cwd=cwd)
        if rclass is not None:
            if rclass == "exit" and flag_call:
                # A failed flag call: settle it with a check probe (when the
                # budget still fits one) so a working-but-failing flag is
                # marked, not re-called every hook. Breaker charged once.
                if deadline - _clock() >= ct_wisdom.PROBE_TIMEOUT:
                    sig = _file_sig(path)
                    answer = ct_wisdom_live.probe_match_help(path)
                else:
                    answer = sig = None
                settle_ct_flag_exit(wdir, view, path, answer, sig)
                ct_wisdom_live.settle_flag_exit(path, answer)
                breaker.record_failure()
            else:
                _after_ct_failure(wdir, rclass, breaker)
            _release_key(ddir, sid, agent, key)
            return _act_skip(view, sid, rclass, record=True, **base)
        breaker.record_success()
    except Exception:
        logger.debug("wisdom-cc: activity ct call failed", exc_info=True)
        _release_key(ddir, sid, agent, key)
        return _act_skip(view, sid, "hook_failed", record=True, **base)

    # Phase C (locked): render against the ledger as it is NOW, record the
    # id, write, and only then emit (at-most-once, leg D4).
    try:
        with locked(session_path(ddir, sid)):
            cur = load_store(ddir, sid)
            if cur is None or cur is INVALID or cur["state"] != "on":
                return _act_skip(view, sid, "store_changed")
            ledger = ledger_of(cur)
            picked = None
            for item, superseded in cc_activity.render_candidates(
                    result["entries"], corrections_for(result["corrections"], cur, agent),
                    ledger):
                block = cc_activity.render_activity_block(item, superseded, activity)
                if block:
                    picked = (item["id"], block)
                    break
            if picked is None:
                # CT answered; nothing new survived: the key stays spent.
                return _act_skip(view, sid, "zero_hits", record=True, result=result,
                                 ledger=sorted(ledger), **base)
            note_ids(cur, "activity_ids", [picked[0]])
            note_agent_ids(cur, agent, [picked[0]])
            save_store(ddir, sid, cur)
    except LockTimeout:
        # Nothing was recorded or shown: free the key for a later step.
        _release_key(ddir, sid, agent, key)
        return _act_skip(view, sid, "lock_timeout", record=True, **base)
    except StoreUnreadable:
        return _act_io_failed(view, sid, "store_busy", **base)
    except OSError:
        # Unlike the LockTimeout branch, the key stays claimed here
        # (opus-review m6, intentional): the store may hold a partial
        # record this step can't verify, so a retry must NOT re-run the
        # activity — fail-closed beats double-delivery (rule 1).
        return _act_io_failed(view, sid, "store_failed", **base)
    logger.debug("wisdom-cc: activity deliver session=%s id=%s", sid, picked[0])
    _record("delivery", view, dict(base, session_id=sid, result=result, ledger=sorted(ledger),
                                   delivered=[picked[0]], block=picked[1]))
    return {"hookSpecificOutput": {"hookEventName": "PostToolBatch",
                                   "additionalContext": picked[1]}}


# ---------------------------------------------------------------------------
# entry point
# ---------------------------------------------------------------------------


def handle(payload, env=None):
    """Dispatch one hook payload; returns the directive dict or None."""
    if not isinstance(payload, dict):
        return None
    event = payload.get("hook_event_name")
    if event == "UserPromptSubmit":
        return user_prompt_submit(payload, env)
    if event == "PostToolUse":
        return post_tool_use(payload, env)
    if event == "PostToolUseFailure":
        return record_executed(payload, env)
    if event == "PostToolBatch":
        return post_tool_batch(payload, env)
    return None


def respond(payload, env=None):
    """handle() plus verbose mode: with CT_WISDOM_VERBOSE on, the notices the
    recorder produced become the top-level `systemMessage`, which Claude Code
    shows to the user and never sends to the model (verbose-mode spec D3).
    The directive's `hookSpecificOutput` is never touched. Never raises."""
    notices = []
    previous = ct_wisdom_verbose.set_sink(notices.append)
    try:
        directive = handle(payload, env)
    finally:
        ct_wisdom_verbose.set_sink(previous)
    if not notices:
        return directive
    try:
        return dict(directive or {}, systemMessage="\n\n".join(notices))
    except Exception:
        return directive


def main():
    try:
        raw = sys.stdin.read() if not sys.stdin.isatty() else ""
        payload = json.loads(raw) if raw.strip() else None
    except Exception:
        return
    directive = respond(payload)
    if directive:
        try:
            sys.stdout.write(json.dumps(directive, ensure_ascii=False) + "\n")
            sys.stdout.flush()
        except Exception:
            pass


if __name__ == "__main__":
    try:
        main()
    except Exception:
        pass
    sys.exit(0)
