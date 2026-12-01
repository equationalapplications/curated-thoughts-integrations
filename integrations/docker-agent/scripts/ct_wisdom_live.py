#!/usr/bin/env python3
"""ct_wisdom_live.py — relevance-timed mid-session wisdom delivery (Hermes).

Spec: docs/superpowers/specs/2026-10-06-intuitive-wisdom-live-delivery-design.md.

Once per user turn (Hermes `pre_llm_call`), ask CT which wisdom facts are
relevant to the user's message (`ct wisdom match`, CT owns the relevance
gate), drop anything already in context (transcript-derived ledger,
ct_ledger), and return {"context": block}. The host appends the block to the
turn's user message and persists the exact bytes for replay — the system
prompt is never touched.

Failure classes (all -> no delivery this turn, one debug line):
  empty_id, restored_unknown_bootstrap, breaker_open, empty_query,
  discovery_miss, probe_timeout, capability_missing, timeout, spawn, exit,
  parse_error, zero_hits.

Read-only: `ct` subprocess only. Stdlib only. Never raises.
"""

from __future__ import annotations

import json
import logging
import os
import re
import subprocess
import threading
import time
from collections import OrderedDict

import ct_ledger
import ct_wisdom
import ct_wisdom_verbose

logger = logging.getLogger(__name__)

# Frozen (spec "New module"); INTENT invariant 6: never raised to compensate
# for weak matching. There is no per-session cap (removed 2026-10-16): the
# per-turn limits bound each block, and the ledger's dedup bounds the total.
LIVE_MAX_PER_TURN = 2
LIVE_MAX_BLOCK_CHARS = 1200
LIVE_TIMEOUT = 3  # seconds; on the turn path
LIVE_QUERY_CHARS = 2000
EXCLUDE_MAX = 256
BREAKER_FAILS = 3
BREAKER_PAUSE = 300  # seconds
TARGETS_FAIL_TTL = 3600  # seconds a failed flag form stays off (spec 2026-12-01 D1)
FIRST_TURN_MAX_SESSIONS = 256  # matches LEDGER_CACHE_MAX; eviction beyond this
# is fail-closed (a later turn degrades to restored_unknown_bootstrap), never
# fail-open — safe on high-session gateway processes, just silently degraded.

LIVE_HEADING = "## Curated Thoughts — relevant now"
_ELLIPSIS = "…"

# ---------------------------------------------------------------------------
# capability probe
# ---------------------------------------------------------------------------

_capability = {}
_targets = {}
_targets_failed = {}  # ct_path -> monotonic time of the last flag-form exit
_capability_lock = threading.Lock()


def reset_capability_cache():
    """Clear the per-path capability, target-flag and failed-mark memos
    (tests; spawn-failure recovery)."""
    with _capability_lock:
        _capability.clear()
        _targets.clear()
        _targets_failed.clear()


def _help_has_target_flags(text):
    """True when clap help text advertises all three target flags (`--path`,
    `--command`, `--pattern`). Approximate flag-name matching (the
    target-flag regex, spec §6.2): each flag may appear anywhere, but a
    longer flag that merely starts with one (`--path-prefix`) is not a
    match. CRLF help counts."""
    return all(
        re.search(r"(?:^|[\s\[,])--%s(?=[\s=<\]]|$)" % flag, text, re.M) is not None
        for flag in ("path", "command", "pattern"))


def _forget_probe_locked(ct_path):
    """Drop everything the `--help` probe said about `ct_path`: the
    capability answer as well as the target-flag answer, so the next
    has_match_capability() call re-probes. Caller holds _capability_lock."""
    _capability.pop(ct_path, None)
    _targets.pop(ct_path, None)
    _targets_failed.pop(ct_path, None)


