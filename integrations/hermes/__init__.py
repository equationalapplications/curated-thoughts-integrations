"""Curated Thoughts plugin for Hermes Agent.

Hermes discovers plugins in ~/.hermes/plugins/<name>/ and calls `register(ctx)`
at startup (and again on a forced reload). This module is that entry point.

What it wires up:

  * the five Curated Thoughts skills (usage / ops / sidecar / areas /
    executive), namespaced by
    Hermes as `curated-thoughts:<skill>`;
  * an `on_session_start` hook that refreshes a cached health snapshot;
  * a system-prompt section carrying that snapshot plus the tool-routing
    reminder, so the agent starts every session knowing whether Curated
    Thoughts memory is usable and how to reach for it;
  * a `pre_llm_call` hook that delivers wisdom facts relevant to the current
    user turn (ct_wisdom_live), and a `transform_tool_result` hook that keeps
    agent-initiated CT recall from repeating a fact already in context
    (ct_tool_dedup) — the Intuitive Wisdom live path;
  * the same `transform_tool_result` hook delivers one fact per model step
    during autonomous work, keyed to the file, command or search the agent
    is busy with (ct_wisdom_activity_delivery). No `pre_tool_call` hook: Hermes
    resolves approvals and blocks only after those callbacks return, so the
    query waits for a call Hermes let run;

The tool surface itself is NOT registered here — it is served by the
`curated-thoughts-mcp` sidecar over MCP, registered under `mcp_servers` in
~/.hermes/config.yaml by scripts/install.sh.

Fail-open by construction: every callback swallows its own exceptions. A
Curated Thoughts problem must degrade the session, never block it.
"""

from __future__ import annotations

import logging
import sys
import threading
from pathlib import Path

PLUGIN_ROOT = Path(__file__).resolve().parent
_SCRIPTS = PLUGIN_ROOT / "scripts"
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))

logger = logging.getLogger(__name__)

PLUGIN_NAME = "curated-thoughts"

SKILLS = (
    "curated-thoughts-usage",
    "curated-thoughts-ops",
    "curated-thoughts-sidecar",
    "curated-thoughts-areas",
    "curated-thoughts-executive",
)

# Cached snapshot, refreshed at session start so the system-prompt section
# does not re-run filesystem probes on every prompt assembly.
#
# Hermes can run several sessions in one process (the gateway does), so this
# module-level state is reachable from concurrent `on_session_start`
# callbacks. Reference assignment is atomic under the GIL, so a reader cannot
# observe a half-written value — but without a lock two sessions racing the
# lazy path both do the filesystem work, and the state is a latent trap the
# moment the cached content stops being machine-global. The lock costs
# nothing here and removes the hazard class rather than the symptom.
#
# What the snapshot holds is deliberately process-wide, not per-session: it
# describes the machine (sidecar present, brain reachable, vault resolvable),
# so sharing it across sessions is correct. If it ever gains session-scoped
# content, this cache must become session-keyed instead.
_cache_lock = threading.Lock()
_cached_section = None


def _compute_section():
    """Build the context block, importing lazily so an import error here can
    never take down plugin registration."""
    try:
        import ct_status

        return ct_status.context_section()
    except Exception:  # pragma: no cover - defensive
        logger.debug("curated-thoughts: status snapshot failed", exc_info=True)
        return None


def _on_session_start(**kwargs):
    """Refresh the cached health snapshot at session start.

    Hermes hook callbacks take **kwargs for forward compatibility and must not
    raise; exceptions are logged and skipped by the host, but we swallow them
    here too so nothing lands in the user's log for a purely advisory check.
    """
    global _cached_section
    try:
        section = _compute_section()
        with _cache_lock:
            _cached_section = section
    except Exception:  # pragma: no cover - defensive
        logger.debug("curated-thoughts: session-start hook failed", exc_info=True)


def _system_prompt_section(session_info=None):
    """Return the Curated Thoughts context block, computing it on first use.

    Hermes calls section callables with a read-only session-info mapping
    (see plugins.py::register_system_prompt_section), so the signature must
    accept it even though this machine-scoped section ignores its contents.
    """
    global _cached_section
    with _cache_lock:
        cached = _cached_section
    if cached is not None:
        return cached
    # Computed outside the lock: the probe touches the filesystem and must not
    # serialize prompt assembly across sessions. A concurrent caller may
    # duplicate the work once; both produce the same machine-scoped answer.
    section = _compute_section()
    with _cache_lock:
        if _cached_section is None:
            _cached_section = section
        return _cached_section or ""


