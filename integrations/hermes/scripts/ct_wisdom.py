#!/usr/bin/env python3
"""ct_wisdom.py — wisdom-layer auto-inclusion for the Hermes integration.

Renders the `curated-thoughts-wisdom` system-prompt section: semantically
relevant wisdom-layer (wiki) entries injected at session start, once per
session, cache-safe, fail-open — per the converged design spec
(docs/superpowers/specs/2026-09-30-wisdom-auto-inclusion-design.md).

Design invariants (single source of truth for failure classes):

* `discover_ct()` -> (path | None, failure_class | None). "probe_timeout" is
  NOT memoized (a slow first-run binary must not darken a session); a
  deterministic discovery miss (None, None) IS memoized.
* `recall_wiki()` -> (entries | None, failure_class | None). "timeout" /
  "exit" / "spawn" are NOT memoized (possibly-transient backend state — the
  next render retries); zero hits ([], None) and a parse error (None, None)
  ARE memoized.
* `_render_wisdom()` is the SOLE owner of the failure-class actions: it maps
  every class to memoize-or-not and, on "spawn", invalidates the accepted-path
  discovery cache so a reinstalled/moved `ct` recovers.
* Sanitization order (spec cycle 2): (0) strip the `ct-fact:` token and the
  `<!-- hermes-plugin-section` marker to a joint fixpoint (live-delivery
  spec — a fact must not forge a ledger entry; removing one can splice the
  other together, so neither is stable until both are); THEN indent any line
  starting `## Plugin Context: `. Applied to titles AND text — a forged frame
  would break host resume-restore.
* Memo: {session_id -> block}, lock-guarded check, `ct` subprocess OUTSIDE the
  lock, setdefault first-writer-wins, LRU bound N=256, empty session_id -> ""
  with no memo write.

Read-only brain access: `ct wisdom brief` / `ct recall` subprocesses only. No SQLite, no ~/.brain
writes, no sidecar contact. Stdlib only; every entry point is non-raising.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import sys
import threading
import time
from collections import OrderedDict, namedtuple
from collections.abc import Mapping

import ct_ledger

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# constants (spec OQ5/OQ6). PROVISIONAL until the Task 7 e2e run in this PR:
# RECALL_TIMEOUT/PROBE_TIMEOUT bound the worst-case prompt-assembly stall
# (~3 s probe + 5 s recall); warm recall measured ~0.7 s, cold-start
# measurement lands with Task 7, after which these hard-freeze.
# ---------------------------------------------------------------------------

SEED_QUERY = "curated thoughts agent memory wisdom procedures"  # provisional; frozen at e2e
RECALL_TIMEOUT = 5  # seconds; provisional until the Task 7 cold-path measurement
PROBE_TIMEOUT = 3  # seconds, identity probe (`ct --help`)
RECALL_K = 3  # top-k wiki entries
MAX_BLOCK_CHARS = 2500  # registered max_chars; host measures STRIPPED text
MEMO_MAX_SESSIONS = 256

# cwd basenames too generic to help the semantic query (spec §Approach 2).
_CWD_DENYLIST = {"tmp", "home", "users"}

_FORBIDDEN_MARKER = "<!-- hermes-plugin-section"
_FORBIDDEN_HEADING = "## Plugin Context: "
_HEADING_INDENT = "    " + _FORBIDDEN_HEADING  # 4-space indent defeats the frame

_PROBE_IDENTITY = "Curated Thoughts"

PROVENANCE_VOCAB = ("librarian_inferred", "user_stated", "user_confirmed", "immutable_document")
FACT_KINDS = ("rule", "decision", "lesson", "trap")


def label_suffix(provenance, kind):
    """` (provenance: P)` + (` (kind: K)` if K valid); out-of-vocab -> unlabeled."""
    # The allowlist is checked against the trimmed RAW value: sanitizing first
    # could splice a forged marker out of the middle of a value into a valid one.
    p = provenance.strip() if isinstance(provenance, str) else ""
    k = kind.strip() if isinstance(kind, str) else ""
    out = " (provenance: %s)" % (p if p in PROVENANCE_VOCAB else "unlabeled")
    if k in FACT_KINDS:
        out += " (kind: %s)" % k
    return out


# ---------------------------------------------------------------------------
# discovery + identity probe
# ---------------------------------------------------------------------------

_accepted_ct_path = None
_discovery_lock = threading.Lock()


def _candidate_paths(platform=None, env=None):
    """Ordered, platform-appropriate fallback locations for `ct` (spec OQ2).

    `shutil.which("ct")` is tried first by discover_ct; these explicit
    candidates cover installs that are not on PATH.
    """
    platform = sys.platform if platform is None else platform
    env = os.environ if env is None else env
    home = os.path.expanduser("~")
    if platform == "darwin":
        return [
            os.path.join(home, "bin", "ct"),
            "/usr/local/bin/ct",
            "/opt/homebrew/bin/ct",
        ]
    if platform.startswith("win"):
        profile = env.get("USERPROFILE", "")
        local = env.get("LOCALAPPDATA", "")
        out = []
        if profile:
            # Literal backslash joins: os.path.join would use the host's
            # separator and this branch can be evaluated on POSIX too.
            out.append(profile.rstrip("\\/") + "\\bin\\ct.exe")
        if local:
            out.append(local.rstrip("\\/") + "\\CuratedThoughts\\bin\\ct.exe")
        return out
    return [
        os.path.join(home, ".local", "bin", "ct"),
        "/usr/bin/ct",
        "/usr/local/bin/ct",
        os.path.join(home, "bin", "ct"),
    ]


def _usable_candidate(path):
    """Filesystem gate before the identity probe. POSIX requires the exec bit
    (os.access X_OK); Windows candidates only need to exist (os.path.isfile) —
    exec-bit semantics do not translate."""
    if sys.platform.startswith("win"):
        return os.path.isfile(path)
    return os.access(path, os.X_OK)


def _identity_probe(ct_path):
    """Run `<ct> --help` under the single subprocess contract and return
    whether the output names Curated Thoughts (verified 2026-09-30: line 1 of
    the real help text does; chart-testing's unrelated `ct` does not).

    Returns "ok" | "timeout" | "reject".
    """
    try:
        proc = subprocess.run(
            [ct_path, "--help"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=PROBE_TIMEOUT,
            cwd=os.path.expanduser("~"),
        )
    except subprocess.TimeoutExpired:
        return "timeout"
    except OSError:
        # Could not even spawn it (binary vanished between the access check and
        # exec, permissions on POSIX gate earlier, PATHEXT variance on
        # Windows). Treat as a rejection and keep searching.
        return "reject"
    blob = (proc.stdout or b"") + (proc.stderr or b"")
    if _PROBE_IDENTITY.encode("utf-8") in blob:
        return "ok"
    return "reject"


def reset_discovery_cache():
    """TEST-ONLY hook: clear the process-wide accepted-path cache."""
    global _accepted_ct_path
    with _discovery_lock:
        _accepted_ct_path = None
    reset_brief_capability_cache()  # a reset path must be re-probed too


def discover_ct(env=None):
    """Locate a `ct` binary that really is Curated Thoughts.

    Returns (path | None, failure_class | None):
      (path, None)          — accepted (cached process-wide after first accept)
      (None, "probe_timeout") — a candidate's identity probe timed out
                                (NOT memoized — next render retries)
      (None, None)          — deterministic discovery miss (NOT memoized
                              here: every call searches again; the
                              Hermes autonomous-work path remembers a miss for a
                              cooldown (CT_UNUSABLE_PAUSE))
    """
    global _accepted_ct_path
    # Cache check under the lock; the probe runs outside it so a slow first
    # run never serializes prompt assembly (same shape as the health cache).
    with _discovery_lock:
        cached = _accepted_ct_path
    if cached is not None:
        return cached, None

    env = os.environ if env is None else env
    which_path = shutil.which("ct", path=env.get("PATH"))
    candidates = ([which_path] if which_path else []) + _candidate_paths(
        platform=sys.platform, env=env
    )
    for cand in candidates:
        if not cand or not _usable_candidate(cand):
            continue
        verdict = _identity_probe(cand)
        if verdict == "ok":
            logger.debug("wisdom: ct accepted: %s", cand)
            with _discovery_lock:
                if _accepted_ct_path is None:
                    _accepted_ct_path = cand
            return cand, None
        logger.debug("wisdom: ct candidate rejected (%s): %s", verdict, cand)
        if verdict == "timeout":
            return None, "probe_timeout"
    logger.debug("wisdom: no ct candidate passed the identity probe")
    return None, None


# ---------------------------------------------------------------------------
# query construction
# ---------------------------------------------------------------------------


def query_for(session_info):
    """Build the recall query: frozen seed + cwd basename when non-degenerate.

    Degenerate = cwd absent/empty, basename equals the home directory's
    basename, or basename in the denylist — in those cases the seed alone is
    used (measured: metadata-only queries retrieve zero entries; the seed does
    the semantic work). Byte-stable for a given session_info.
    """
    if not session_info:
        return SEED_QUERY
    cwd = session_info.get("cwd") or ""
    basename = os.path.basename(cwd.rstrip("/\\")) if cwd else ""
    if not basename:
        return SEED_QUERY
    home_basename = os.path.basename(os.path.expanduser("~").rstrip("/\\"))
    if (basename == home_basename
            or basename.lower() == home_basename.lower()
            or basename.lower() in _CWD_DENYLIST):
        return SEED_QUERY
    return SEED_QUERY + " " + basename


# ---------------------------------------------------------------------------
# recall wrapper
# ---------------------------------------------------------------------------


def recall_wiki(ct_path, query):
    """Run `ct recall <query> --json --k 3` and return wiki entries.

    Returns (entries | None, failure_class | None):
      ([(title, text, fact_id, provenance | None, kind | None), ...], None)
                                   — success (items without a valid id
                                     dropped; provenance from `source_type`)
      ([], None)                   — zero hits (memoized by the orchestrator)
      (None, None)                 — JSON parse error (memoized)
      (None, "timeout")            — subprocess timeout (NOT memoized)
      (None, "exit")               — non-zero exit (NOT memoized)
      (None, "spawn")              — OSError spawning ct (NOT memoized; the
                                     orchestrator invalidates the discovery
                                     cache on this class)
    """
    try:
        proc = subprocess.run(
            [ct_path, "recall", query, "--json", "--k", str(RECALL_K)],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=RECALL_TIMEOUT,
            cwd=os.path.expanduser("~"),
        )
    except subprocess.TimeoutExpired:
        return None, "timeout"
    except OSError:
        return None, "spawn"
    if proc.returncode != 0:
        logger.debug("wisdom: ct recall exited %s", proc.returncode)
        return None, "exit"
    try:
        data = json.loads(proc.stdout.decode("utf-8", errors="replace"))
    except (ValueError, UnicodeDecodeError):
        return None, None
    if not isinstance(data, dict) or not isinstance(data.get("wiki"), list):
        return None, None
    entries = []
    for item in data["wiki"]:
        if not isinstance(item, dict):
            continue
        fact_id = item.get("id")
        if not ct_ledger.valid_id(fact_id):
            logger.debug("wisdom: wiki item without a valid id dropped")
            continue
        title = item.get("title")
        text = item.get("text")
        entries.append(
            (
                title if isinstance(title, str) else "",
                text if isinstance(text, str) else "",
                fact_id,
                item.get("source_type") if isinstance(item.get("source_type"), str) else None,
                item.get("kind") if isinstance(item.get("kind"), str) else None,
            )
        )
    return entries, None


# ---------------------------------------------------------------------------
# sanitize + render
# ---------------------------------------------------------------------------


def _sanitize(value):
    """Defuse a forged Hermes plugin-section frame inside a wisdom field.

    Order matters (spec cycle 2): remove the ct-fact token and the marker
    substring to a JOINT fixpoint — one pass can splice two fragments into a
    fresh token or marker, and removing either can splice the other — and only
    THEN indent any line-start `## Plugin Context: ` the removal exposed
    (indent-first would let removal re-expose a clean heading).
    """
    if not isinstance(value, str):
        value = "" if value is None else str(value)
    while ct_ledger._FORGE_TOKEN in value or _FORBIDDEN_MARKER in value:
        value = ct_ledger.strip_forged(value)
        value = value.replace(_FORBIDDEN_MARKER, "")
    lines = [
        _HEADING_INDENT + line[len(_FORBIDDEN_HEADING):]
        if line.startswith(_FORBIDDEN_HEADING)
        else line
        for line in value.split("\n")
    ]
    return "\n".join(lines)


BLOCK_HEADING = "## Curated Thoughts \u2014 relevant memory"
_ELLIPSIS = "\u2026"


def render_block(entries, index_text="", whole_only=False):
    """Render sanitized wiki entries into the bounded wisdom block.

    Entries are 2-, 3- or 5-tuples `(title, text[, id[, provenance, kind]])`.
    Structure: the block heading, then per entry
    `**{title}** <marker> (provenance: P)[ (kind: K)]\n{text}` (the marker only
    for a valid id; the label per `label_suffix`), joined with blank lines.
    The hard cap is MAX_BLOCK_CHARS on the final STRIPPED length (the host
    measures stripped text and DROPS over-length sections -- it never
    truncates). Entries with no content are skipped. A block whose heading
    alone exceeds the cap renders as "".

    Default mode: entries that fit are included whole; the first entry that
    does not fit whole is TRUNCATED to the remaining budget (title kept) and
    further entries are dropped.

    `whole_only=True` (the brief): statements are added whole only, stopping
    at the first that does not fit; nothing is ever truncated.

    `index_text` (the brief's coverage index): sanitized and collapsed to one
    line, `len(line) + 2` chars are reserved inside the cap before any entry
    is added, and the line is appended after a blank line only when at least
    one entry rendered.
    """
    if not entries:
        return ""
    heading = _sanitize(BLOCK_HEADING)
    parts = []
    index_line = _sanitize(" ".join(index_text.split())) if index_text else ""
    if not index_line.strip():  # whitespace left by stripped markers; keep any heading indent
        index_line = ""
    used = len(heading) + 2  # heading + canonical blank-line separator
    if index_line:
        used += len(index_line) + 2  # reserved first; appended only if parts
    for entry in entries:
        title, text = entry[0], entry[1]
        fact_id = entry[2] if len(entry) > 2 else None
        provenance = entry[3] if len(entry) > 3 else None
        kind = entry[4] if len(entry) > 4 else None
        clean_title = _sanitize(title).strip()
        clean_text = _sanitize(text)
        if not clean_title and not clean_text.strip():
            continue  # no usable content: do not burn a k=3 slot on "****\n"
        title_line = "**%s**" % clean_title
        if ct_ledger.valid_id(fact_id):
            title_line += " " + ct_ledger.marker(fact_id)
        title_line += label_suffix(provenance, kind)
        body = title_line + "\n" + clean_text
        sep = 2 if parts else 0  # canonical blank-line separator
        remaining = MAX_BLOCK_CHARS - used - sep
        if whole_only:
            if len(body) > remaining:
                break  # whole statements only: stop at the first that misses
            parts.append(body)
            used += sep + len(body)
            continue
        if remaining <= len(title_line) + 1:  # title alone cannot fit: skip
            continue
        if len(body) <= remaining:
            parts.append(body)
            used += sep + len(body)
            continue
        # Truncate to fit: keep the title line, cut the text (with ellipsis).
        # Budget accounts for title + the newline separator + the ellipsis.
        text_budget = remaining - len(title_line) - 1 - len(_ELLIPSIS)
        if text_budget > 0:
            body = title_line + "\n" + clean_text[:text_budget] + _ELLIPSIS
            parts.append(body)
            used += sep + len(body)
        break  # budget exhausted after a truncated entry
    if not parts:
        return ""
    block = heading + "\n\n" + "\n\n".join(parts)
    if index_line:
        block += "\n\n" + index_line
    return block


# ---------------------------------------------------------------------------
# session brief (`ct wisdom brief --json`) + bootstrap orchestration
# ---------------------------------------------------------------------------

BRIEF_SCHEMA = 1
BRIEF_TIMEOUT = 5  # seconds, same as RECALL_TIMEOUT
BRAIN_PATH_VARS = ("CURATED_BRAIN_DIR", "CURATED_BRAIN_DB", "CURATED_BRAIN_CONFIG")

Brief = namedtuple("Brief", "scope entries index")
BootResult = namedtuple("BootResult", "entries index source failure brief scope_none")

_brief_capability = {}
_brief_lock = threading.Lock()
_probe_local = threading.local()  # last probe outcome for THIS thread: "spawn" | None


def reset_brief_capability_cache():
    """TEST-ONLY hook: clear the per-path brief capability memo."""
    with _brief_lock:
        _brief_capability.clear()


def has_brief_capability(ct_path):
    """Does this `ct` know `wisdom brief`? (`ct wisdom brief --help`.)

    True (exit 0) / False (positive exit) are memoized per path; timeout,
    OSError or a negative exit (killed by signal) -> None, not memoized.
    Marker: on an OSError the per-thread `_probe_local.failure` is set to
    "spawn" (None otherwise); fetch_bootstrap reads it to tell a missing
    binary from a timeout.
    """
    _probe_local.failure = None
    with _brief_lock:
        if ct_path in _brief_capability:
            return _brief_capability[ct_path]
    try:
        proc = subprocess.run(
            [ct_path, "wisdom", "brief", "--help"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=PROBE_TIMEOUT,
            cwd=os.path.expanduser("~"),
        )
    except subprocess.TimeoutExpired:
        return None
    except OSError:
        _probe_local.failure = "spawn"  # lets fetch_bootstrap tell it from a timeout
        return None
    if proc.returncode < 0:
        return None
    result = proc.returncode == 0
    with _brief_lock:
        _brief_capability[ct_path] = result
    return result


def root_cwd_ok(session_cwd, ct_path, env):
    """True when `session_cwd` may be a CT child's process cwd: an absolute
    existing directory, `ct_path` absolute, and no brain path variable in
    `env` set to a non-absolute value (empty included: CT resolves an empty
    one against the working folder). Shared by `brief_cwd` and the activity
    target spawn (`match_wisdom(kind="path")`)."""
    if not isinstance(session_cwd, str) or not session_cwd:
        return False
    if not os.path.isabs(session_cwd) or not os.path.isdir(session_cwd):
        return False
    if not isinstance(ct_path, str) or not os.path.isabs(ct_path):
        return False
    for name in BRAIN_PATH_VARS:
        value = (env or {}).get(name)
        if value is not None and not (isinstance(value, str) and os.path.isabs(value)):
            return False
    return True


def brief_cwd(session_cwd, ct_path, env):
    """The folder to spawn `ct wisdom brief` in: the session folder when
    `root_cwd_ok` allows it (root cwd safety check); else home."""
    return session_cwd if root_cwd_ok(session_cwd, ct_path, env) else os.path.expanduser("~")


def run_brief(ct_path, cwd):
    """Run `ct wisdom brief --json` in `cwd`.

    Returns (Brief | None, failure_class | None): (None, None) on a parse
    error or schema mismatch; "timeout" / "exit" / "spawn" as in recall_wiki,
    except an OSError while `cwd` is not a directory is "exit" (transient).
    Never logs `cwd` or stderr.
    """
    try:
        proc = subprocess.run(
            [ct_path, "wisdom", "brief", "--json"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=BRIEF_TIMEOUT,
            cwd=cwd,
        )
    except subprocess.TimeoutExpired:
        return None, "timeout"
    except OSError:
        if not os.path.isdir(cwd):
            return None, "exit"
        return None, "spawn"
    if proc.returncode != 0:
        logger.debug("wisdom: ct wisdom brief exited %s", proc.returncode)
        return None, "exit"
    try:
        data = json.loads(proc.stdout.decode("utf-8", errors="replace"))
    except (ValueError, UnicodeDecodeError):
        return None, None
    if not isinstance(data, dict) or data.get("schema") != BRIEF_SCHEMA:
        return None, None
    statements = data.get("statements")
    if not isinstance(statements, list):
        return None, None
    scope = data.get("scope")
    if not isinstance(scope, str):
        return None, None
    entries = []
    for st in statements:
        if not isinstance(st, dict):
            continue
        fact_id = st.get("id")
        if not ct_ledger.valid_id(fact_id):
            continue
        title = st.get("title") if isinstance(st.get("title"), str) else ""
        text = st.get("text") if isinstance(st.get("text"), str) else ""
        if not title.strip() and not text.strip():
            continue
        entries.append((
            title, text, fact_id,
            st.get("source_type") if isinstance(st.get("source_type"), str) else None,
            st.get("kind") if isinstance(st.get("kind"), str) else None,
        ))
    index = data.get("index")
    index_text = index.get("text") if isinstance(index, dict) else None
    return Brief(scope, entries, index_text if isinstance(index_text, str) else ""), None


def fetch_bootstrap(ct_path, session_cwd, *, env=None, deadline=None,
                    brief_capable=None, may_probe=True, scope_none=False,
                    recall_on_none=True):
    """Get the session-start entries: the brief when `ct` supports it, else
    (or on scope "none") the seed recall. `deadline` is a time.monotonic()
    value (None = no limit); a step starts only if its timeout fits. `env` is
    used only for the cwd-safety check; the child process inherits os.environ."""
    env = os.environ if env is None else env

    def fits(timeout):
        return deadline is None or time.monotonic() + timeout <= deadline

    def not_started(capable, none=False):
        return BootResult(None, "", None, "not_started", capable, none)

    def recall():
        if not fits(RECALL_TIMEOUT):
            return None
        return recall_wiki(ct_path, query_for({"cwd": session_cwd}))

    capable = brief_capable
    if capable is None:
        if not may_probe or not fits(PROBE_TIMEOUT):
            return not_started(None)
        _probe_local.failure = None
        capable = has_brief_capability(ct_path)
        if capable is None:
            failure = "spawn" if getattr(_probe_local, "failure", None) == "spawn" else "probe_timeout"
            return BootResult(None, "", None, failure, None, False)
    if capable and not scope_none:
        if not fits(BRIEF_TIMEOUT):
            return not_started(capable)
        brief, cls = run_brief(ct_path, brief_cwd(session_cwd, ct_path, env))
        if cls is not None:
            return BootResult(None, "", None, cls, capable, False)
        if brief is None:
            return BootResult(None, "", None, "parse_error", capable, False)
        if brief.scope != "none":
            return BootResult(brief.entries, brief.index, "brief", None, capable, False)
        scope_none = True
    if capable and scope_none and not recall_on_none:
        return not_started(capable, True)
    got = recall()
    if got is None:
        return not_started(capable, scope_none)
    entries, cls = got
    if cls is not None:
        return BootResult(None, "", None, cls, capable, scope_none)
    if entries is None:
        return BootResult(None, "", None, "parse_error", capable, scope_none)
    return BootResult(entries, "", "recall", None, capable, scope_none)


# ---------------------------------------------------------------------------
# session memo
# ---------------------------------------------------------------------------


class WisdomMemo:
    """Session-keyed once-semantics: {session_id -> rendered block bytes}.

    Lock pattern copied from the health section (__init__.py:97-109): memo
    CHECK under the lock, the (possibly slow) recall_fn call OUTSIDE it, and a
    setdefault write so racing renders for one session return identical bytes
    (first writer wins). LRU-bounded at MEMO_MAX_SESSIONS.
    """

    def __init__(self, max_sessions=MEMO_MAX_SESSIONS):
        self._store = OrderedDict()
        self._last = OrderedDict()
        self._lock = threading.Lock()
        self._max = max_sessions

    @staticmethod
    def _session_id(session_info):
        # The host freezes session info into types.MappingProxyType (NOT a
        # dict) before calling a section callable — accept any Mapping
        # (Opus impl-review r2, B1: a dict check silently disabled the whole
        # feature in production).
        if not isinstance(session_info, Mapping):
            return ""
        sid = session_info.get("session_id")
        return sid if isinstance(sid, str) else ""

    def _remember(self, sid, block):
        with self._lock:
            self._last[sid] = block
            self._last.move_to_end(sid)
            while len(self._last) > self._max:
                self._last.popitem(last=False)

    def last_block(self, session_id):
        """Last block render_for returned for this id in THIS process
        (memoized or not); None if never rendered here. The live hook reads
        bootstrap fact ids from it (live spec, "Ledger")."""
        with self._lock:
            return self._last.get(session_id)

    def render_for(self, session_info, recall_fn):
        """Return the block for this session, calling recall_fn on a miss.

        Empty/absent session_id -> "" with NO memo write and NO recall_fn call
        (session_info builds ids via `str(getattr(agent, k, None) or "")` — a
        blank id must never become a shared memo key).

        recall_fn contract: fn(session_info) -> (block_str, memoize: bool).
        When memoize is False the result is returned but not stored, so the
        next render retries (timeout/exit/spawn/probe-timeout classes).
        A raising recall_fn fails open: "" and no memo write.
        """
        sid = self._session_id(session_info)
        if not sid:
            return ""
        with self._lock:
            cached = self._store.get(sid)
            if isinstance(cached, str):
                self._store.move_to_end(sid)  # LRU touch, same lock (r2 m1)
        if isinstance(cached, str):
            self._remember(sid, cached)
            return cached
        try:
            block, memoize = recall_fn(session_info)
        except Exception:
            # Fails open with NO memo write to _store (docstring contract): a
            # raising recall_fn is an unknown state, so the next render
            # retries. _remember() below only refreshes the _last map, never
            # the memo.
            logger.debug("wisdom: recall_fn failed for session %s", sid, exc_info=True)
            self._remember(sid, "")
            return ""
        if not isinstance(block, str):
            block = ""
        if memoize:
            with self._lock:
                # A concurrent first render may have memoized first: return
                # the winner, so every caller and bootstrap_block agree. A
                # non-str (corrupt) slot is no winner: it is replaced.
                winner = self._store.get(sid)
                if isinstance(winner, str):
                    block = winner
                else:
                    self._store[sid] = block
                self._store.move_to_end(sid)
                while len(self._store) > self._max:
                    self._store.popitem(last=False)
        self._remember(sid, block)
        return block


_MODULE_MEMO = WisdomMemo()


def bootstrap_block(session_id):
    """The bootstrap block this process last rendered for session_id, or None."""
    return _MODULE_MEMO.last_block(session_id)


# ---------------------------------------------------------------------------
# orchestrator (SOLE owner of the failure-class -> memoize mapping)
# ---------------------------------------------------------------------------


def _render_wisdom(session_info):
    """Render the wisdom block for a session. Never raises; "" on any failure.

    Failure-class mapping (every class logged at DEBUG, never INFO):
      discovery miss  -> "" memoized
      probe_timeout   -> "" NOT memoized (identity probe or brief-capability probe)
      not_started     -> "" NOT memoized (no step fit its budget)
      brief or recall timeout / exit -> "" NOT memoized (the accepted `ct`
                         path is kept, in the brief case too)
      spawn           -> "" NOT memoized + discovery cache invalidated
                         (also clears the brief-capability memo); a probe or
                         brief spawn failure counts, a vanished session
                         folder is classed "exit" instead
      parse error / zero hits -> "" / block, memoized
      success         -> block, memoized
    """
    sid = WisdomMemo._session_id(session_info)
    if not sid:
        logger.debug("wisdom: render session=%s memo=miss class=empty_id",
                     sid if sid else "<empty>")
        return ""
    # The memo owns the once-semantics: on a miss it calls the recall callable
    # exactly once and its setdefault guarantees racing renders for one
    # session get the SAME bytes (first writer wins). This function never does
    # its own memo lookup and never bypasses render_for.
    outcome = _RecallOutcome()
    block = _MODULE_MEMO.render_for(session_info, outcome.recall)
    logger.debug(
        "wisdom: render session=%s memo=%s class=%s",
        sid, outcome.memo_state(), outcome.failure_class or "ok",
    )
    return block


class _RecallOutcome:
    """Callable record of one discovery+recall attempt.

    recall(session_info) -> (block, memoize) per the WisdomMemo contract; the
    failure-class -> memoize mapping below is the SOLE such mapping (plan
    module contract). `called` distinguishes a real recall from a memo replay
    (M1: failure_class alone cannot — a successful recall leaves it None).
    """

    failure_class = None
    called = False

    def recall(self, _session_info):
        self.called = True
        path, dclass = discover_ct()
        if path is None:
            if dclass == "probe_timeout":
                # Not memoized: next render retries discovery. Note the search
                # stops here for THIS render — a slow impostor `ct` on PATH keeps
                # the block dark per-session until it times out faster or is
                # removed (r2 m3).
                self.failure_class = "probe_timeout"
                return "", False
            self.failure_class = "discovery_miss"
            return "", True  # memoized: deterministic miss for this machine
        cwd = _session_info.get("cwd") if isinstance(_session_info, Mapping) else None
        boot = fetch_bootstrap(path, cwd if isinstance(cwd, str) else "", deadline=None)
        rclass = boot.failure
        if rclass in ("not_started", "probe_timeout"):
            self.failure_class = rclass
            return "", False  # no hook limit makes these rare; retry next render
        if rclass in ("timeout", "exit", "spawn"):
            if rclass == "spawn":
                reset_discovery_cache()  # cached path is bad; re-discover next time
            self.failure_class = rclass
            return "", False  # timeout/exit/spawn: not memoized, retry next render
        if rclass == "parse_error":
            self.failure_class = "parse_error"
            return "", True  # memoized: a parse error is deterministic for these bytes
        if not boot.entries:
            self.failure_class = "zero_hits"
            return "", True  # memoized: zero hits for this brain are deterministic
        if boot.source == "brief":
            return render_block(boot.entries, boot.index, whole_only=True), True
        return render_block(boot.entries), True

    def memo_state(self):
        return "miss" if self.called else "hit"
