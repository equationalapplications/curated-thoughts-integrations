#!/usr/bin/env python3
"""ct_wisdom_da.py — Intuitive Wisdom for Docker Agent (`docker agent run`).

Spec: docs/superpowers/specs/2026-10-16-docker-agent-integration-design.md.

One command hook, registered by the hooks.d drop-in scripts/install.sh
writes, dispatching on `hook_event_name`:

  * before_llm_call     -> first-call scan of an unseen session (D5), the
                           bootstrap block inserted on every model call at a
                           fixed position (D4), the per-session step counter
                           (D7)
  * user_prompt_submit /
    user_followup_submit -> `ct wisdom match` on the user's message, stored
                           as pending for the turn's first eligible tool
                           result (D6); opt-in transient mode
                           (CT_WISDOM_DA_LIVE=prompt)
  * tool_response_transform -> deferred per-message delivery (D6),
                           autonomous-work delivery (D7) and recall dedup (D8)

The algorithm comes from the byte-identical Hermes core in ../scripts/
(ct_ledger, ct_wisdom, ct_wisdom_live, ct_wisdom_activity, ct_wisdom_verbose;
tests/tools/test_shared_script_parity.py). This module is only the Docker
Agent adapter: the store, the lock, the persisted breaker and ct cache, and
the I/O envelopes.

Every unclear state fails closed (no delivery, never a repeat). Inside a
sandbox VM (SANDBOX_VM_ID) every event is a silent no-op (D2). Read-only
toward the brain: `ct recall` and `ct wisdom match` only; Docker Agent's own
session.db is never opened. Stdlib only; every entry point is non-raising;
the process always exits 0 (exit 2 on user_prompt_submit would refuse the
user's message).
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

_HERE = Path(__file__).resolve().parent
_SCRIPTS = _HERE.parent / "scripts"
for _p in (str(_SCRIPTS), str(_HERE)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import ct_hook_store  # noqa: E402
import ct_ledger  # noqa: E402
import ct_wisdom  # noqa: E402
import ct_wisdom_activity  # noqa: E402
import ct_wisdom_da_activity as da_activity  # noqa: E402
import ct_wisdom_live  # noqa: E402
import ct_wisdom_verbose  # noqa: E402


logger = logging.getLogger(__name__)

HOST = "docker-agent"
STORE_VERSION = 1
DATA_ENV = "DOCKER_AGENT_DATA_DIR"
SANDBOX_ENV = "SANDBOX_VM_ID"
LIVE_MODE_ENV = "CT_WISDOM_DA_LIVE"
LOCK_WAIT = ct_hook_store.LOCK_WAIT
STORE_MAX_AGE = ct_hook_store.STORE_MAX_AGE
CT_CACHE_MAX_AGE = 86400
RECENT_KEYS_MAX = ct_wisdom_activity.RECENT_KEYS_MAX
CLAIMS_MAX = 64
BOOTSTRAP_BUDGET = 18.0  # seconds of ct time for one session-start fetch (brief + recall)
PROMPT_BUDGET = 8.0  # seconds of ct time per user_prompt_submit (hook timeout 10 s)
TRANSFORM_CT_BUDGET = 12.0  # seconds of ct time per tool_response_transform (hook timeout 15 s)
# The budget bounds ONLY the check probe spawned in this transform (PR #118
# rung-2 note); find_ct and the target probe keep their signatures — no
# deadline today — and the worst case ends inside the 15 s hook timeout.
_clock = time.monotonic
# The size limiter (limit_large_tool_results) cuts results over 51 200 bytes
# or 2 000 lines AFTER our transform. Stay well under it so it can never cut
# a block (spec D6, P11).
RESULT_MAX_BYTES = 49152
RESULT_MAX_LINES = 1990
PRECHECK_MARGIN_BYTES = 8192
PRECHECK_MARGIN_LINES = 64

LIVE_HEADING = ct_wisdom_live.LIVE_HEADING
_ELLIPSIS = "…"
# The one host envelope Docker Agent v1.150.0 puts at the start of a user
# message (instruction updates, pkg/session/session.go:1113). A prompt that
# merely starts with a tag (`<div> is not centered`) is still the user's.
_ENVELOPE_RE = re.compile(r"^<system-update>")
_ATTACHED_TAG = "<attached_file"
_LIST_FIELDS = ("bootstrap_ids", "seen_ids", "delivered_ids", "tool_ids", "order", "recent_keys")
_STATES = ("pending", "on", "off")


LockTimeout = ct_hook_store.LockTimeout


# ---------------------------------------------------------------------------
# environment, paths
# ---------------------------------------------------------------------------


def env_view(env=None):
    """A copy of the environment the hook sees (os.environ by default)."""
    return dict(os.environ if env is None else env)


def wisdom_dir(view):
    """<data>/curated-thoughts/wisdom, <data> = $DOCKER_AGENT_DATA_DIR or
    ~/.cagent (Docker Agent's own rule, pkg/paths)."""
    data = view.get(DATA_ENV)
    if isinstance(data, str) and data.strip():
        root = os.path.expanduser(data.strip())
    else:
        root = os.path.join(os.path.expanduser("~"), ".cagent")
    return os.path.join(root, "curated-thoughts", "wisdom")


def verbose_env(view):
    """The env view the verbose recorder gets: CT_WISDOM_VERBOSE_LOG defaults
    to the log next to our store (ct_wisdom_verbose knows no docker-agent
    default, and the shared file is not edited)."""
    out = dict(view)
    if not (out.get(ct_wisdom_verbose.LOG_ENV) or "").strip():
        out[ct_wisdom_verbose.LOG_ENV] = os.path.join(
            wisdom_dir(view), ct_wisdom_verbose.LOG_NAME)
    return out


def in_sandbox(view):
    value = view.get(SANDBOX_ENV)
    return isinstance(value, str) and bool(value.strip())


def transient_mode(view):
    value = view.get(LIVE_MODE_ENV)
    return isinstance(value, str) and value.strip().lower() == "prompt"


# ---------------------------------------------------------------------------
# store (spec D9)
# ---------------------------------------------------------------------------


session_key = ct_hook_store.session_key


def _sessions_dir(wdir):
    return os.path.join(wdir, "sessions")


def session_path(wdir, session_id):
    return os.path.join(_sessions_dir(wdir), session_key(session_id) + ".json")


def new_store(session_id, state="pending"):
    return {
        "v": STORE_VERSION,
        "session_id": session_id,
        "state": state,
        "off_reason": None,
        "bootstrap_block": "",
        "bootstrap_ids": [],
        "seen_ids": [],
        "delivered_ids": [],
        "tool_ids": [],
        "order": [],
        "step": 0,
        "activity_step": -1,
        "recent_keys": [],
        "pending_live": None,
        # The bootstrap recall, cached while the session is pending: None
        # until a recall answered (a transient failure is retried, spec D5),
        # then the entries [[title, text, id], ...] the first model call
        # renders and the first message's match excludes. Items are
        # [title, text, id, provenance, kind] ("" when absent); 3-item lists
        # from an older version stay valid.
        "boot_entries": None,
        "boot_attempts": 0,
        # Where boot_entries came from ("brief" | "recall"), the brief's
        # coverage index line, and whether the brief answered scope "none"
        # (later calls then go straight to the recall).
        "boot_source": "recall",
        "boot_index": "",
        "brief_scope_none": False,
        # {tool_use_id: block} for the last CLAIMS_MAX deliveries. The shell
        # tool streams each output chunk through tool_response_transform
        # (pkg/tools/builtin/shell/shell.go:68-72 -> callRuntime.EmitOutput)
        # before the final result; every call for one tool_use_id gets the
        # same block, claimed once, so the model-facing final result carries
        # it (spec P16).
        "claims": {},
        "updated": time.time(),
    }


def note_ids(store, field, ids):
    """Append valid, not-yet-listed ids to store[field] and store['order']."""
    for fid in ids:
        if ct_ledger.valid_id(fid) and fid not in store[field]:
            store[field].append(fid)
            store["order"].append(fid)
    return store


def ledger_of(store):
    return (set(store["bootstrap_ids"]) | set(store["seen_ids"])
            | set(store["delivered_ids"]) | set(store["tool_ids"]))


def exclude_of(store):
    """Ledger ids, most recently noted first, capped at EXCLUDE_MAX."""
    out, seen = [], set()
    for fid in reversed(store["order"]):
        if fid not in seen:
            seen.add(fid)
            out.append(fid)
    return out[: ct_wisdom_live.EXCLUDE_MAX]


def _valid_store(data, session_id):
    if not isinstance(data, dict) or data.get("v") != STORE_VERSION:
        return False
    if data.get("session_id") != session_id or data.get("state") not in _STATES:
        return False
    if not isinstance(data.get("bootstrap_block"), str):
        return False
    for field in ("step", "activity_step", "boot_attempts"):
        if not isinstance(data.get(field), int) or isinstance(data.get(field), bool):
            return False
    pending = data.get("pending_live")
    if pending is not None and not isinstance(pending, dict):
        return False
    claims = data.get("claims")
    if not isinstance(claims, dict) or not all(
            isinstance(k, str) and isinstance(v, dict) and isinstance(v.get("block"), str)
            and isinstance(v.get("ids"), list) and all(isinstance(i, str) for i in v["ids"])
            for k, v in claims.items()):
        return False
    entries = data.get("boot_entries")
    if entries is not None and not (isinstance(entries, list) and all(
            isinstance(e, list) and len(e) in (3, 5) and all(isinstance(x, str) for x in e)
            for e in entries)):
        return False
    if data.get("boot_source", "recall") not in ("brief", "recall"):
        return False
    if not isinstance(data.get("boot_index", ""), str):
        return False
    if not isinstance(data.get("brief_scope_none", False), bool):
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


def load_store(wdir, session_id):
    """The session's store; None when there is no file; INVALID when the file
    is bad JSON or fails _valid_store. Raises StoreUnreadable when the file is
    there but cannot be read.

    A read that fails while the file exists is retried briefly: on Windows
    a concurrent os.replace or a file scanner makes open() fail for a moment,
    and reading that as "no store" fails open (a recall result would reach
    the model un-deduped). A missing file or bad JSON is final at once."""
    path = session_path(wdir, session_id)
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
    if not _valid_store(data, session_id):
        return INVALID
    data.setdefault("boot_source", "recall")
    data.setdefault("boot_index", "")
    data.setdefault("brief_scope_none", False)
    return data


_atomic_write = ct_hook_store.atomic_write


def save_store(wdir, session_id, store):
    store["updated"] = time.time()
    _atomic_write(session_path(wdir, session_id), store)


locked = ct_hook_store.locked


def _read_store(wdir, sid):
    """A short locked read, for callers that treat INVALID like no store."""
    with locked(session_path(wdir, sid)):
        store = load_store(wdir, sid)
    return None if store is INVALID else store


def _latch_invalid(wdir, sid):
    """Mid-session INVALID store: its delivered ids are unknowable, so latch
    the session OFF. The caller holds the session lock."""
    store = new_store(sid, state="off")
    store["off_reason"] = "invalid_store"
    save_store(wdir, sid, store)
    return store


def _io_failed(view, sid, failure_class, **kw):
    """An expected store I/O failure, called from its except block: one log
    line with the traceback, then the classified skip (spec D4)."""
    logger.debug("wisdom-da: store io failed (%s)", failure_class, exc_info=True)
    return _skip(view, sid, failure_class, **kw)


def _release_recent_key(wdir, sid, key):
    """A started activity got no genuine answer: forget its key so a later
    step can try again after an install/upgrade (owner ruling 2026-11-30;
    CC `_release_key` parity for the find_ct failure path — the
    implemented scope, owner-confirmed 2026-12-01 (#111); budget,
    activity_targets, and match failures keep the key spent). Re-reads the
    store under the lock and removes only `key` if still present, so keys
    appended by concurrent steps between Phase A and Phase B stay intact.
    Never raises."""
    try:
        with locked(session_path(wdir, sid)):
            cur = load_store(wdir, sid)
            if cur is not None and cur is not INVALID and key in cur["recent_keys"]:
                cur["recent_keys"].remove(key)
                save_store(wdir, sid, cur)
    except StoreUnreadable:
        _io_failed({}, sid, "store_busy")
    except OSError:
        _io_failed({}, sid, "store_failed")
    except Exception:
        logger.debug("wisdom-da: activity key release failed", exc_info=True)


def prune(wdir, now=None, max_age=STORE_MAX_AGE):
    """Remove session stores not touched in max_age (lock files are kept:
    see ct_hook_store)."""
    ct_hook_store.prune(_sessions_dir(wdir), now=now, max_age=max_age)


# ---------------------------------------------------------------------------
# persisted breaker and ct cache (spec D9) — each hook is its own process
# ---------------------------------------------------------------------------


PersistedBreaker = ct_hook_store.PersistedBreaker


def breaker_for(wdir):
    return PersistedBreaker(os.path.join(wdir, "breaker.json"))


def _ct_cache_path(wdir):
    return os.path.join(wdir, "ct.json")


def _file_sig(path):
    try:
        st = os.stat(path)
    except OSError:
        return None
    return [st.st_size, int(st.st_mtime)]


def discovery_key(view):
    """A digest of what `ct` discovery depends on (PATH, and HOME /
    USERPROFILE / LOCALAPPDATA for the fallback candidates), so a cache
    written under one view is never trusted under another."""
    parts = [view.get(k) or "" for k in ("PATH", "HOME", "USERPROFILE", "LOCALAPPDATA")]
    return hashlib.sha256("\0".join(parts).encode("utf-8", "replace")).hexdigest()


def _read_ct_record(wdir, view, now):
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
    under this discovery view whose binary is unchanged, else None. `capable`
    (`wisdom match`), `brief` and `targets` (the three target flags) are each
    True/False, or None when not yet learned."""
    now = time.time() if now is None else now
    data = _read_ct_record(wdir, view, now)
    if data is None or data["sig"] != _file_sig(data["path"]):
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
    with the same path, sig and view (the old `at` is kept); anything else
    replaces the record.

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
    concurrent hook's update between the read and the write is lost (bounded:
    the next PROBE write in `activity_targets` heals the lost `targets`
    answer — `find_ct` only rewrites when it actually probes, so a cache hit
    never writes). The drop also does not re-check expiry or signature; that
    is harmless, since `read_ct_cache` still treats an expired record as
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
        logger.debug("wisdom-da: mark_ct_targets_failed failed", exc_info=True)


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
        logger.debug("wisdom-da: settle_ct_flag_exit failed", exc_info=True)


def drop_ct_cache(wdir):
    try:
        os.remove(_ct_cache_path(wdir))
    except OSError:
        pass


def find_ct(wdir, view, need_match):
    """(path, failure_class). With need_match, `ct wisdom match` must exist."""
    cached = read_ct_cache(wdir, view)
    if cached is not None and cached["capable"] is not None:
        if not need_match or cached["capable"]:
            return cached["path"], None
        return None, "capability_missing"
    if cached is not None:
        path = cached["path"]  # capability unknown (only the brief was recorded)
    else:
        path, dclass = ct_wisdom.discover_ct(env=view)
        if path is None:
            return None, dclass or "discovery_miss"
    sig = _file_sig(path)
    capable = ct_wisdom_live.has_match_capability(path)
    if capable is not None:
        write_ct_cache(wdir, view, path, capable,
                       # Defensive only: a one-shot hook process never has the
                       # in-process mark set before find_ct runs.
                       targets=(None if ct_wisdom_live.targets_failed(path)
                                else ct_wisdom_live.has_target_flags(path)),
                       sig=sig)
    if not need_match:
        return path, None
    if not capable:
        return None, "probe_timeout" if capable is None else "capability_missing"
    return path, None


def activity_targets(wdir, view, path):
    """(flags, skip_class): whether this `ct` advertises the three target
    flags, learned in order — the in-process memo, the ct.json `targets`
    field, else a probe (there is no deadline parameter: the probe's own
    PROBE_TIMEOUT is the bound). A non-None class is a skip. A capable probe
    writes `capable` and `targets` under the pre-probe signature and returns
    (flags, None); a not-capable probe writes `capable: False` and returns
    (False, "capability_missing"); a probe that times out or fails to spawn
    says nothing — (False, None), no write, no breaker charge."""
    flags = ct_wisdom_live.has_target_flags(path)
    if flags is not None:
        return flags, None
    cached = read_ct_cache(wdir, view)
    if cached is not None and cached["path"] == path and cached["targets"] is not None:
        return cached["targets"], None
    # The pre-probe signature: an answer is only stored under the binary
    # that reported it (a binary replaced mid-probe stores nothing).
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


def _after_ct_failure(wdir, rclass, breaker):
    if rclass in ("timeout", "exit"):
        breaker.record_failure()
    elif rclass == "spawn":
        drop_ct_cache(wdir)
        ct_wisdom.reset_discovery_cache()
        ct_wisdom_live.reset_capability_cache()


# ---------------------------------------------------------------------------
# verbose seams
# ---------------------------------------------------------------------------


def _record(kind, view, event):
    try:
        event = dict(event, host=HOST)
        if kind == "delivery":
            ct_wisdom_verbose.record_delivery(event, env=verbose_env(view))
        else:
            ct_wisdom_verbose.record_non_delivery(event, env=verbose_env(view))
    except Exception:  # pragma: no cover - the recorder never raises
        pass


def _skip(view, session_id, failure_class, channel=None, record=False, **detail):
    logger.debug("wisdom-da: skip session=%s class=%s", session_id or "<empty>", failure_class)
    if record:
        _record("skip", view, dict(detail, channel=channel, session_id=session_id,
                                   reason=failure_class))
    return None


def _nonempty(value):
    return isinstance(value, str) and bool(value.strip())


# ---------------------------------------------------------------------------
# rendering
# ---------------------------------------------------------------------------


def _one_line(value):
    return ct_wisdom._sanitize(value).strip().replace("\n", " ").replace("\r", " ")


def render_deferred_block(entries, corrections, ledger):
    """The per-message block for a tool result: the shared live renderer
    (ct_wisdom_live.render_live_block, one budget rule for every host) with
    the marker FIRST on each fact line, so a cut can never show a fact
    without its marker. Returns (block, delivered_ids)."""
    return ct_wisdom_live.render_live_block(entries, corrections, ledger, marker_first=True)


BOOTSTRAP_TRIES = 3  # model calls a pending session retries a transient recall failure


_NOT_STARTED = ct_wisdom.BootResult(None, "", None, "not_started", None, False)


def recall_bootstrap(view, wdir, cwd, *, deadline=None, may_probe=True,
                     recall_on_none=True, scope_none=False):
    """The session-start fetch (ct_wisdom.fetch_bootstrap: the brief, else the
    seed recall) behind the breaker and the ct cache. Returns a BootResult.
    Timeouts and exits feed the shared breaker; a spawn failure resets
    discovery; "not_started" touches neither. A discovery miss or an open
    breaker is a transient failure of its own ("discovery_miss",
    "breaker_open"); a learned brief capability is persisted."""
    try:
        breaker = breaker_for(wdir)
        if breaker.is_open():
            return _NOT_STARTED._replace(failure="breaker_open", scope_none=scope_none)
        path, _dclass = find_ct(wdir, view, need_match=False)
        if path is None:
            return _NOT_STARTED._replace(failure="discovery_miss", scope_none=scope_none)
        cached = read_ct_cache(wdir, view)
        brief_capable = cached["brief"] if cached is not None and cached["path"] == path else None
        sig = _file_sig(path)  # before the probe: the flag belongs to this binary
        # The child inherits os.environ, so that is what the cwd-safety
        # check must see.
        result = ct_wisdom.fetch_bootstrap(
            path, cwd if isinstance(cwd, str) else "", env=os.environ, deadline=deadline,
            brief_capable=brief_capable, may_probe=may_probe, scope_none=scope_none,
            recall_on_none=recall_on_none)
        if result.failure in ("timeout", "exit", "spawn"):
            _after_ct_failure(wdir, result.failure, breaker)
        elif result.failure in (None, "parse_error"):
            breaker.record_success()
        # Learned in this call. Not after a spawn failure: its handler just
        # dropped ct.json, and rewriting it would point the next find_ct at
        # the binary that failed to start instead of rediscovering.
        if brief_capable is None and result.brief is not None and result.failure != "spawn":
            write_ct_cache(wdir, view, path, brief=result.brief, sig=sig)
        return result
    except Exception:
        logger.debug("wisdom-da: bootstrap fetch failed", exc_info=True)
        return _NOT_STARTED._replace(failure="exit", scope_none=scope_none)


def render_bootstrap(entries, exclude, index="", source="recall"):
    """The bootstrap block from stored entries, dropping the ones already in
    context; "" when nothing is left (the index goes with them)."""
    kept = [tuple(e) for e in entries if e[2] not in exclude]
    if not kept:
        return ""
    brief = source == "brief"
    return ct_wisdom.render_block(kept, index if brief else "", whole_only=brief)


def boot_carried_ids(store):
    """Ids the pending session's bootstrap block will actually carry. The
    brief renders whole statements only and stops at the first that misses,
    so a stored entry past that point never reaches the model and must stay
    eligible for live delivery."""
    return ct_ledger.scan_ids(render_bootstrap(
        store["boot_entries"] or [], set(exclude_of(store)), store["boot_index"],
        store["boot_source"]))


def ensure_boot_entries(view, wdir, sid, cwd, *, deadline=None, may_probe=True,
                        recall_on_none=True):
    """For a pending session: the cached bootstrap, fetching (and caching) it
    when none is stored yet. Returns (entries | None, store)."""
    store = _read_store(wdir, sid)
    if store is not None and store["boot_entries"] is not None:
        return store["boot_entries"], store
    result = recall_bootstrap(
        view, wdir, cwd, deadline=deadline, may_probe=may_probe, recall_on_none=recall_on_none,
        scope_none=bool(store and store["brief_scope_none"]))
    with locked(session_path(wdir, sid)):
        cur = load_store(wdir, sid)
        if cur is INVALID:
            return None, _latch_invalid(wdir, sid)
        if cur is None:
            cur = new_store(sid)
        if cur["state"] == "pending" and cur["boot_entries"] is None:
            dirty = False
            if result.scope_none and not cur["brief_scope_none"]:
                cur["brief_scope_none"], dirty = True, True
            if result.failure == "not_started":
                pass  # nothing ran: no attempt counted, nothing stored
            elif result.failure not in (None, "parse_error"):
                cur["boot_attempts"] += 1  # transient: retried next call (spec D5)
                if cur["boot_attempts"] >= BOOTSTRAP_TRIES:
                    cur["boot_entries"] = []  # give up: no block for this session
                dirty = True
            elif result.failure == "parse_error":
                cur["boot_entries"], dirty = [], True  # final
            else:
                cur["boot_entries"] = [
                    [x if isinstance(x, str) else "" for x in (list(e) + [None, None])[:5]]
                    for e in result.entries or []]
                cur["boot_source"] = result.source or "recall"
                cur["boot_index"] = result.index or ""
                dirty = True
            if dirty:
                save_store(wdir, sid, cur)
    return cur["boot_entries"], cur


def _line_count(text):
    if not text:
        return 0
    return text.count("\n") + (0 if text.endswith("\n") else 1)


def _fits(text):
    return (len(text.encode("utf-8")) <= RESULT_MAX_BYTES
            and _line_count(text) <= RESULT_MAX_LINES)


def _precheck(text):
    return (len(text.encode("utf-8")) <= RESULT_MAX_BYTES - PRECHECK_MARGIN_BYTES
            and _line_count(text) <= RESULT_MAX_LINES - PRECHECK_MARGIN_LINES)


# ---------------------------------------------------------------------------
# before_llm_call (spec D4, D5, D7)
# ---------------------------------------------------------------------------


def _messages_ok(messages):
    return isinstance(messages, list) and all(isinstance(m, dict) for m in messages)


def scan_messages(messages):
    """Every ct-fact id visible in the request the model is about to get."""
    out = []
    for msg in messages:
        texts = []
        if isinstance(msg.get("content"), str):
            texts.append(msg["content"])
        parts = msg.get("multi_content")
        if isinstance(parts, list):
            texts += [p["text"] for p in parts if isinstance(p, dict) and isinstance(p.get("text"), str)]
        for text in texts:
            for fid in ct_ledger.scan_ids(text) + recall_ids(text):
                if fid not in out:
                    out.append(fid)
    return out


def recall_ids(text):
    """Ids of a CT recall result the agent can see (a `curated_recall_context`
    result carries entries, not markers). Stubs are already counted by their
    note's marker."""
    if "wiki_entries" not in text or not text.lstrip().startswith("{"):
        return []
    try:
        data = json.loads(text)
    except ValueError:
        return []
    entries = data.get("wiki_entries") if isinstance(data, dict) else None
    if not isinstance(entries, list):
        return []
    return [e["id"] for e in entries
            if isinstance(e, dict) and ct_ledger.valid_id(e.get("id"))]


def insert_block(messages, block):
    """`messages` with the bootstrap inserted at the first extras slot (spec
    D4), or None when it is already present."""
    for msg in messages:
        if msg.get("content") == block:
            return None
    k = 0
    while k < len(messages) and messages[k].get("role") == "system":
        k += 1
    scoped = [i for i in range(k) if messages[i].get("turn_scoped")]
    if scoped:
        pos, mark = scoped[0], False
    else:
        marked = [i for i in range(k) if messages[i].get("cache_control")]
        pos, mark = (marked[-1] + 1 if marked else k), True
    msg = {"role": "system", "content": block, "turn_scoped": True}
    if mark:
        msg["cache_control"] = True
    return messages[:pos] + [msg] + messages[pos:]


def before_llm_call(payload, view):
    sid = payload.get("session_id")
    if not _nonempty(sid):
        return _skip(view, sid, "no_payload")
    wdir = wisdom_dir(view)
    messages = payload.get("messages")
    fallback = False
    try:
        try:
            store = _read_store(wdir, sid)
        except LockTimeout:
            fallback = True
            store = load_store(wdir, sid)  # unlocked-read: rule-2 fallback
            if store is INVALID:
                store = None
    except StoreUnreadable:
        return _io_failed(view, sid, "store_busy")
    if store is not None and store["state"] == "off":
        return _skip(view, sid, "delivery_off")
    if fallback and (store is None or store["state"] != "on"):
        return _skip(view, sid, "lock_timeout")  # the fallback never writes
    if store is None or store["state"] == "pending":
        if not _messages_ok(messages):
            try:
                with locked(session_path(wdir, sid)):
                    cur = load_store(wdir, sid)
                    if cur is None:
                        cur = new_store(sid)
                        off_reason = "unreadable"
                    elif cur is INVALID:
                        # O-A: latch OFF; the ruled reason replaces the
                        # unreadable sentinel.
                        cur = new_store(sid)
                        off_reason = "invalid_store"
                    else:
                        # A pending store confirms OFF ("unreadable").
                        off_reason = "unreadable"
                    cur["state"] = "off"
                    cur["off_reason"] = off_reason
                    save_store(wdir, sid, cur)
            except StoreUnreadable:
                return _io_failed(view, sid, "store_busy")
            except OSError:
                return _io_failed(view, sid, "store_failed")
            return _skip(view, sid, off_reason)
        seen = scan_messages(messages)
        prune(wdir)
        try:
            entries, store = ensure_boot_entries(
                view, wdir, sid, payload.get("cwd"), deadline=_clock() + BOOTSTRAP_BUDGET)
            if store["state"] == "off":
                return _skip(view, sid, "delivery_off")
            if entries is None:
                # A transient recall failure: stay pending (no block, no
                # deliveries) and retry on the next model call (spec D5).
                return _skip(view, sid, "bootstrap_retry")
            block = render_bootstrap(
                entries, set(seen), store["boot_index"], store["boot_source"])
            with locked(session_path(wdir, sid)):
                cur = load_store(wdir, sid)
                if cur is INVALID:
                    cur = _latch_invalid(wdir, sid)
                elif cur is None:
                    cur = new_store(sid)
                if cur["state"] == "off":
                    return _skip(view, sid, "delivery_off")
                if cur["state"] == "pending":
                    cur["state"] = "on"
                    note_ids(cur, "seen_ids", seen)
                    cur["bootstrap_block"] = block
                    note_ids(cur, "bootstrap_ids", ct_ledger.scan_ids(block))
                    cur["boot_entries"] = None
                cur["step"] += 1
                save_store(wdir, sid, cur)
        except LockTimeout:
            return _skip(view, sid, "lock_timeout")
        except StoreUnreadable:
            return _io_failed(view, sid, "store_busy")
        except OSError:
            return _io_failed(view, sid, "store_failed")
        except Exception:
            # Leave the store as it is (another process may own newer state):
            # fail closed for this call only; the next call retries.
            logger.debug("wisdom-da: confirm failed", exc_info=True)
            return _skip(view, sid, "store_failed")
        store = cur
    else:
        # The stored block never changes once the session is on, so the
        # pre-read above is enough to insert it: a lock timeout only
        # costs this call's step tick, never the block (cache-safe).
        try:
            with locked(session_path(wdir, sid)):
                cur = load_store(wdir, sid)
                if cur is not None and cur is not INVALID and cur["state"] == "on":
                    cur["step"] += 1
                    save_store(wdir, sid, cur)
        except LockTimeout:
            _skip(view, sid, "lock_timeout")
        except StoreUnreadable:
            _io_failed(view, sid, "store_busy")
        except OSError:
            _io_failed(view, sid, "store_failed")
    block = store["bootstrap_block"]
    if not block or not _messages_ok(messages):
        return None
    updated = insert_block(messages, block)
    if updated is None:
        return None
    return {"hook_specific_output": {"hook_event_name": "before_llm_call",
                                     "updated_messages": updated}}


# ---------------------------------------------------------------------------
# user_prompt_submit / user_followup_submit (spec D6)
# ---------------------------------------------------------------------------


def _expire_pending(view, sid, store):
    pending = store.get("pending_live")
    if isinstance(pending, dict):
        _skip(view, sid, "no_tool_call", channel="deferred", record=True,
              query=pending.get("query"), result=pending.get("result"),
              ledger=sorted(ledger_of(store)))
    store["pending_live"] = None


def prompt_query(prompt):
    """The user's own text. Docker Agent appends pasted or attached content
    as `<attached_file path="…">…</attached_file>` after the typed text
    (pkg/app/app.go:974, pkg/chat/chat.go:335 at v1.150.0). Parsing those
    blocks out is fragile (content can contain the closing tag), so this
    fails closed: only the text BEFORE the first `<attached_file` is kept,
    and "" (no query) when nothing is left."""
    head = prompt.split(_ATTACHED_TAG, 1)[0]
    return ct_wisdom_live.user_text(head)


def user_prompt_submit(payload, view):
    event = payload.get("hook_event_name")
    sid = payload.get("session_id")
    prompt = payload.get("prompt")
    channel = event or "user_prompt_submit"
    if not _nonempty(sid) or not _nonempty(prompt) or _ENVELOPE_RE.match(prompt.lstrip()):
        return _skip(view, sid, "provenance", channel=channel, record=_nonempty(sid))
    wdir = wisdom_dir(view)
    try:
        with locked(session_path(wdir, sid)):
            store = load_store(wdir, sid)
            if store is INVALID:
                store = _latch_invalid(wdir, sid)
            elif store is None:
                store = new_store(sid)
            if store["state"] == "off":
                return _skip(view, sid, "delivery_off", channel=channel, record=True)
            _expire_pending(view, sid, store)
            save_store(wdir, sid, store)
    except StoreUnreadable:
        return _io_failed(view, sid, "store_busy", channel=channel, record=True)
    except OSError:
        return _io_failed(view, sid, "store_failed", channel=channel, record=True)
    breaker = breaker_for(wdir)
    if breaker.is_open():
        return _skip(view, sid, "breaker_open", channel=channel, record=True)
    query = prompt_query(prompt)
    if not query:
        return _skip(view, sid, "empty_query", channel=channel, record=True)
    # One wall budget for every ct call this hook makes, under the 10 s hook
    # timeout: a step that could not finish inside it is not started.
    deadline = _clock() + PROMPT_BUDGET
    path, fclass = find_ct(wdir, view, need_match=True)
    if path is None:
        return _skip(view, sid, fclass, channel=channel, record=True)
    exclude = exclude_of(store)
    if store["state"] == "pending":
        # The first message of a session runs before its first model call:
        # recall the bootstrap now (cached for that call) and exclude the
        # ids its block will carry, so the message's 2 slots go to new facts.
        entries = store["boot_entries"]
        # Started only when it can end in time; the match below then runs
        # only if its own timeout still fits, so the total stays <= budget.
        if entries is None and deadline - _clock() >= ct_wisdom.RECALL_TIMEOUT:
            try:
                entries, store = ensure_boot_entries(
                    view, wdir, sid, payload.get("cwd"), deadline=deadline,
                    may_probe=False, recall_on_none=False)
            except StoreUnreadable:
                return _io_failed(view, sid, "store_busy", channel=channel, record=True)
            except OSError:
                return _io_failed(view, sid, "store_failed", channel=channel, record=True)
            if store["state"] == "off":
                return _skip(view, sid, "delivery_off", channel=channel, record=True)
        boot = boot_carried_ids(dict(store, boot_entries=entries))
        exclude = (boot + exclude)[: ct_wisdom_live.EXCLUDE_MAX]
    if deadline - _clock() < ct_wisdom_live.LIVE_TIMEOUT:
        breaker.record_failure()
        return _skip(view, sid, "budget", channel=channel, record=True, query=query)
    result, rclass, _sent = ct_wisdom_live.match_wisdom(
        path, query, ct_wisdom_live.LIVE_MAX_PER_TURN, exclude)
    if rclass is not None:
        _after_ct_failure(wdir, rclass, breaker)
        return _skip(view, sid, rclass, channel=channel, record=True, query=query)
    breaker.record_success()
    transient = transient_mode(view)
    try:
        with locked(session_path(wdir, sid)):
            cur = load_store(wdir, sid)
            if cur is None or cur is INVALID or cur["state"] == "off":
                return _skip(view, sid, "store_changed", channel=channel, record=True)
            ledger = ledger_of(cur) | set(boot_carried_ids(cur))
            if transient and cur["state"] == "on":
                block, delivered = ct_wisdom_live.render_live_block(
                    result["entries"], result["corrections"], ledger)
                if not block:
                    return _skip(view, sid, "zero_hits", channel=channel, record=True,
                                 query=query, result=result, ledger=sorted(ledger))
                save_store(wdir, sid, note_ids(cur, "delivered_ids", delivered))
                _record("delivery", view, {
                    "channel": channel, "session_id": sid, "query": query, "result": result,
                    "ledger": sorted(ledger), "delivered": list(delivered), "block": block})
                return {"hook_specific_output": {"hook_event_name": event,
                                                 "additional_context": block}}
            if not ct_wisdom_activity.render_candidates(result["entries"], result["corrections"], ledger):
                return _skip(view, sid, "zero_hits", channel="deferred", record=True,
                             query=query, result=result, ledger=sorted(ledger))
            cur["pending_live"] = {"query": query, "result": result}
            save_store(wdir, sid, cur)
    except StoreUnreadable:
        return _io_failed(view, sid, "store_busy", channel=channel, record=True)
    except OSError:
        return _io_failed(view, sid, "store_failed", channel=channel, record=True)
    return None


# ---------------------------------------------------------------------------
# tool_response_transform (spec D6, D7, D8)
# ---------------------------------------------------------------------------


def _stub(fact_id):
    # Same stub as Hermes ct_tool_dedup (the agent still sees the hit).
    return {"id": fact_id, "in_context": True,
            "note": "already in context: ct-fact:%s" % fact_id}


def rewrite_recall(text, ledger):
    """(new_text | None, new_ids) for one CT recall JSON envelope."""
    new_ids = []
    try:
        inner = json.loads(text)
    except (ValueError, TypeError):
        return None, new_ids
    if not isinstance(inner, dict) or not isinstance(inner.get("wiki_entries"), list):
        return None, new_ids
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
        return None, new_ids
    inner["wiki_entries"] = rewritten
    return json.dumps(inner, ensure_ascii=False), new_ids


def _recall_dedup(payload, view, sid, wdir):
    response = payload.get("tool_response")
    if not isinstance(response, str) or payload.get("tool_error"):
        return None
    try:
        with locked(session_path(wdir, sid)):
            store = load_store(wdir, sid)
            if store is None or store is INVALID or store["state"] != "on":
                return None
            updated, new_ids = rewrite_recall(response, ledger_of(store))
            if new_ids:
                try:
                    save_store(wdir, sid, note_ids(store, "tool_ids", new_ids))
                except OSError:
                    # The stub only removes repeats, so still return it (R1).
                    _io_failed(view, sid, "store_failed")
    except StoreUnreadable:
        return _io_failed(view, sid, "store_busy")
    if not updated:
        return None
    return {"hook_specific_output": {"hook_event_name": "tool_response_transform",
                                     "updated_tool_response": updated}}


def release_claim(view, wdir, sid, use_id):
    """The block a tool call claimed did not fit a later call of that call
    (the final result, typically): the model will not see it, so its ids
    leave the ledger again (never shown means never delivered) and the claim
    is dropped. Later calls of this tool call get nothing."""
    try:
        with locked(session_path(wdir, sid)):
            cur = load_store(wdir, sid)
            claim = (cur["claims"].pop(use_id, None)
                     if cur is not None and cur is not INVALID else None)
            if claim is not None:
                gone = set(claim["ids"])
                cur["delivered_ids"] = [i for i in cur["delivered_ids"] if i not in gone]
                still = ledger_of(cur)
                cur["order"] = [i for i in cur["order"] if i in still]
                save_store(wdir, sid, cur)
    except LockTimeout:
        pass
    except StoreUnreadable:
        return _io_failed(view, sid, "store_busy")
    except OSError:
        return _io_failed(view, sid, "store_failed")
    return _skip(view, sid, "near_limit")


def tool_response_transform(payload, view):
    deadline = _clock() + TRANSFORM_CT_BUDGET
    sid = payload.get("session_id")
    if not _nonempty(sid):
        return _skip(view, sid, "no_payload")
    wdir = wisdom_dir(view)
    name, category = payload.get("tool_name"), payload.get("tool_category")
    if da_activity.is_ct_tool(name, category):
        if da_activity.is_recall_tool(name, category):
            return _recall_dedup(payload, view, sid, wdir)
        return _skip(view, sid, "ct_tool")
    response = payload.get("tool_response")
    try:
        store = _read_store(wdir, sid)
    except LockTimeout:
        return _skip(view, sid, "lock_timeout")
    except StoreUnreadable:
        return _io_failed(view, sid, "store_busy")
    use_id = payload.get("tool_use_id")
    use_id = use_id if _nonempty(use_id) else None
    if store is not None and use_id is not None and use_id in store["claims"]:
        # A later call for the same tool call (a streamed shell chunk, then
        # the final result): the same block again, no new claim (P16). Any
        # call that cannot carry it (an error result, a JSON list, no room)
        # releases the claim: never shown means never delivered.
        claim = store["claims"][use_id]
        replay = None
        if not payload.get("tool_error") and isinstance(response, str):
            replay = ct_wisdom_activity.splice(response, claim["block"])
        if replay is None or not _fits(replay):
            return release_claim(view, wdir, sid, use_id)
        return {"hook_specific_output": {"hook_event_name": "tool_response_transform",
                                         "updated_tool_response": replay}}
    if payload.get("tool_error"):
        return _skip(view, sid, "tool_error")
    if not isinstance(response, str) or ct_wisdom_activity._splice_mode(response) is None:
        return _skip(view, sid, "unsupported_result")
    if store is None or store["state"] != "on":
        return _skip(view, sid, "no_store" if store is None else store["state"])
    if not _precheck(response):
        return _skip(view, sid, "near_limit")
    args = payload.get("tool_input")
    activity = da_activity.activity_for(name, args if isinstance(args, dict) else None,
                                        payload.get("cwd"), view)
    if activity is not None and not da_activity.query_for(activity):
        activity = None
    breaker = breaker_for(wdir)

    # Phase A (locked): claim the pending per-message result and this step's
    # activity slot. The lock is never held across a ct call.
    live = None
    run_activity = False
    try:
        with locked(session_path(wdir, sid)):
            cur = load_store(wdir, sid)
            if cur is None or cur is INVALID or cur["state"] != "on":
                return _skip(view, sid, "store_changed")
            changed = False
            if isinstance(cur.get("pending_live"), dict):
                live = cur["pending_live"]
                cur["pending_live"] = None
                changed = True
            if activity is not None:
                key = json.dumps(list(activity.key))
                if cur["activity_step"] == cur["step"]:
                    _skip(view, sid, "step_used")
                elif key in cur["recent_keys"]:
                    _skip(view, sid, "seen_key")
                elif breaker.is_open():
                    _skip(view, sid, "breaker_open", channel="activity", record=True,
                          query=da_activity.query_for(activity), activity=activity.line)
                else:
                    cur["activity_step"] = cur["step"]
                    cur["recent_keys"] = (cur["recent_keys"] + [key])[-RECENT_KEYS_MAX:]
                    run_activity = changed = True
            if changed:
                save_store(wdir, sid, cur)
            exclude = exclude_of(cur)
    except StoreUnreadable:
        return _io_failed(view, sid, "store_busy")
    except OSError:
        return _io_failed(view, sid, "store_failed")

    # Phase B: the activity's CT call, outside the lock.
    act_result = None
    query = da_activity.query_for(activity) if run_activity else None
    act_base = {"query": query, "activity": activity.line} if run_activity else {}
    if run_activity:
        path, fclass = find_ct(wdir, view, need_match=True)
        if path is None:
            _release_recent_key(wdir, sid, key)
            _skip(view, sid, fclass, channel="activity", record=True, **act_base)
        else:
            flags, tclass = activity_targets(wdir, view, path)
            if tclass is not None:
                _skip(view, sid, tclass, channel="activity", record=True, **act_base)
            else:
                kind = ct_wisdom_activity.target_kind(activity) if flags else None
                cwd = activity.root if kind == "path" else None
                # match_wisdom reports which form it actually sent
                # (3-tuple): a `--path=` match only ran the flags when the
                # root passed the safety check at spawn time; an exit from a
                # positional fallback says nothing about the flags. The
                # report, not a pre-call guess, drives the reaction below.
                act_result, rclass, flag_call = ct_wisdom_live.match_wisdom(
                    path, query, ct_wisdom_activity.ACTIVITY_MAX_PER_STEP, exclude,
                    kind=kind, cwd=cwd)
                if rclass is not None:
                    if rclass == "exit" and flag_call:
                        # A failed flag call: settle it with a check probe
                        # (when the budget still fits one) so a working-but-
                        # failing flag is marked, not re-called every hook.
                        # Breaker charged once.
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
                    _skip(view, sid, rclass, channel="activity", record=True, **act_base)
                    act_result = None
                else:
                    breaker.record_success()
    if live is None and act_result is None:
        return None

    # Phase C (locked): render against the ledger as it is NOW, record the
    # ids, write, and only then emit (at-most-once).
    try:
        with locked(session_path(wdir, sid)):
            cur = load_store(wdir, sid)
            if cur is None or cur is INVALID or cur["state"] != "on":
                return _skip(view, sid, "store_changed")
            ledger = ledger_of(cur)
            parts, events = [], []  # parts: (ids, block, delivery event); deferred first
            if live is not None:
                result = live.get("result") if isinstance(live.get("result"), dict) else {}
                block, delivered = render_deferred_block(
                    result.get("entries") or [], result.get("corrections") or [], ledger)
                if block:
                    parts.append((delivered, block, {
                        "channel": "deferred", "session_id": sid, "query": live.get("query"),
                        "result": result, "ledger": sorted(ledger), "delivered": delivered,
                        "block": block, "tool_name": name}))
                else:
                    events.append(("skip", {"channel": "deferred", "session_id": sid,
                                            "query": live.get("query"), "result": result,
                                            "ledger": sorted(ledger), "reason": "zero_hits"}))
            if act_result is not None:
                taken = ledger | {i for p in parts for i in p[0]}
                chosen = None
                for item, superseded in ct_wisdom_activity.render_candidates(
                        act_result["entries"], act_result["corrections"], taken):
                    block = ct_wisdom_activity.render_activity_block(item, superseded, activity)
                    if block:
                        chosen = (item, block)
                        break
                if chosen is not None:
                    parts.append(([chosen[0]["id"]], chosen[1], dict(
                        act_base, channel="activity", session_id=sid, result=act_result,
                        ledger=sorted(taken), delivered=[chosen[0]["id"]], block=chosen[1],
                        tool_name=name)))
                else:
                    events.append(("skip", dict(act_base, channel="activity", session_id=sid,
                                                result=act_result, ledger=sorted(taken),
                                                reason="zero_hits")))
            # All of it if it fits under the limiter; else the deferred block
            # alone (it has priority); else nothing.
            out, used = None, []
            options = [parts] + ([parts[:1]] if live is not None and len(parts) > 1 else [])
            for option in options if parts else []:
                candidate = ct_wisdom_activity.splice(response, "\n\n".join(p[1] for p in option))
                if candidate is not None and _fits(candidate):
                    out, used = candidate, option
                    break
            for part in parts:
                if part in used:
                    note_ids(cur, "delivered_ids", part[0])
                    events.append(("delivery", part[2]))
                else:
                    events.append(("skip", dict(part[2], reason="near_limit")))
            # Unused parts are not recorded as delivered, but the claimed pending
            # result and step slot stay spent (at-most-once).
            if out is not None:
                if use_id is not None:
                    cur["claims"][use_id] = {
                        "block": "\n\n".join(p[1] for p in used),
                        "ids": [i for p in used for i in p[0]]}
                    while len(cur["claims"]) > CLAIMS_MAX:
                        cur["claims"].pop(next(iter(cur["claims"])))
                save_store(wdir, sid, cur)
    except StoreUnreadable:
        return _io_failed(view, sid, "store_busy")
    except OSError:
        return _io_failed(view, sid, "store_failed")
    for kind, event in events:
        _record(kind, view, event)
    if not out:
        return None
    return {"hook_specific_output": {"hook_event_name": "tool_response_transform",
                                     "updated_tool_response": out}}


# ---------------------------------------------------------------------------
# entry point
# ---------------------------------------------------------------------------

_HANDLERS = {
    "before_llm_call": before_llm_call,
    "user_prompt_submit": user_prompt_submit,
    "user_followup_submit": user_prompt_submit,
    "tool_response_transform": tool_response_transform,
}


def handle(payload, env=None):
    """Dispatch one hook payload; returns the output dict or None. Never raises."""
    try:
        view = env_view(env)
        if in_sandbox(view) or not isinstance(payload, dict):
            return None
        handler = _HANDLERS.get(payload.get("hook_event_name"))
        if handler is None:
            return None
        return handler(payload, view)
    except Exception:
        logger.debug("wisdom-da: hook failed", exc_info=True)
        return None


def respond(payload, env=None):
    """handle() plus verbose mode: the notices the recorder produced become
    the top-level `system_message`, which Docker Agent shows as a warning and
    never adds to the session (spec D10). `hook_specific_output` is never
    touched. Never raises."""
    notices = []
    previous = ct_wisdom_verbose.set_sink(notices.append)
    try:
        directive = handle(payload, env)
    finally:
        ct_wisdom_verbose.set_sink(previous)
    if not notices:
        return directive
    try:
        return dict(directive or {}, system_message="\n\n".join(notices))
    except Exception:
        return directive


def main():
    try:
        raw = sys.stdin.read()
    except Exception:
        return
    try:
        payload = json.loads(raw) if raw.strip() else None
    except Exception:
        return
    directive = respond(payload)
    if directive:
        try:
            sys.stdout.write(json.dumps(directive, ensure_ascii=False))
            sys.stdout.flush()
        except Exception:
            pass


if __name__ == "__main__":
    try:
        main()
    except BaseException:
        pass
    os._exit(0)