def _wisdom_prompt_section(session_info=None):
    """Return the wisdom-layer block for this session, rendering on demand.

    Delegates to ct_wisdom (imported lazily like ct_status, so an import
    problem there can never take down plugin registration). Session-scoped
    state lives entirely in ct_wisdom's module-level memo — this is per-session
    content, deliberately unlike the machine-scoped health snapshot above.

    Hermes calls section callables with a read-only session-info mapping
    (see plugins.py::register_system_prompt_section); the wisdom render is
    fail-open and never raises: any problem degrades to an empty section.
    """
    try:
        import ct_wisdom

        return ct_wisdom._render_wisdom(session_info)
    except Exception:  # pragma: no cover - defensive
        logger.debug("curated-thoughts: wisdom render failed", exc_info=True)
        return ""


def _pre_llm_call(**kwargs):
    """Relevance-timed wisdom for this user turn (ct_wisdom_live, imported
    lazily so an import problem can never take down registration)."""
    try:
        import ct_wisdom_live

        return ct_wisdom_live.on_pre_llm_call(**kwargs)
    except Exception:  # pragma: no cover - defensive
        logger.debug("curated-thoughts: live wisdom hook failed", exc_info=True)
        return None


def _transform_tool_result(**kwargs):
    """Stub CT recall entries already in context (ct_tool_dedup); for any
    other tool, deliver the step's activity fact (ct_wisdom_activity_delivery). One
    callback, because Hermes keeps only the first string a plugin returns."""
    try:
        import ct_tool_dedup

        deduped = ct_tool_dedup.on_transform_tool_result(**kwargs)
        if deduped is not None:
            return deduped
    except Exception:  # pragma: no cover - defensive
        logger.debug("curated-thoughts: tool dedup hook failed", exc_info=True)
    try:
        import ct_wisdom_activity_delivery

        return ct_wisdom_activity_delivery.on_transform_tool_result(**kwargs)
    except Exception:  # pragma: no cover - defensive
        logger.debug("curated-thoughts: activity transform failed", exc_info=True)
        return None


def _disk_plugin_version():
    """`version:` scalar from plugin.yaml, read fresh (never a module constant)."""
    try:
        for line in (PLUGIN_ROOT / "plugin.yaml").read_text(encoding="utf-8").splitlines():
            if line.startswith("version:"):
                v = line.split(":", 1)[1].strip()  # mirrors ct_doctor._yaml_scalar
                if len(v) >= 2 and v[0] == v[-1] and v[0] in "'\"":
                    v = v[1:-1]
                return v or None
    except OSError:
        pass
    return None


def register(ctx):
    """Hermes plugin entry point. Called at load; a force reload re-runs it."""
    registered = []
    plugin_name = getattr(getattr(ctx, "manifest", None), "name", PLUGIN_NAME)
    for skill in SKILLS:
        skill_md = PLUGIN_ROOT / "skills" / skill / "SKILL.md"
        if not skill_md.is_file():
            logger.warning("curated-thoughts: skill file missing: %s", skill_md)
            continue
        try:
            # register_skill requires a Path (it calls path.exists()); the
            # skills/ SKILL.md paths are built as Paths above — pass as-is.
            ctx.register_skill(skill, skill_md)
            registered.append(f"{plugin_name}:{skill}")
        except Exception:  # pragma: no cover - host API variance
            logger.warning("curated-thoughts: could not register skill %s", skill, exc_info=True)

    try:
        ctx.register_hook("on_session_start", _on_session_start)
    except Exception:  # pragma: no cover - host API variance
        logger.warning("curated-thoughts: could not register session-start hook", exc_info=True)

    for hook_name, callback in (
        ("pre_llm_call", _pre_llm_call),
        ("transform_tool_result", _transform_tool_result),
    ):
        try:
            ctx.register_hook(hook_name, callback)
        except Exception:  # pragma: no cover - host API variance
            logger.warning(
                "curated-thoughts: could not register %s hook", hook_name, exc_info=True
            )

    # Optional on some Hermes versions; the plugin is still useful without it.
    register_section = getattr(ctx, "register_system_prompt_section", None)
    if callable(register_section):
        try:
            register_section("curated-thoughts", _system_prompt_section)
        except Exception:  # pragma: no cover - host API variance
            logger.warning(
                "curated-thoughts: could not register system prompt section", exc_info=True
            )
        try:
            register_section(
                "curated-thoughts-wisdom", _wisdom_prompt_section, max_chars=2500
            )
        except Exception:  # pragma: no cover - host API variance
            logger.warning(
                "curated-thoughts: could not register wisdom section", exc_info=True
            )

    # Registration evidence (spec: upgrade-liveness). Fail-safe by contract.
    try:
        import ct_registry_evidence

        version = getattr(getattr(ctx, "manifest", None), "version", None)
        if version is None:  # no loader manifest: read plugin.yaml fresh from disk
            version = _disk_plugin_version()
        ct_registry_evidence.record(
            plugin_path=PLUGIN_ROOT,
            plugin_name=plugin_name,
            version=version,
            skills=registered,
        )
    except Exception:  # pragma: no cover - fail-safe by contract
        logger.warning("curated-thoughts: registration evidence failed", exc_info=True)