def probe_match_help(ct_path):
    """Spawn `ct wisdom match --help` once: (capable, flags), or None on a
    timeout or spawn failure. Reads and writes no memo. Public because the
    hosts call it once after a failed flag call (spec 2026-12-01 D1)."""
    try:
        proc = subprocess.run(
            [ct_path, "wisdom", "match", "--help"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=ct_wisdom.PROBE_TIMEOUT,
            cwd=os.path.expanduser("~"),
        )
    except (subprocess.TimeoutExpired, OSError):
        return None
    flags = _help_has_target_flags(proc.stdout.decode("utf-8", errors="replace"))
    # Gate on returncode too: a non-zero --help that still prints the
    # flags must not set _targets=True while _capability is False.
    return proc.returncode == 0, flags and proc.returncode == 0


def _mark_expired_locked(ct_path, clock):
    failed = _targets_failed.get(ct_path)
    return failed is not None and clock() - failed >= TARGETS_FAIL_TTL


def mark_targets_failed(ct_path, clock=time.monotonic):
    """A flag-form call to `ct_path` exited non-zero and its check probe
    has not answered yet: positional until settle_flag_exit() stores the
    answer (Hermes; spec 2026-12-01 D1, "Call sites"). Holds
    `_capability[ct_path]`, so a probe that started before the mark cannot
    overwrite it."""
    with _capability_lock:
        _capability.setdefault(ct_path, True)
        _targets[ct_path] = False
        _targets_failed[ct_path] = clock()


def settle_flag_exit(ct_path, answer, clock=time.monotonic):
    """Store what the check probe said after a failed flag-form call
    (`answer` from probe_match_help; spec 2026-12-01 D1, "The check
    probe"): not capable -> _capability False, no mark; capable without
    the flags -> _targets False, no mark; capable with the flags -> a
    failed mark for TARGETS_FAIL_TTL; None -> forget the whole probe
    answer, so the next call re-probes (today's rule). Never spawns."""
    with _capability_lock:
        _forget_probe_locked(ct_path)
        if answer is None:
            return
        capable, flags = answer
        _capability[ct_path] = capable
        _targets[ct_path] = False
        if flags:  # probe_match_help reports flags only beside capable
            _targets_failed[ct_path] = clock()


def has_target_flags(ct_path, clock=time.monotonic):
    """The target-flag answer for `ct_path`: True/False, or None when it has
    not been probed or its failed mark is older than TARGETS_FAIL_TTL.
    Memo read only: never spawns and never writes; the next
    has_match_capability() call drops the expired answer and re-probes."""
    with _capability_lock:
        if _mark_expired_locked(ct_path, clock):
            return None
        return _targets.get(ct_path)


def targets_failed(ct_path, clock=time.monotonic):
    """True while a failed mark for `ct_path` is younger than
    TARGETS_FAIL_TTL. Memo read only, never spawns, never forgets."""
    with _capability_lock:
        failed = _targets_failed.get(ct_path)
        return failed is not None and clock() - failed < TARGETS_FAIL_TTL


def forget_targets(ct_path):
    """Drop `ct_path` from the capability and target-flag memos (a flag call
    that exited non-zero: re-probe before the next flag form)."""
    with _capability_lock:
        _forget_probe_locked(ct_path)


def has_match_capability(ct_path, clock=time.monotonic):
    """True/False (memoized per path) whether `ct wisdom match` exists;
    None on probe timeout or spawn failure (NOT memoized — retry next turn).
    The same probe fills the parallel `_targets` memo: whether the help text
    advertises the three target flags (`_help_has_target_flags`). A failed
    mark older than TARGETS_FAIL_TTL is dropped first, with the whole probe
    answer, so this same call re-probes (spec 2026-12-01 D1)."""
    with _capability_lock:
        if _mark_expired_locked(ct_path, clock):
            _forget_probe_locked(ct_path)
        if ct_path in _capability:
            return _capability[ct_path]
    answer = probe_match_help(ct_path)
    if answer is None:
        return None
    with _capability_lock:
        if ct_path not in _capability:
            _capability[ct_path], _targets[ct_path] = answer
        return _capability[ct_path]


# ---------------------------------------------------------------------------
# ct wisdom match
# ---------------------------------------------------------------------------


def _normalize_item(item):
    if not isinstance(item, dict):
        return None
    fact_id = item.get("id")
    if not ct_ledger.valid_id(fact_id):
        return None
    title = item.get("title")
    text = item.get("text")
    supersedes = item.get("supersedes")
    provenance = item.get("provenance")
    out = {
        "id": fact_id,
        "title": title if isinstance(title, str) else "",
        "text": text if isinstance(text, str) else "",
        "supersedes": [s for s in supersedes if ct_ledger.valid_id(s)]
        if isinstance(supersedes, list) else [],
        "provenance": provenance
        if isinstance(provenance, str) and provenance.strip() else None,
        "kind": item.get("kind") if item.get("kind") in ct_wisdom.FACT_KINDS else None,
    }
    if isinstance(item.get("score"), (int, float)):  # kept for verbose mode only;
        out["score"] = item["score"]  # render never reads it (INTENT rule 8)
    return out


def match_wisdom(ct_path, text, max_n, exclude, kind=None, cwd=None):
    """Run `ct wisdom match` per the spec contract.

    Returns (result | None, failure_class | None, sent_flag_form); result is
    {"entries": [item], "corrections": [item]} with invalid items dropped.
    sent_flag_form is True when the child was sent a `--<kind>=` flag: for
    `command`/`pattern` always (once kind is set); for `path` only when
    `ct_wisdom.root_cwd_ok` allowed the flag form (it is computed at argv
    construction, before any failure, so exit/cwd_gone reports still carry
    it).
    Without a target `kind`, `text` goes after `--` and ids use `--exclude=`
    so neither can be read as a flag, and the child runs at home. With a
    kind, the query rides `--<kind>=<text>`: `--path=` runs in `cwd` only
    when `ct_wisdom.root_cwd_ok` allows it (the root is then the child's
    process cwd and never appears in the argv); `--command=` and
    `--pattern=` always run at home. An unsafe or missing root downgrades
    to the positional form at home. On an OSError while the root is the
    child's cwd, ct still a file → class `cwd_gone`: the root cwd
    vanished mid-call (no breaker charge, no cache reset); anything else is
    `spawn`. Note this Python classification is looser than the TS
    `launchError` check — any OSError under those conditions is classed
    `cwd_gone`, not just a launch failure.
    """
    home = os.path.expanduser("~")
    tail = ["--", text]
    spawn_cwd = home
    sent_flag_form = False
    if kind == "path":
        if ct_wisdom.root_cwd_ok(cwd, ct_path, os.environ):
            tail = ["--path=%s" % text]
            spawn_cwd = cwd
            sent_flag_form = True
    elif kind in ("command", "pattern"):
        tail = ["--%s=%s" % (kind, text)]
        sent_flag_form = True
    argv = [ct_path, "wisdom", "match", "--json", "--max", str(max_n)]
    argv += ["--exclude=%s" % fact_id for fact_id in exclude]
    argv += tail
    try:
        proc = subprocess.run(
            argv,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=LIVE_TIMEOUT,
            cwd=spawn_cwd,
        )
    except subprocess.TimeoutExpired:
        return None, "timeout", sent_flag_form
    except OSError:
        # Any OSError here classes as cwd_gone when the root cwd vanished
        # (ct still a file) — see match_wisdom docstring.
        if (cwd is not None and spawn_cwd == cwd
                and not os.path.isdir(cwd) and os.path.isfile(ct_path)):
            return None, "cwd_gone", sent_flag_form
        return None, "spawn", sent_flag_form
    if proc.returncode != 0:
        return None, "exit", sent_flag_form
    try:
        data = json.loads(proc.stdout.decode("utf-8", errors="replace"))
    except (ValueError, UnicodeDecodeError):
        return None, "parse_error", sent_flag_form
    if not isinstance(data, dict):
        return None, "parse_error", sent_flag_form
    result = {}
    for key in ("entries", "corrections"):
        raw = data.get(key, [])
        if not isinstance(raw, list):
            return None, "parse_error", sent_flag_form
        result[key] = [n for n in (_normalize_item(i) for i in raw) if n is not None]
    if isinstance(data.get("gate"), str):  # verbose mode only; never rendered
        result["gate"] = data["gate"]
    return result, None, sent_flag_form


# ---------------------------------------------------------------------------
# circuit breaker (per process)
# ---------------------------------------------------------------------------


class Breaker:
    """After `fails` consecutive timeout/exit failures, skip live matching
    for `pause` seconds so a sick backend cannot add LIVE_TIMEOUT to every
    turn."""

    def __init__(self, fails=BREAKER_FAILS, pause=BREAKER_PAUSE, clock=time.monotonic):
        self._fails = fails
        self._pause = pause
        self._clock = clock
        self._count = 0
        self._open_until = None
        self._lock = threading.Lock()

    def is_open(self):
        with self._lock:
            if self._open_until is None:
                return False
            if self._clock() >= self._open_until:
                self._open_until = None
                self._count = 0
                return False
            return True

    def record_failure(self):
        with self._lock:
            self._count += 1
            if self._count >= self._fails:
                self._open_until = self._clock() + self._pause

    def record_success(self):
        with self._lock:
            self._count = 0


_BREAKER = Breaker()


# ---------------------------------------------------------------------------
# ledger inputs
# ---------------------------------------------------------------------------

_first_turn_sessions = OrderedDict()
_first_turn_lock = threading.Lock()


def reset_session_state():
    """TEST-ONLY: forget which sessions were seen on their first turn."""
    with _first_turn_lock:
        _first_turn_sessions.clear()


def bootstrap_ids(session_id, is_first_turn):
    """Fact ids in this session's frozen bootstrap block.

    The hook cannot see the system prompt (investigation Target 2), so the ids
    come from the bootstrap block this process rendered. A first turn with no
    rendered block means there is no block -> []. Any other session with no
    rendered block was restored (/resume, /branch, restart): its ids are
    unknowable -> None, and the caller fails closed (spec "Ledger").
    """
    block = ct_wisdom.bootstrap_block(session_id)
    if block is not None:
        return ct_ledger.scan_ids(block)
    with _first_turn_lock:
        if is_first_turn:
            _first_turn_sessions[session_id] = True
            _first_turn_sessions.move_to_end(session_id)
            while len(_first_turn_sessions) > FIRST_TURN_MAX_SESSIONS:
                _first_turn_sessions.popitem(last=False)
            return []
        if session_id in _first_turn_sessions:
            return []
    return None


def user_text(user_message):
    """The user's message as one stripped string, truncated to LIVE_QUERY_CHARS."""
    if isinstance(user_message, str):
        text = user_message
    elif isinstance(user_message, list):
        parts = []
        for part in user_message:
            if isinstance(part, str):
                parts.append(part)
            elif isinstance(part, dict) and isinstance(part.get("text"), str):
                parts.append(part["text"])
        text = "\n".join(parts)
    else:
        return ""
    return text.strip()[:LIVE_QUERY_CHARS]


# ---------------------------------------------------------------------------
# render
# ---------------------------------------------------------------------------


def _one_line(value):
    return ct_wisdom._sanitize(value).strip().replace("\n", " ")


def _title_line(item, superseded, marker_first=False):
    title = _one_line(item["title"])
    marker = ct_ledger.marker(item["id"])
    suffix = ct_wisdom.label_suffix(item["provenance"], item.get("kind"))
    if marker_first:
        line = "%s **%s**%s" % (marker, title, suffix)
    else:
        line = "**%s** %s%s" % (title, marker, suffix)
    if superseded:
        line += " — supersedes " + ", ".join("ct-fact:%s" % s for s in superseded)
    return line


def render_live_block(entries, corrections, ledger, marker_first=False):
    """Render corrections (first) then entries not already in `ledger`.

    Returns (block, delivered_ids); ("", []) when nothing survives. Same
    fit / truncate-one / stop rule as v1 render_block, budget
    LIVE_MAX_BLOCK_CHARS; corrections come first so an entry can never take
    a correction's budget. A correction survives only if it supersedes
    something actually in context.

    `marker_first` puts each fact's `ct-fact` marker before its title, for
    hosts that deliver the block inside a tool result a size limiter may
    cut (Docker Agent): a cut then shows a marker or nothing of the fact.
    The Hermes user-turn layout (marker after the title) is the default.
    """
    chosen = []
    seen = set(ledger)
    for item in corrections:
        superseded = [s for s in item["supersedes"] if s in ledger]
        if item["id"] in seen or not superseded:
            continue
        seen.add(item["id"])
        chosen.append((item, superseded))
    for item in entries:
        if item["id"] in seen:
            continue
        seen.add(item["id"])
        chosen.append((item, []))

    parts = []
    delivered = []
    used = len(LIVE_HEADING) + 2
    for item, superseded in chosen:
        text = ct_wisdom._sanitize(item["text"])
        if not item["title"].strip() and not text.strip():
            continue
        title_line = _title_line(item, superseded, marker_first)
        body = title_line + "\n" + text
        sep = 2 if parts else 0
        remaining = LIVE_MAX_BLOCK_CHARS - used - sep
        if remaining <= len(title_line) + 1:
            continue
        if len(body) <= remaining:
            parts.append(body)
            used += sep + len(body)
            delivered.append(item["id"])
            continue
        text_budget = remaining - len(title_line) - 1 - len(_ELLIPSIS)
        if text_budget > 0:
            parts.append(title_line + "\n" + text[:text_budget] + _ELLIPSIS)
            delivered.append(item["id"])
        break
    if not parts:
        return "", []
    return LIVE_HEADING + "\n\n" + "\n\n".join(parts), delivered


# ---------------------------------------------------------------------------
# pre_llm_call hook
# ---------------------------------------------------------------------------


def _skip(session_id, failure_class, **detail):
    logger.debug("wisdom-live: skip session=%s class=%s",
                 session_id or "<empty>", failure_class)
    ct_wisdom_verbose.record_non_delivery(dict(detail, host="hermes", channel="pre_llm_call", session_id=session_id, reason=failure_class))
    return None


def on_pre_llm_call(**kwargs):
    """Hermes `pre_llm_call` callback. Never raises; None = inject nothing."""
    try:
        return _pre_llm_call(
            kwargs.get("session_id"),
            kwargs.get("user_message"),
            kwargs.get("conversation_history"),
            bool(kwargs.get("is_first_turn")),
        )
    except Exception:
        logger.debug("wisdom-live: hook failed", exc_info=True)
        return None


def _pre_llm_call(session_id, user_message, history, is_first_turn):
    if not isinstance(session_id, str) or not session_id:
        return _skip(session_id, "empty_id")
    boot = bootstrap_ids(session_id, is_first_turn)
    if boot is None:
        return _skip(session_id, "restored_unknown_bootstrap")
    history = history if isinstance(history, list) else []
    recent = ct_ledger.history_ids(history)
    recent_set = set(recent)
    ledger_list = recent + [i for i in boot if i not in recent_set]
    ledger = set(ledger_list)
    # Cached BEFORE any early return so the transform_tool_result hook can
    # dedup agent-initiated CT calls even on turns with nothing to deliver.
    ct_ledger.LEDGER_CACHE.put(session_id, ledger)

    if _BREAKER.is_open():
        return _skip(session_id, "breaker_open")
    query = user_text(user_message)
    if not query:
        return _skip(session_id, "empty_query")
    path, dclass = ct_wisdom.discover_ct()
    if path is None:
        return _skip(session_id, dclass or "discovery_miss")
    capable = has_match_capability(path)
    if not capable:
        return _skip(session_id, "probe_timeout" if capable is None else "capability_missing")

    result, rclass, _sent = match_wisdom(path, query, LIVE_MAX_PER_TURN, ledger_list[:EXCLUDE_MAX])
    if rclass is not None:
        if rclass in ("timeout", "exit"):
            _BREAKER.record_failure()
        elif rclass == "spawn":
            ct_wisdom.reset_discovery_cache()
            reset_capability_cache()
        return _skip(session_id, rclass)
    _BREAKER.record_success()

    block, delivered = render_live_block(result["entries"], result["corrections"], ledger)
    if not block:
        return _skip(session_id, "zero_hits", query=query, result=result, ledger=ledger)
    ct_ledger.LEDGER_CACHE.add(session_id, delivered)
    logger.debug("wisdom-live: deliver session=%s ids=%s", session_id, ",".join(delivered))
    ct_wisdom_verbose.record_delivery({"host": "hermes", "channel": "pre_llm_call", "session_id": session_id, "query": query, "result": result, "ledger": ledger, "delivered": list(delivered), "block": block})
    return {"context": block}
