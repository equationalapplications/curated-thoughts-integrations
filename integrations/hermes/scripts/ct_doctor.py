#!/usr/bin/env python3
# >>> harness-specific: module-docstring
"""ct_doctor.py — install/health doctor for the Curated Thoughts Hermes plugin.

Part of curated-thoughts-integrations (MIT). Python 3 standard library only.
Read-only diagnostic: it NEVER writes to the vault, the brain, or any config
file. Each check resolves to PASS / WARN / FAIL with a specific, actionable
fix hint.

Usage:
    ct_doctor.py check           Run all checks against the live system.
    ct_doctor.py check --json    Same, machine-readable output.
    ct_doctor.py --self-test     Run the embedded mock-sidecar test suite
                                 (no live sidecar or brain needed).

Exit codes: 0 = all PASS, 1 = any FAIL, 2 = no FAIL but at least one WARN.

Shared script: integrations/claude-code/scripts/ct_doctor.py carries the
same code outside the `harness-specific` marker regions (this docstring, the
harness config block, and check 7 — registration). Change both copies
together; tests/tools/test_shared_script_parity.py fails on any drift.

Spec: docs/spec-hermes-plugin-v0.md §5. Tier matrix: shared/compat.yaml.
Environment contract and platform discovery: scripts/ct_env.py.
Import pre-flight (curated-thoughts PR #188): scripts/ct_preflight.py.
"""
# <<< harness-specific: module-docstring

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
# >>> harness-specific: registry-liveness-import
import ast
import time
# <<< harness-specific: registry-liveness-import
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import ct_env  # noqa: E402
import ct_preflight  # noqa: E402

SIDECAR_NAME = ct_env.SIDECAR_NAME

# >>> harness-specific: harness-config
HARNESS_LABEL = "Hermes"
# Native placeholder form this harness's config accepts (used in the
# config-credentials remediation hint).
_CREDENTIAL_PLACEHOLDER = "${VAR}"

# Where the Hermes plugin registers the MCP server.
# Ambient env enters here ONCE, at import, and that is deliberate (issue #29
# review, GLM 2026-10-06): the Hermes config is a property of the HOST Hermes
# installation, not of the brain/sidecar environment being probed — a caller
# passing env= to run_checks is asking about a different brain/env view, not
# about a different Hermes install. check_hermes_registration therefore reads
# ambient by design; every other check resolves through _merged_env.
HERMES_CONFIG = Path(
    os.environ.get("HERMES_CONFIG", str(Path.home() / ".hermes" / "config.yaml"))
)
MCP_SERVER_KEY = "curated-thoughts"
PLUGIN_NAME = "curated-thoughts"


def _plugin_version(manifest=None):
    """Plugin release version, read from ../plugin.yaml at call time.

    Keeps the MCP clientInfo from drifting from the shipped version (it
    historically lagged as a literal): the manifest is the source of truth.
    """
    manifest = manifest or (Path(__file__).resolve().parent.parent / "plugin.yaml")
    try:
        for line in manifest.read_text(encoding="utf-8").splitlines():
            if line.startswith("version:"):
                value = line.split(":", 1)[1].strip()
                if value:
                    return value
                break
    except OSError:
        pass
    return "0.0.0-unknown"
# <<< harness-specific: harness-config


# Embedding backends: cloud keys OR a local Ollama. WARN-only check.
EMBED_ENV_KEYS = (
    "CT_EMBED_API_KEY",
    # The external-embedder contract (ct_env.external_embed_key_var):
    # EMBED_API_KEY first, then the provider default.
    ct_env.ENV_EMBED_API_KEY,
    ct_env.ENV_OPENROUTER_API_KEY,
    "OPENAI_API_KEY",
    "ANTHROPIC_API_KEY",
    "VOYAGE_API_KEY",
    "GEMINI_API_KEY",
)
# Default Ollama endpoint used when the (merged) environment does not name
# one. A constant, not an os.environ read: ambient env must only enter
# through _merged_env (issue #29).
OLLAMA_DEFAULT_HOST = "http://127.0.0.1:11434"

# MCP handshake timeout (seconds) — the sidecar must never hang the doctor.
MCP_TIMEOUT = 10.0

# Tier matrix. shared/compat.yaml is the source of truth; _compat_generated.py
# is compiled from it by `tools/ct_ci.py generate` and verified current in CI,
# so these values cannot drift from the matrix (spec §3.1, §5.3).
import _compat_generated  # noqa: E402

COMPAT_TIERS = _compat_generated.TIERS
FULL_TIER_TOOLS = _compat_generated.FULL_TIER_TOOLS
READ_TIER_TOOLS = _compat_generated.READ_TIER_TOOLS
EVIDENCE_TABLE = _compat_generated.EVIDENCE_TABLE
ENGINE_PINNED_VERSION = _compat_generated.ENGINE_PINNED_VERSION

PASS, WARN, FAIL = "PASS", "WARN", "FAIL"


class CheckResult:
    __slots__ = ("name", "status", "detail", "hint")

    def __init__(self, name, status, detail, hint=""):
        self.name = name
        self.status = status
        self.detail = detail
        self.hint = hint

    def as_dict(self):
        return {
            "name": self.name,
            "status": self.status,
            "detail": self.detail,
            "hint": self.hint,
        }


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------

def _parse_version(text):
    """Extract a leading dotted version like '2.4.3' from free text."""
    m = re.search(r"\b(\d+)\.(\d+)(?:\.(\d+))?\b", text or "")
    if not m:
        return None
    return (int(m.group(1)), int(m.group(2)), int(m.group(3) or 0))


def _tier_for(version):
    """Return the compat tier tuple for a sidecar version triple, or None."""
    v = version[:2]
    for name, lo, hi, tools, wp in COMPAT_TIERS:
        if v >= lo and (hi is None or v < hi):
            return (name, lo, hi, tools, wp)
    return None


def _tier_for_tool_count(count):
    """Tier implied by an observed tool count — the authoritative signal.

    The sidecar exposes no --version flag, and MCP serverInfo reports the rmcp
    framework version rather than the Curated Thoughts release. Tool count is
    what actually determines the capability surface, so it drives tiering and
    the version check is corroborating metadata only.
    """
    if count >= FULL_TIER_TOOLS:
        return "v2.5-full"
    if count >= READ_TIER_TOOLS:
        return "v2.4-read"
    return None


def _read_text_file(path, limit: int | None = 256 * 1024):
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            # Read at most `limit` characters — read_text() loaded the whole
            # file before slicing, so the limit bounded nothing (CodeRabbit
            # review r4 follow-up). A file over the limit truncates
            # mid-content; JSON consumers then surface it as unreadable,
            # while text-YAML consumers scan only the truncated prefix
            # (comment accuracy: T4 3-3 review cycle 1, MINOR 7).
            return fh.read(limit)
    except OSError:
        return None


# --------------------------------------------------------------------------
# checks
# --------------------------------------------------------------------------

def find_sidecar(env=None):
    """Locate the sidecar. Returns (path|None, resolved|None, source).

    `env` (a mapping) is merged over `os.environ` before discovery — the same
    view the spawn sees. Issue #14:
    run_checks accepted an `env` (tests pass a PATH pointing at a mock
    sidecar) but discovered from the ambient os.environ — so on machines
    with a real installed sidecar, the real binary was spawned against the
    test fixture brain.
    """
    return ct_env.find_sidecar(env=_merged_env(env))


def _merged_env(env=None):
    """Ambient os.environ with `env` overlaid — the spawn-time view.

    Thin delegate to ct_env.merged_env, which owns the None / "" / missing
    contract (issue #32). Kept as a doctor-local seam: tests patch it to pin
    that each check resolves through the merged view.
    """
    return ct_env.merged_env(env)


def check_sidecar_binary(found=None, gated=False):
    """(1) sidecar binary present (PATH, then platform install locations).

    `gated` (issue #28): discovery resolved the sidecar from the ambient
    install locations even though the caller's env overrode PATH — the
    override failed to resolve. WARN (not PASS) so the anomaly is visible;
    run_checks also refuses to spawn under that combination.
    """
    path, _resolved, source = found if found else find_sidecar()
    if path:
        if gated and source == ct_env.SOURCE_BUNDLED:
            return CheckResult(
                "sidecar-binary",
                WARN,
                f"found {SIDECAR_NAME} at {path} (via {source})",
                "The env you passed overrides PATH but that override did not "
                f"contain {SIDECAR_NAME}; discovery fell back to the ambient "
                "install locations. If this is a test or wrapper that meant "
                "to control which binary runs, fix the override instead of "
                "relying on the fallback.",
            )
        return CheckResult(
            "sidecar-binary",
            PASS,
            f"found {SIDECAR_NAME} at {path} (via {source})",
        )
    searched = ", ".join(str(p) for p in ct_env.sidecar_candidates())
    return CheckResult(
        "sidecar-binary",
        FAIL,
        f"{SIDECAR_NAME} not found on PATH or in any known install location",
        "Install Curated Thoughts from the project's releases page for your "
        "platform, or add the sidecar's directory to PATH. Searched: "
        f"{searched}",
    )


def check_sidecar_identity(path, resolved):
    """(2) sidecar identity — warn if a source-checkout build shadows the
    installed one. Two servers on one brain is a bug; disambiguate by path.

    Must never spawn the sidecar (path inspection only): the issue #28 gate
    in run_checks relies on a gated run executing NO binary at all.
    """
    if not path:
        return CheckResult(
            "sidecar-identity",
            WARN,
            "skipped: no sidecar binary found",
            "Resolve check 1 first; identity cannot be verified without a "
            "binary.",
        )
    resolved = resolved or os.path.realpath(path)
    if ct_env.looks_like_dev_build(resolved):
        return CheckResult(
            "sidecar-identity",
            WARN,
            f"{path} resolves to a development build ({resolved})",
            f"'{path}' looks like a build output from a source checkout "
            "(a target/ or tools/ directory), not an installed Curated "
            "Thoughts. A same-named dev build shadowing the installed sidecar "
            "gives two servers on one brain. Remove the stray build, or "
            "reorder PATH so the installed sidecar wins.",
        )
    kind = ct_env.install_kind(resolved)
    return CheckResult(
        "sidecar-identity",
        PASS,
        f"{path} resolves to an installed sidecar ({resolved}, {kind})",
    )


def mcp_tools_list(path, timeout=MCP_TIMEOUT, env=None):
    """Speak minimal JSON-RPC over stdio: initialize → initialized → tools/list.

    Returns (tool_names|None, server_version|None, error|None).
    Never raises; every failure mode becomes (None, None, reason).
    """
    request = (
        json.dumps(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {},
                    # Derived from the plugin manifest (_plugin_version) so
                    # it cannot drift (GLM r1 review of PR #30).
                    "clientInfo": {"name": "ct_doctor", "version": _plugin_version()},
                },
            }
        )
        + "\n"
        + json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"})
        + "\n"
        + json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
        + "\n"
    )
    run_env = _merged_env(env)
    try:
        proc = subprocess.run(
            [path, "--mcp"],
            input=request,
            capture_output=True,
            text=True,
            timeout=timeout,
            env=run_env,
        )
    except FileNotFoundError:
        return None, None, "binary disappeared"
    except PermissionError:
        return None, None, "binary not executable"
    except subprocess.TimeoutExpired:
        return None, None, f"timed out after {timeout:g}s"
    except OSError as exc:
        return None, None, f"spawn failed: {exc}"

    server_version = None
    tool_names = None
    error = None
    for line in (proc.stdout or "").splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue  # skip non-JSON log noise on stdout
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            continue
        if msg.get("id") == 1 and "result" in msg:
            server_version = (msg["result"].get("serverInfo") or {}).get("version")
        elif msg.get("id") == 2:
            if "result" in msg:
                tool_names = [t.get("name", "?") for t in msg["result"].get("tools", [])]
            elif "error" in msg:
                error = "tools/list error: " + json.dumps(msg["error"])[:120]
    if tool_names is None and error is None:
        error = (
            "no tools/list response on stdout (stderr: "
            + (proc.stderr or "").strip().splitlines()[-1][:120]
            + ")"
            if (proc.stderr or "").strip()
            else "no tools/list response on stdout"
        )
    return tool_names, server_version, error


def check_sidecar_reachable(path, timeout=MCP_TIMEOUT, env=None, brain_paths=None):
    """(3) MCP tools/list reachable + tool count → tier classification."""
    return _probe_sidecar(path, timeout=timeout, env=env, brain_paths=brain_paths)[0]


def _probe_sidecar(path, timeout=MCP_TIMEOUT, env=None, brain_paths=None):
    """Probe the sidecar once. Returns (CheckResult, tool_count).

    The count is handed back structurally rather than scraped from the
    result's prose. The zero-tool and unreachable details carry no leading
    count, so a text scrape yields None exactly when the surface is most
    broken — and the version cross-check then silently skips the comparison
    that would have caught it.

    `tool_count` is None when no live surface was observed at all (no binary,
    or the handshake failed) and an integer — including 0 — when the sidecar
    answered. The distinction matters: 0 is a known-bad surface, not an
    unknown one.
    """
    if not path:
        return (
            CheckResult(
                "sidecar-mcp",
                FAIL,
                "skipped: no sidecar binary found",
                "Install Curated Thoughts so the MCP surface exists; without "
                "it the agent has no CT tools at all.",
            ),
            None,
        )
    tools, _server_version, error = mcp_tools_list(path, timeout=timeout, env=env)
    if tools is None:
        config_path = (brain_paths or ct_env.resolve_brain_paths(env=_merged_env(env))).config_path
        return (
            CheckResult(
                "sidecar-mcp",
                FAIL,
                f"{SIDECAR_NAME} --mcp did not answer tools/list: {error}",
                "If it timed out, an old sidecar process may be wedged: kill "
                f"all {SIDECAR_NAME} processes and retry; if spawn failed, "
                f"reinstall Curated Thoughts. Check {config_path} is valid "
                "JSON.",
            ),
            None,
        )
    count = len(tools)
    if count >= FULL_TIER_TOOLS:
        return (
            CheckResult(
                "sidecar-mcp",
                PASS,
                f"{count} tools listed (v2.5-full tier; write path active)",
            ),
            count,
        )
    if count >= READ_TIER_TOOLS:
        write_tools_present = "curated_add_wisdom" in tools
        extra = (
            "" if not write_tools_present else " (write tools present — unexpected at this count)"
        )
        return (
            CheckResult(
                "sidecar-mcp",
                WARN,
                f"{count} tools listed — v2.4-read tier; write path dormant{extra}",
                f"Only {count} tools exposed, so curated_add_wisdom and "
                "friends are absent and the write path is dormant. This "
                "matches the v2.4-read tier: upgrade Curated Thoughts to "
                f">=2.5 for the full {FULL_TIER_TOOLS}-tool surface. "
                "Read-only routing still works.",
            ),
            count,
        )
    if count == 0:
        return (
            CheckResult(
                "sidecar-mcp",
                FAIL,
                "sidecar answered tools/list with 0 tools — broken install",
                "The MCP handshake succeeded but the sidecar exposed no tools "
                "at all. This is a broken install, not an older tier: "
                "reinstall Curated Thoughts and re-run ct_doctor.",
            ),
            count,
        )
    return (
        CheckResult(
            "sidecar-mcp",
            WARN,
            f"{count} tools listed — below every known tier",
            f"Only {count} tools, fewer than even the v2.4-read tier "
            f"({READ_TIER_TOOLS}). The sidecar may be partially broken: "
            "reinstall Curated Thoughts and compare its version with "
            "shared/compat.yaml.",
        ),
        count,
    )


def check_brain_dir(brain_paths=None, env=None):
    """(4) brain directory exists and is readable.

    This is the directory holding brain.db and config.json — resolved exactly
    as Curated Thoughts resolves it (CURATED_BRAIN_DIR, default ~/.brain).
    It is NOT the vault; see check_vault.

    `env` (a mapping) is merged over os.environ for the CURATED_BRAIN_DIR note
    in the detail message — issue #29: `brain_paths` may come from a caller's
    merged env view while the message quoted ambient os.environ, so the
    message could name a different directory than the one checked.
    """
    merged = _merged_env(env)
    paths = brain_paths or ct_env.resolve_brain_paths(env=merged)
    brain = paths.brain_dir
    env_note = merged.get(ct_env.ENV_BRAIN_DIR) or "<unset, default ~/.brain>"
    if not brain.exists():
        return CheckResult(
            "brain-dir",
            FAIL,
            f"brain directory {brain} does not exist "
            f"({ct_env.ENV_BRAIN_DIR}={env_note})",
            f"Point {ct_env.ENV_BRAIN_DIR} at the real brain directory, or run "
            "the Curated Thoughts app once to initialize it. When importing a "
            "brain from another machine, set "
            f"{ct_env.ENV_BRAIN_DIR} to the imported directory.",
        )
    if not brain.is_dir():
        return CheckResult(
            "brain-dir",
            FAIL,
            f"brain path {brain} exists but is not a directory",
            f"Move or remove the file at {brain}; the sidecar expects a "
            "directory containing brain.db and config.json.",
        )
    if not os.access(brain, os.R_OK | os.X_OK):
        return CheckResult(
            "brain-dir",
            FAIL,
            f"brain directory {brain} is not readable by this user",
            f"Fix permissions: chmod u+rx {brain} (check ownership with ls -ld).",
        )
    missing = [n for n, p in (("brain.db", paths.db_path), ("config.json", paths.config_path))
               if not p.exists()]
    if missing:
        return CheckResult(
            "brain-dir",
            WARN,
            f"brain directory {brain} exists but is missing {', '.join(missing)}",
            "Run the Curated Thoughts app once to initialize the brain, or "
            "run `curated-thoughts --onboard` to create config.json. An "
            "imported brain must carry brain.db and config.json together.",
        )
    return CheckResult(
        "brain-dir",
        PASS,
        f"brain at {brain} (db + config present)",
    )


def check_vault(brain_paths=None, env=None):
    """(5) the vault the brain actually points at.

    The vault is the documents tree, and its path lives in config.json under
    `vault_path` — it is machine-specific, so it is the first thing that
    breaks when a brain is imported from another machine.

    `env` (a mapping) is merged over os.environ for the brain-path fallback —
    issue #29 (GLM r1): the last env-reading check without a merged view.
    """
    merged = _merged_env(env)
    paths = brain_paths or ct_env.resolve_brain_paths(env=merged)
    config, err = ct_env.read_brain_config(paths.config_path)
    if config is None:
        return CheckResult(
            "vault",
            FAIL,
            f"cannot read vault_path: {paths.config_path} {err}",
            "Run `curated-thoughts --onboard` to create a valid config.json, "
            "or repair it by hand. `curated-thoughts --doctor` reports the "
            "config problem in more detail.",
        )
    vault, verr = ct_env.resolve_vault_path(config)
    if vault is None:
        return CheckResult(
            "vault",
            FAIL,
            f"{verr} ({paths.config_path})",
            "Set vault_path in config.json to the documents directory this "
            "brain indexes, or run `curated-thoughts --onboard --vault <dir>`.",
        )
    if not vault.exists():
        return CheckResult(
            "vault",
            FAIL,
            f"vault {vault} (from {paths.config_path}) does not exist",
            "This is the usual symptom of a brain imported from another "
            "machine: vault_path is an absolute path that only existed on the "
            "source machine. Re-point it at this machine's documents "
            "directory (`curated-thoughts --onboard --vault <dir>`).",
        )
    if not vault.is_dir():
        return CheckResult(
            "vault",
            FAIL,
            f"vault path {vault} exists but is not a directory",
            f"vault_path in {paths.config_path} must name a directory.",
        )
    if not os.access(vault, os.R_OK | os.X_OK):
        return CheckResult(
            "vault",
            FAIL,
            f"vault {vault} is not readable by this user",
            f"Fix permissions: chmod u+rx {vault}.",
        )
    return CheckResult("vault", PASS, f"vault at {vault} exists and is readable")


def check_embedding(brain_paths=None, env=None):
    """(6) embedding backend hint — the brain's embed_profile config, env
    keys present, or Ollama reachable. WARN-only: a missing embedder
    degrades semantic search, but nothing in the install is broken.

    `env` (a mapping) is merged over os.environ — issue #29: a caller passing
    a full env dict (e.g. the spawn-time view) gets the embedding verdict for
    THAT view, not for ambient os.environ.
    """
    merged = _merged_env(env)
    paths = brain_paths or ct_env.resolve_brain_paths(env=merged)
    config, _cfg_err = ct_env.read_brain_config(paths.config_path)
    profile = (config or {}).get("embed_profile")
    if isinstance(profile, dict) and ct_env.embed_profile_kind(config) == "external":
        target = _external_target(profile)
        if target is None:
            # The user chose an external embedder and CT cannot use it as
            # written; say so instead of falling through to a verdict about
            # some other backend. Fixed text only: no profile value is echoed.
            return CheckResult(
                "embedding-backend",
                WARN,
                f"the external embed_profile in {paths.config_path} is not "
                "usable as written",
                "CT needs `model` to be a non-empty name; `base_url`, when "
                "set, to be an absolute http(s) URL with no trailing "
                "whitespace; and `api_key`, when set, to be the key itself, "
                "not a ${VAR} reference (CT does not expand it). Prefer "
                "leaving `api_key` out and setting EMBED_API_KEY in the "
                "environment.",
            )
        key = profile.get("api_key")
        if isinstance(key, str) and key.strip():
            model, host = target
            return CheckResult(
                "embedding-backend",
                PASS,
                f"external embedder configured: {model} @ {host}",
            )
    present = [k for k in EMBED_ENV_KEYS if merged.get(k)]
    if present:
        return CheckResult(
            "embedding-backend",
            PASS,
            f"embedding API key present via {present[0]}",
        )
    # GLM r1 (PR #30): a whitespace-only OLLAMA_HOST (e.g. " ") is truthy, so
    # it counts as "set" and the probe WARNs naming that garbage netloc —
    # accepted degradation; only empty string is the documented suppression.
    host = merged.get("OLLAMA_HOST") or OLLAMA_DEFAULT_HOST
    try:
        from urllib.parse import urlparse
        from urllib.request import urlopen

        parsed = urlparse(host if "//" in host else "http://" + host)
        url = f"{parsed.scheme or 'http'}://{parsed.netloc}/api/version"
        with urlopen(url, timeout=2.0) as resp:  # nosec - local service probe
            resp.read(256)
        return CheckResult(
            "embedding-backend",
            PASS,
            f"local Ollama reachable at {parsed.netloc}",
        )
    except Exception:
        return CheckResult(
            "embedding-backend",
            WARN,
            f"no embedding API key in env and Ollama not reachable at {host}",
            "Semantic search needs an embedding backend, and CT has no "
            "built-in fallback: the default local embed_profile embeds "
            "through Ollama. Configure an external embedder "
            '(embed_profile.type "external" with model and base_url in '
            f"{paths.config_path}) with its key in EMBED_API_KEY, or start "
            "Ollama (systemctl --user start ollama, or set OLLAMA_HOST).",
        )


# A ${NAME} / $NAME placeholder: CT sends api_key verbatim, never expanded.
_KEY_REF = re.compile(r"^\$(?:\{[^}]*\}|[A-Za-z_][A-Za-z0-9_]*)$")


def _external_target(profile):
    """(model, host) of an external embed_profile CT can load and call, else
    None. Mirrors CT's ExternalEmbedProfile: `model` has no serde default
    (and an empty one, or one with control characters, names no model);
    `api_key` is Option<String> and is sent verbatim; `base_url` defaults to
    OpenRouter only when absent — present, it must be a string CT's HTTP
    client accepts."""
    model = profile.get("model")
    if not (isinstance(model, str) and model.strip()) or _has_control(model):
        return None
    key = profile.get("api_key")
    if key is not None and not (isinstance(key, str) and not _KEY_REF.match(key.strip())):
        return None
    base = profile.get("base_url", ct_env.DEFAULT_EXTERNAL_BASE_URL)
    host = _host_of(base) if isinstance(base, str) else None
    return (model.strip(), host) if host else None


def _has_control(text):
    return any(ord(c) < 0x20 or ord(c) == 0x7F for c in text)


# WHATWG forbidden domain code points (what CT's URL parser rejects in a
# host), minus ':' and the brackets, which only appear in IPv6 literals.
_FORBIDDEN_HOST_CHARS = frozenset(' #/<>?@\\^|%"`{}')


def _host_of(base_url):
    """Credential-free host[:port] of an absolute http(s) base_url, or None
    when CT could not call it or the boundary of a credential is unclear —
    so the raw text never reaches doctor output. Conservative where Python's
    urlparse and CT's WHATWG parser differ: such a value gets None."""
    import ipaddress
    from urllib.parse import urlparse
    # CT formats "{base_url}/v1/embeddings" before parsing, so trailing
    # whitespace lands inside the URL; leading whitespace is stripped.
    if base_url != base_url.rstrip() or _has_control(base_url.strip()):
        return None
    # CT appends "/v1/embeddings" to the raw base_url, so a query or fragment
    # would absorb that path and send CT to the wrong endpoint.
    if "?" in base_url or "#" in base_url:
        return None
    try:
        parsed = urlparse(base_url.strip())
        hostname = parsed.hostname
        if parsed.scheme.lower() not in ("http", "https") or not hostname:
            return None
        parsed.port  # raises ValueError on a non-numeric or out-of-range port
        if "[" in parsed.netloc:
            ipaddress.IPv6Address(hostname)  # ValueError when malformed
        elif ":" in hostname or _FORBIDDEN_HOST_CHARS.intersection(hostname):
            return None
    except ValueError:
        return None
    # An '@' the parser left outside the authority means the userinfo
    # boundary is ambiguous ("https://user:12345/rest@host" parses as host
    # "user", port 12345): what precedes it may be a credential.
    # A backslash is '/' to CT's (WHATWG) URL parser but not to urlparse, so
    # the two would disagree on where the authority ends.
    if "\\" in base_url or any(
        "@" in part for part in (parsed.path, parsed.params, parsed.query, parsed.fragment)
    ):
        return None
    # authority = [userinfo@]host[:port]; drop userinfo (even when the
    # credential itself contains '@') and keep host[:port].
    return parsed.netloc.rpartition("@")[2]


def _is_set(env, name):
    value = env.get(name)
    return isinstance(value, str) and bool(value.strip())


_ENV_REF = re.compile(r"^\$\{(?:env[.:])?\s*([A-Za-z_][A-Za-z0-9_]*)\s*(?::-([^}]*))?\}$")


def _path_forward_ok(need, forwarded):
    """True when the entry forwards `need` (a brain location) to the same
    path this environment resolves: a reference to the same variable, or
    a literal equal to it. A differently-valued literal sends the sidecar
    to another brain."""
    value = forwarded.get(need.name)
    if not isinstance(value, str):
        return False
    value = value.strip()
    ref = _ENV_REF.match(value)
    if ref:
        return ref.group(1) == need.name
    return os.path.normcase(os.path.normpath(value)) == os.path.normcase(
        os.path.normpath(need.value)
    )


def check_sidecar_env(brain_paths=None, env=None, cwd=None):
    """(6b) the sidecar's launch env carries what the brain needs.

    A host that filters its MCP children's environment drops the embedding
    key (and a non-default brain location) unless the MCP entry forwards it
    by name; recall and wisdom matching then degrade without an error. The
    host's routing comes from the harness-specific `_sidecar_env_route`,
    which returns the entry's env mapping (name -> configured text); `cwd`
    is the registration context, as for check 7. Read-only, and only
    variable NAMES (and brain paths, which are not secrets) are reported,
    never a key's value.
    """
    merged = _merged_env(env)
    paths = brain_paths or ct_env.resolve_brain_paths(env=merged)
    config, _err = ct_env.read_brain_config(paths.config_path)
    profile = ct_env.embed_profile_kind(config)
    needs = ct_env.sidecar_env_needs(config or {}, merged)
    if not needs:
        return CheckResult(
            "sidecar-env",
            PASS,
            f"the sidecar needs nothing from {HARNESS_LABEL}'s environment "
            f"beyond the defaults (embed_profile: {profile})",
        )
    refs = [n for n in needs if n.kind == ct_env.NEED_REF]
    route = _sidecar_env_route(cwd=cwd)
    if route is None:
        # The host hands its whole environment to the sidecar: the only
        # failure is a key missing from that environment altogether.
        unset = [n for n in refs if not any(_is_set(merged, a) for a in n.alternatives)]
        if unset:
            return CheckResult(
                "sidecar-env",
                WARN,
                f"{', '.join(n.name for n in unset)} not set in this "
                f"environment (embed_profile: {profile})",
                f"{HARNESS_LABEL} passes its own environment to the sidecar. "
                + " ".join(f"{n.name}: {n.reason}." for n in unset)
                + f" Set it in the environment {HARNESS_LABEL} starts from, "
                f"then restart {HARNESS_LABEL}.",
            )
        return CheckResult(
            "sidecar-env",
            PASS,
            f"{HARNESS_LABEL} passes its environment to the sidecar; "
            f"{', '.join(n.name for n in needs)} reach it",
        )
    forwarded, host_names, where = route
    if forwarded is None:
        return CheckResult(
            "sidecar-env",
            PASS,
            "skipped: no curated-thoughts MCP entry to inspect (see the "
            "registration check)",
        )
    missing = [n for n in needs if not any(a in forwarded for a in n.alternatives)]
    wrong_path = [
        n for n in needs
        if n.kind == ct_env.NEED_PATH and n not in missing
        and not _path_forward_ok(n, forwarded)
    ]
    if wrong_path:
        names = ", ".join(n.name for n in wrong_path)
        return CheckResult(
            "sidecar-env",
            WARN,
            f"the curated-thoughts entry in {where} sets {names} to a "
            "different brain location than this environment resolves",
            "The sidecar would open a different brain from the one the "
            "plugin's own calls use. "
            + _sidecar_env_fix(wrong_path),
        )
    if missing:
        return CheckResult(
            "sidecar-env",
            WARN,
            f"{HARNESS_LABEL} does not pass its environment to MCP servers, "
            f"and the curated-thoughts entry in {where} does not forward "
            f"{', '.join(n.name for n in missing)} (embed_profile: {profile})",
            " ".join(f"{n.name}: {n.reason}." for n in missing)
            + " "
            + _sidecar_env_fix(missing),
        )
    unresolved = [
        n for n in refs
        if not any(
            a in forwarded and (_is_set(merged, a) or a in host_names)
            for a in n.alternatives
        )
    ]
    if unresolved:
        names = ", ".join(n.name for n in unresolved)
        return CheckResult(
            "sidecar-env",
            WARN,
            f"{names} forwarded by name in {where}, but not set in this "
            f"environment or {HARNESS_LABEL}'s env file",
            f"An unset reference reaches the sidecar with no usable value "
            f"(empty, or the literal ${{NAME}} text sent as the key). Set "
            f"{names} where {HARNESS_LABEL} reads it (its launch environment "
            f"or env file), then restart {HARNESS_LABEL}.",
        )
    return CheckResult(
        "sidecar-env",
        PASS,
        f"{', '.join(n.name for n in needs)} forwarded to the sidecar via {where}",
    )


# The TypeScript ports mirror these constants and the rules below.
CREDENTIAL_SHAPES = (
    "sk-or-", "sk-", "sk-ant-", "ghp_", "gho_", "github_pat_", "glpat-",
    "xoxb-", "xoxp-", "xoxa-", "AKIA", "AIza", "hf_",
)
CREDENTIAL_WORDS = (
    "KEY", "TOKEN", "SECRET", "PASSWORD", "PASSWD", "CREDENTIAL", "AUTH",
    "BEARER", "PAT",
)
# Glued compounds the whole-word rule would otherwise miss (Opus delta
# review r2 MAJOR 1): the substring rule used to catch `apikey`,
# `authtoken`, `accesstoken` and friends; these explicit compound words
# keep that coverage. Arbitrary glued names outside this list remain an
# accepted gap, recorded in the spec.
CREDENTIAL_COMPOUND_WORDS = (
    "APIKEY", "AUTHTOKEN", "ACCESSTOKEN", "REFRESHTOKEN", "APPSECRET",
    "CLIENTSECRET",
)
BENIGN_VALUES = ("ollama", "none", "local", "true", "false", "unset")
_TOKEN_VALUE = re.compile(r"[A-Za-z0-9_.=-]{24,}")
_UUID_VALUE = re.compile(
    r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
)


_NAME_WORD_SPLIT = re.compile(r"[^A-Za-z0-9]+")
_CREDENTIAL_WORD_SET = set(CREDENTIAL_WORDS) | set(CREDENTIAL_COMPOUND_WORDS)


def _is_credential_name(name):
    """Whole-word match on the name's delimiter/camelCase words.

    Substring matching false-positives on DISPATCH (PAT), TOKENIZER,
    AUTHOR, MONKEY, HOTKEY, COMPAT and SPATIAL (Opus delta review r1,
    MAJOR 2, verified live); API_KEY, apiKey and AUTH_TOKEN still match.
    Glued compounds (apikey, authtoken, ...) are explicit compound words,
    not word-splits (Opus delta review r2, MAJOR 1).
    """
    spaced = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", name)
    words = {word.upper() for word in _NAME_WORD_SPLIT.split(spaced) if word}
    return bool(words & _CREDENTIAL_WORD_SET)


def _is_literal_credential(name, value):
    """True when `value`, configured under `name`, looks like a literal key."""
    value = value.strip()
    ref = _ENV_REF.match(value)
    if ref:
        # `${VAR}` and `${env:VAR}` are clean references. A
        # `${VAR:-default}` form is only as clean as its default text
        # (CodeRabbit review r3, MAJOR): the inner name and the default
        # text go through the same rules as a literal pair.
        default = ref.group(2)
        if not default:
            return False
        name, value = ref.group(1), default
    if (
        not value
        or value.lower() in BENIGN_VALUES
        or "://" in value
        or value.startswith(("/", "~"))
    ):
        return False
    return _credential_value_shape(name, value)


def _credential_value_shape(name, value):
    """Token-prefix or token-shaped value test; prefix needs no name.

    Known prefixes (sk-, ghp_, ...) qualify whatever the key is called,
    so block scalars can use this without a name filter (CodeRabbit
    review r4). The text-YAML ports call this for block-scalar bodies;
    claude-code keeps it for parity of the shared core.
    """
    if value.startswith(CREDENTIAL_SHAPES):
        return True
    return bool(
        _is_credential_name(name)
        and _TOKEN_VALUE.fullmatch(value)
        and re.search(r"[A-Za-z]", value)
        and re.search(r"[0-9]", value)
        and not _UUID_VALUE.fullmatch(value)
    )



def _text_overlaps_value(text, value):
    """True if any 4-character window of the value appears in text.

    Printing text next to a suspected secret would emit part of it
    (Opus delta review r3, MAJOR 1): even a partial name overlap leaks
    value windows, so anything that overlaps is withheld from output.
    A value shorter than 4 characters has no full window; substring
    matching is used instead.
    """
    low = value.lower()
    if len(low) < 4:
        return low in text.lower()
    return any(low[i : i + 4] in text.lower() for i in range(len(low) - 3))


def _overlaps_any(text, values):
    """True if text overlaps ANY detected credential value.

    Output fields are checked against every detected value, not just the
    entry's own: one entry's name can embed a window of another entry's
    secret (CodeRabbit review r4, MAJOR 1).
    """
    return any(_text_overlaps_value(text, value) for value in values)


def _credential_label(name, value, server, all_values):
    """Output label for one found entry that leaks no part of any value.

    The env name and the server key are withheld when either overlaps a
    4-character window of any detected value (Opus delta review r3,
    MAJOR 1; CodeRabbit review r4, MAJOR 1: all values, not just this
    entry's own).
    """
    if _overlaps_any(name, all_values):
        base = "credential-like env var (name withheld)"
    else:
        base = name
    if server and not _overlaps_any(server, all_values):
        return f"{base} (MCP server {server})"
    return base


def check_config_credentials(brain_paths=None, env=None, cwd=None):
    """No literal credential sits in the host config. WARN-only, read-only.

    Output names only the config path, server key and entry name: never any
    part of a value, nor its length. `brain_paths` and `env` are unused; they
    keep the common check signature. `cwd` narrows project-scope lookups
    (claude-code's projects[<cwd>] and .mcp.json); other ports ignore it.
    """
    segments = _config_credential_entries(cwd)
    readable = [where for where, entries in segments if entries is not None]
    # Two passes: collect every detected value first, then build output —
    # labels and paths are withheld on overlap with ANY detected value
    # (CodeRabbit review r4, MAJOR 1).
    all_values = []
    found_entries = {}
    for where, entries in segments:
        if entries is None:
            continue
        for server, name, value in entries:
            if _is_literal_credential(name, value):
                # The detected secret in a `${VAR:-default}` form is the
                # default text; withholding on the whole reference would
                # withhold names/paths on the variable name's windows
                # (T4 3-3 review cycle 1, MAJOR 1). `_ENV_REF` is the same
                # matcher `_is_literal_credential` classified the value
                # with, and a detected ref always has a default.
                ref = _ENV_REF.match(value.strip())
                all_values.append(
                    ref.group(2) if ref and ref.group(2) else value
                )
                found_entries.setdefault(where, []).append((server, name, value))
    found = []
    for where, group in found_entries.items():
        labels = []
        for server, name, value in group:
            label = _credential_label(name, value, server, all_values)
            if label not in labels:
                labels.append(label)
        shown = where
        if _overlaps_any(where, all_values):
            # The path is output too; withhold it when it overlaps a
            # window of any detected value (Opus delta review r3, MAJOR 1).
            shown = "<path withheld>"
        found.append(f"literal credential in {shown}: {', '.join(labels)}")
    unread = []
    for where, entries in segments:
        if entries is None:
            shown = "<path withheld>" if _overlaps_any(where, all_values) else where
            # Unread paths are output too; the same all-values withholding
            # applies (CodeRabbit review r4, MINOR).
            if shown not in unread:
                unread.append(shown)
    if not readable:
        return CheckResult(
            "config-credentials",
            PASS,
            f"skipped: no readable config at {segments[0][0]}",
        )
    detail = "; ".join(found)
    if not found:
        # Mention configs that exist but could not be parsed, so a broken
        # file is never reported as silently clean (Opus delta review r2,
        # MINOR 2) — on WARN as well as PASS (Opus delta review r3, MINOR 2).
        detail = "no literal credentials in " + "; ".join(readable)
    if unread:
        detail += " (could not read: " + ", ".join(unread) + ")"
    if not found:
        return CheckResult(
            "config-credentials",
            PASS,
            detail,
        )
    return CheckResult(
        "config-credentials",
        WARN,
        detail,
        f"Move each value to {HARNESS_LABEL}'s env file, reference it in the "
        f'config with the "{_CREDENTIAL_PLACEHOLDER}" placeholder form, and '
        "rotate the key, because it sat in plaintext.",
    )


# >>> harness-specific: registration-check
def _plugin_listed_under_enabled(text):
    """True if PLUGIN_NAME appears under `plugins.enabled` specifically.

    Scope-aware for the same reason install.sh is: an unscoped list-item scan
    also matches an entry under `plugins.disabled`, reporting a disabled
    plugin as enabled — the skills and session hook would stay dormant while
    the doctor said everything was wired up.
    """
    m = re.search(r"^plugins:\s*$", text, re.M)
    if not m:
        return False
    section = text[m.end():]
    nxt = re.search(r"^\S", section, re.M)  # next top-level key ends plugins
    if nxt:
        section = section[: nxt.start()]
    # Narrow again to the `enabled:` sub-block; any sibling key closes it.
    # [ \t]+ not \s+: \s matches newlines, so the captured "indent" would
    # include the preceding line break and never match a sibling key.
    e = re.search(r"^([ \t]+)enabled:[ \t]*$", section, re.M)
    if not e:
        return False
    indent = e.group(1)
    block = section[e.end():]
    sib = re.search(r"^" + re.escape(indent) + r"[A-Za-z_][A-Za-z0-9_-]*:", block, re.M)
    if sib:
        block = block[: sib.start()]
    return bool(
        re.search(
            r"^[ \t]+-[ \t]+" + re.escape(PLUGIN_NAME) + r"[ \t]*$", block, re.M
        )
    )


REGISTRY_HINT = (
    "run: hermes plugins disable curated-thoughts && hermes plugins enable "
    "curated-thoughts (the enable step reloads the running gateway), or "
    "restart the gateway: hermes gateway restart"
)


# --- gateway identity + registration evidence (spec: upgrade-liveness) -----
# UNITS: gateway.pid start_time and evidence pid_start are RAW CLOCK TICKS
# (/proc/<pid>/stat field 22). File mtimes and evidence ts are epoch seconds.
# Never compare the two directly; convert with _epoch_from.

def _resolved_home(home=None):
    base = Path(home) if home else Path(
        os.environ.get("HERMES_HOME") or (Path.home() / ".hermes")
    )
    try:
        return base.resolve()
    except OSError:
        return base


def _proc_start_ticks(pid):
    """/proc/<pid>/stat field 22 as int clock ticks; None if unavailable."""
    try:
        with open(f"/proc/{int(pid)}/stat", "rb") as f:
            return int(f.read().rsplit(b")", 1)[1].split()[19])
    except Exception:
        return None


def _gateway_record(home=None):
    """Live gateway.pid record (dict with pid/start_time) or None."""
    base = _resolved_home(home)
    try:
        rec = json.loads((base / "gateway.pid").read_text(encoding="utf-8"))
        pid = rec["pid"]
        if not isinstance(rec, dict) or isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
            return None
        if os.name == "nt":
            # os.kill(pid, 0) on Windows calls TerminateProcess and would
            # KILL the target. Windows is out of observable scope.
            return None
        hh = rec.get("hermes_home")
        if hh is not None and str(Path(hh).resolve()) != str(base.resolve()):
            return None
    except Exception:
        return None
    try:
        os.kill(pid, 0)
    except PermissionError:
        pass  # process exists, owned by someone else
    except Exception:
        return None
    if os.path.exists("/proc/self/stat"):
        ticks = _proc_start_ticks(pid)
        st = rec.get("start_time")
        if ticks is None:
            # alive pid, /proc/<pid>/stat unreadable: identity unverifiable
            return dict(rec, _identity_unverifiable=True)
        if isinstance(st, bool) or not isinstance(st, int):
            # alive pid, identity unverifiable: not "no gateway"
            return dict(rec, _identity_unverifiable=True)
        if ticks != st:
            return None
    return rec


def _epoch_from(btime, ticks, clk_tck=100):
    """Pure: epoch seconds of a process that started `ticks` after boot."""
    return btime + ticks / clk_tck


def _gateway_start_epoch(rec, home=None):
    """Gateway start as epoch seconds, or None (off-Linux / unreadable)."""
    try:
        ticks = int(rec["start_time"])
        btime = None
        with open("/proc/stat", encoding="ascii") as f:
            for line in f:
                if line.startswith("btime "):
                    btime = int(line.split()[1])
                    break
        if btime is None:
            return None
        clk = os.sysconf("SC_CLK_TCK")
        return _epoch_from(btime, ticks, clk)
    except Exception:
        return None


def _ps_start_epoch(pid):
    """Process start via `ps -o lstart=` as epoch seconds, or None."""
    try:
        out = subprocess.run(
            ["ps", "-p", str(int(pid)), "-o", "lstart="],
            capture_output=True, text=True, timeout=5,
            env={
                "LC_ALL": "C", "PATH": os.environ.get("PATH", ""),
                # keep TZ so ps and time.mktime agree on the zone; omit when
                # unset (TZ="" would mean UTC to ps but system-local to mktime)
                **({"TZ": os.environ["TZ"]} if "TZ" in os.environ else {}),
            },
        )
        if out.returncode != 0:
            return None
        st = time.strptime(out.stdout.strip(), "%a %b %d %H:%M:%S %Y")
        # tm_isdst=-1 lets libc resolve DST for the local wall time. Residual:
        # the repeated fall-back hour stays ambiguous (non-Linux path only).
        st = time.struct_time(st[:8] + (-1,))
        return time.mktime(st)
    except Exception:
        return None


def _latest_evidence(home=None, plugin_path=None, record=None, linux=None):
    """Latest registration-evidence record from the live gateway process.

    `record` is an already-loaded gateway record (avoids a second read).
    """
    base = _resolved_home(home)
    rec = record if record is not None else _gateway_record(base)
    if rec is None:
        return None
    plugin = str(
        Path(plugin_path).resolve() if plugin_path
        else Path(__file__).resolve().parent.parent
    )
    if linux is None:
        linux = os.path.exists("/proc/self/stat")
    path = base / "cache" / "ct-plugin-evidence" / "registrations.jsonl"
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return None
    for line in reversed(lines):
        try:
            r = json.loads(line)
        except ValueError:
            continue
        if not isinstance(r, dict):
            continue
        if r.get("home") != str(base) or r.get("plugin_path") != plugin:
            continue
        if r.get("pid") != rec["pid"]:
            continue
        ps = r.get("pid_start")
        if ps is None:
            if linux:
                continue
        elif ps != rec.get("start_time"):
            continue
        return r
    return None


def _load_bearing_mtime(plugin_dir):
    """Newest max(mtime, ctime) of files the gateway loads; skips __pycache__/
    and tests/. ctime cannot be backdated, so timestamp-preserving copies
    (tar x, rsync -a, cp -p) still register as fresh."""
    root = Path(plugin_dir)
    newest = 0.0

    def consider(f):
        nonlocal newest
        try:
            st = f.stat()
            newest = max(newest, st.st_mtime, st.st_ctime)
        except OSError:
            pass

    for name in ("plugin.yaml", "__init__.py"):
        consider(root / name)
    for sub, suffix in (("skills", ".md"), ("scripts", ".py"), ("hooks", None)):
        for dirpath, dirnames, filenames in os.walk(root / sub):
            dirnames[:] = [d for d in dirnames if d not in ("__pycache__", "tests")]
            for fn in filenames:
                if suffix is None or fn.endswith(suffix):
                    consider(Path(dirpath) / fn)
    return newest


def _shipped_skills(root):
    """Skill names from the SKILLS tuple literal in __init__.py, or None."""
    try:
        tree = ast.parse((root / "__init__.py").read_text(encoding="utf-8"))
        for node in tree.body:
            if (isinstance(node, ast.Assign)
                    and any(isinstance(t, ast.Name) and t.id == "SKILLS"
                            for t in node.targets)):
                val = ast.literal_eval(node.value)
                if (isinstance(val, (tuple, list))
                        and all(isinstance(x, str) for x in val)):
                    return list(val)
    except Exception:
        pass
    return None


def _on_disk_registry(plugin_dir):
    """(version, qualified skill set, degraded) the shipped files would register.

    Expected skills come from the SKILLS tuple (folders may linger after a
    removal). If it cannot be parsed, fall back to a folder scan and report
    degraded=True so rule-3 verdicts downgrade to WARN.
    """
    root = Path(plugin_dir)
    name, version = PLUGIN_NAME, None
    try:
        for line in (root / "plugin.yaml").read_text(encoding="utf-8").splitlines():
            if line.startswith("name:"):
                name = _yaml_scalar(line.split(":", 1)[1]) or name
            elif line.startswith("version:"):
                version = _yaml_scalar(line.split(":", 1)[1]) or None
    except OSError:
        pass
    listed = _shipped_skills(root)
    if listed is not None:
        return version, {f"{name}:{x}" for x in listed}, False
    skills = set()
    try:
        for d in (root / "skills").iterdir():
            if (d / "SKILL.md").is_file():
                skills.add(f"{name}:{d.name}")
    except OSError:
        pass
    return version, skills, True


def _disk_script_hashes(root):
    """Gateway-loaded script hashes on disk (one builder, shared with the writer)."""
    import ct_registry_evidence  # same-dir import (sys.path set at module top)
    return ct_registry_evidence.script_hashes(root, loaded_only=True)


RESTART_HINT = ("restart required: hermes gateway restart (script code changed; "
                "the disable->enable reload cannot refresh scripts)")


def _is_windows():
    return os.name == "nt"


def check_registry_liveness(env=None, plugin_dir=None, linux=None):
    """(11) the live gateway's skill registry covers the files on disk.

    Spec: upgrade-liveness, decision table rules 1-7 (+ non-Linux cap).
    `plugin_dir` defaults to the installed plugin; it is a test seam.
    `linux=None` auto-detects (/proc/self/stat); False forces the non-Linux
    branch (test seam).
    """
    nm = "registry-liveness"
    home = _resolved_home((env or {}).get("HERMES_HOME"))
    if plugin_dir:
        pdir = Path(plugin_dir)
    else:
        installed = home / "plugins" / PLUGIN_NAME
        pdir = installed if installed.is_dir() else Path(__file__).resolve().parents[1]
    if linux is None:
        linux = os.path.exists("/proc/self/stat")
    cfg_env = _merged_env(env)
    cfg_override = cfg_env.get("HERMES_CONFIG")
    cfg_path = Path(cfg_override) if cfg_override else home / "config.yaml"
    text = _read_text_file(cfg_path)
    enabled = text is not None and _plugin_listed_under_enabled(text)
    if _is_windows():
        if not enabled:
            return CheckResult(nm, PASS, "rule 6: registry observability is not "
                               "supported on this platform; plugin is not enabled")
        return CheckResult(nm, WARN, "rule 7: registry observability is not "
                           "supported on this platform", REGISTRY_HINT)
    gw = _gateway_record(home)
    if gw is None:
        return CheckResult(nm, PASS, "rule 1: no live gateway for this home — "
                           "nothing to go stale; a new gateway loads current files")
    if gw.get("_identity_unverifiable"):
        if not enabled:
            return CheckResult(nm, PASS, "rule 6: gateway identity unverifiable but "
                               "plugin is not enabled; the hermes-registration "
                               "check owns enablement")
        return CheckResult(nm, WARN, "rule 7: gateway identity unverifiable "
                           "(gateway.pid lacks a usable start_time): registry "
                           "unverifiable", REGISTRY_HINT)
    mtime = _load_bearing_mtime(pdir)
    ev = _latest_evidence(home, pdir, record=gw, linux=linux)
    if ev is not None:
        version, skills, degraded = _on_disk_registry(pdir)
        bad = []
        kinds = set()
        try:
            ts_ok = float(ev.get("ts")) >= mtime
        except (TypeError, ValueError):
            ts_ok = False
        if not ts_ok:
            bad.append("ts older than newest plugin file")
            kinds.add("ts")
        if version is None or ev.get("version") is None or ev.get("version") != version:
            bad.append(f"version {ev.get('version')!r} != on-disk {version!r}")
            kinds.add("other")
        ev_skills = ev.get("skills")
        if not isinstance(ev_skills, list) or set(ev_skills) != skills:
            bad.append("skills differ from on-disk set")
            kinds.add("other")
        hash_note = ""
        script_changed = False
        ev_hashes = ev.get("script_hashes")
        preloaded = ev_hashes == "unknown-preloaded"
        if preloaded:
            hash_note = (" (script state unverifiable (modules preloaded before "
                         "this evidence version); restart to verify script code)")
        if isinstance(ev_hashes, dict):
            if ev_hashes != _disk_script_hashes(pdir):
                bad.append("script code changed since registration")
                kinds.add("other")
                script_changed = True
        elif not preloaded:
            hash_note = " (script hashes unknown (pre-0.14.0 record))"
        pid_only = ev.get("pid_start") is None and not linux
        if pid_only:
            try:
                started = _ps_start_epoch(gw["pid"])
                if started is not None and started <= float(ev["ts"]):
                    pid_only = False  # live process demonstrably wrote the record
            except (TypeError, ValueError, KeyError):
                pass
        cap = " (identity unverified on this platform: pid-only match)" if pid_only else ""
        skills_only = "skills differ from on-disk set" in bad and len(bad) == 1
        soft = pid_only or (degraded and skills_only)
        if degraded and "skills differ from on-disk set" in bad:
            cap += " (expected skill set unparseable from __init__.py: folder-scan fallback)"
        if not bad:
            if preloaded:
                return CheckResult(nm, WARN, "rule 2: evidence covers current files"
                                   + cap + hash_note, REGISTRY_HINT)
            if pid_only:
                return CheckResult(nm, WARN, "rule 2: evidence covers current files" + cap,
                                   REGISTRY_HINT)
            return CheckResult(nm, PASS,
                               "rule 2: gateway registration record covers current files"
                               + hash_note)
        lead = ("registration predates the current files" if "ts" in kinds
                else "registration differs from the on-disk plugin")
        return CheckResult(
            nm, WARN if soft else FAIL,
            f"rule 3: {lead} — " + "; ".join(bad) + cap + hash_note,
            RESTART_HINT if script_changed else REGISTRY_HINT)
    epoch = (_gateway_start_epoch(gw, home) if linux else None)
    if epoch is None:
        epoch = _ps_start_epoch(gw["pid"])
    if epoch is None:
        if not enabled:
            return CheckResult(nm, PASS, "rule 6: gateway start time unreadable but "
                               "plugin is not enabled; the hermes-registration "
                               "check owns enablement")
        return CheckResult(nm, WARN, "rule 7: no registration evidence and gateway start "
                           "time unreadable: registry unverifiable", REGISTRY_HINT)
    if epoch >= mtime:
        return CheckResult(nm, PASS, "rule 5: no evidence, but gateway started after "
                           "the newest plugin file (boot-time load covered it)")
    if enabled:
        return CheckResult(
            nm, WARN,
            "rule 4: gateway predates plugin files and no registration evidence "
            "(old plugin version or pruned evidence): registry unverifiable",
            REGISTRY_HINT)
    return CheckResult(nm, PASS, "rule 6: gateway predates plugin files but plugin "
                       "is not enabled; the hermes-registration check owns enablement")


# T1.5 review r1 MINOR 3: cap per-label drift detail; excess paths are
# summarized as "+N more" so one stray virtualenv cannot flood the line.
DRIFT_MAX_PATHS = 10


def check_install_drift(env=None, plugin_dir=None):
    """(13) the installed plugin tree matches the installer's shipped manifest.

    Spec: #134 Part B. WARN-only and read-only. `plugin_dir` is a test seam;
    there is deliberately no `__file__` fallback, so a run from a source
    checkout still assesses the installed plugin. Only paths are reported.
    """
    nm = "install-drift"
    home = _resolved_home((env or {}).get("HERMES_HOME"))
    pdir = Path(plugin_dir) if plugin_dir else home / "plugins" / PLUGIN_NAME
    if not pdir.is_dir():
        return CheckResult(nm, PASS, "plugin not installed — install-drift not applicable")
    # T4 delta r2 MINOR 1, reworked per delta r3 + parity: newline="" (no
    # universal-newline translation) and errors="surrogateescape" (matching
    # os.walk's surrogate-escaped names) make the byte-exact manifest
    # comparison below actually hold for names containing \r or non-UTF-8
    # bytes. The read is INLINE here instead of going through
    # _read_text_file: that helper lives in a SHARED region whose bytes must
    # stay identical across the py ports (Option B — no sibling edits), and
    # kwargs there broke test_shared_script_parity (CI policy gates, run
    # 48043086856).
    mpath = pdir / "files.manifest"
    try:
        with open(mpath, encoding="utf-8", newline="",
                  errors="surrogateescape") as fh:
            text = fh.read()
    except OSError:
        text = None
    if text is None:
        # T4 delta r3 MINOR 4: text is None covers any OSError, so "absent"
        # is gated on lexists — an UNREADABLE manifest (EACCES, dangling
        # link) must not get the false-green dev-checkout PASS.
        if not os.path.lexists(mpath):
            if pdir.is_symlink():
                # T4 Fable r1 MINOR 3 / delta r1-r3: a symlinked plugin dir
                # with NO manifest is a dev checkout install — there is
                # nothing to diff. A symlinked dir WITH a manifest (stow/
                # dotfiles layout) is a real install and is diffed below; a
                # manifest without the installer's header warns regardless
                # of symlinks (delta r2 MINOR 3).
                return CheckResult(
                    nm, PASS,
                    "plugin dir is a symlink (dev checkout install) — no "
                    "shipped-file manifest, install-drift not applicable")
            return CheckResult(
                nm, WARN, "no shipped-file manifest in the installed plugin",
                "install predates drift detection; re-run install.sh to record the "
                "shipped-file manifest")
        return CheckResult(
            nm, WARN, "no usable shipped-file manifest in the installed plugin",
            "re-run install.sh to record the shipped-file manifest")
    if not text.startswith("# cti-shipped-manifest"):
        return CheckResult(
            nm, WARN, "no usable shipped-file manifest in the installed plugin",
            "re-run install.sh to record the shipped-file manifest")
    # Manifest names are compared byte-for-byte: the reader above splits on
    # LF only (no universal-newline or error-replace translation), so a name
    # containing \r, \x0c, U+2028 or non-UTF-8 bytes matches ITSELF (no
    # phantom drift), while a manifest that differs only in such bytes —
    # e.g. CRLF line endings — IS drift (no phantom agreement). Wording per
    # T4 delta r3 MINOR 2; mechanics T4 Fable r1 nit, delta r1 nit, delta r2
    # MINOR 1.
    expected = {line for line in text.split("\n")[1:] if line}
    on_disk = set()
    for root, dirs, files in os.walk(pdir):
        dirs[:] = [d for d in dirs if d != "__pycache__"]
        # os.walk lists a symlinked directory but never descends into it.
        links = [d for d in dirs if os.path.islink(os.path.join(root, d))]
        for name in files + links:
            if not name.endswith((".pyc", ".pyo")):
                on_disk.add((Path(root) / name).relative_to(pdir).as_posix())
    on_disk.discard("files.manifest")
    drift = [
        f"{label}: " + ", ".join(
            # T4 delta r3 MINOR 1: isprintable() catches lone surrogates and
            # \x85/U+2028/2029 that _has_control misses — those would raise
            # UnicodeEncodeError at print time on a UTF-8 stdout.
            repr(p) if not p.isprintable() else p for p in shown)
        + (f" (+{len(paths) - DRIFT_MAX_PATHS} more)" if len(paths) > DRIFT_MAX_PATHS else "")
        for label, paths, shown in (
            ("extra", on_disk - expected, sorted(on_disk - expected)[:DRIFT_MAX_PATHS]),
            ("missing", expected - on_disk, sorted(expected - on_disk)[:DRIFT_MAX_PATHS]))
        if paths
    ]
    if drift:
        return CheckResult(
            nm, WARN, "; ".join(drift),
            "re-run install.sh to restore the shipped file set")
    return CheckResult(nm, PASS, f"{len(expected)} shipped files match the manifest")


def check_hermes_registration():
    """(7) curated-thoughts registered under mcp_servers, and the plugin
    enabled under plugins. String scan — no yaml dependency."""
    text = _read_text_file(HERMES_CONFIG)
    if text is None:
        return CheckResult(
            "hermes-registration",
            FAIL,
            f"Hermes config not found at {HERMES_CONFIG}",
            "Run Hermes onboarding once to create config.yaml, or re-run "
            "install.sh from the plugin directory to print the mcp_servers "
            "block.",
        )
    m = re.search(r"^mcp_servers:\s*$", text, re.M)
    if not m:
        return CheckResult(
            "hermes-registration",
            FAIL,
            f"no mcp_servers section in {HERMES_CONFIG}",
            f"Add the block to {HERMES_CONFIG}:\n"
            "mcp_servers:\n"
            "  curated-thoughts:\n"
            "    command: curated-thoughts-mcp\n"
            '    args: ["--mcp"]\n'
            "or re-run install.sh, which appends it when absent.",
        )
    section = text[m.start() + len("mcp_servers:") :]
    nxt = re.search(r"^\S", section, re.M)  # next non-indented key ends the block
    if nxt:
        section = section[: nxt.start()]
    if not re.search(r"^\s{2,}" + re.escape(MCP_SERVER_KEY) + r":\s*$", section, re.M):
        return CheckResult(
            "hermes-registration",
            FAIL,
            f"mcp_servers has no '{MCP_SERVER_KEY}' entry in {HERMES_CONFIG}",
            f"Register the sidecar under mcp_servers in {HERMES_CONFIG}:\n"
            "  curated-thoughts:\n"
            "    command: curated-thoughts-mcp\n"
            '    args: ["--mcp"]\n'
            "or re-run install.sh (it never overwrites an existing entry).",
        )
    if "--mcp" not in section:
        return CheckResult(
            "hermes-registration",
            WARN,
            f"'{MCP_SERVER_KEY}' registered but args do not include --mcp",
            f"The entry in {HERMES_CONFIG} must pass --mcp to start the MCP "
            "server. Edit the args list to ['--mcp'] and restart Hermes.",
        )
    # The plugins half: Hermes enables plugins via `plugins.enabled`.
    if not re.search(r"^plugins:\s*$", text, re.M):
        return CheckResult(
            "hermes-registration",
            WARN,
            f"mcp_servers.{MCP_SERVER_KEY} is registered, but {HERMES_CONFIG} "
            "has no plugins section",
            f"The MCP tools will work, but the plugin's skills and "
            f"session-start hook stay dormant. Add to {HERMES_CONFIG}:\n"
            "plugins:\n"
            "  enabled:\n"
            f"    - {PLUGIN_NAME}",
        )
    if not _plugin_listed_under_enabled(text):
        return CheckResult(
            "hermes-registration",
            WARN,
            f"mcp_servers.{MCP_SERVER_KEY} is registered, but '{PLUGIN_NAME}' "
            "is not listed under plugins.enabled",
            f"Add '{PLUGIN_NAME}' to the plugins.enabled list in "
            f"{HERMES_CONFIG} so its skills and session-start hook load.",
        )
    return CheckResult(
        "hermes-registration",
        PASS,
        f"mcp_servers.{MCP_SERVER_KEY} registered with --mcp, and plugin "
        f"'{PLUGIN_NAME}' enabled, in {HERMES_CONFIG}",
    )


def _check_registration(cwd=None):
    """(7) adapter: the shared runner's entry into this harness's check 7.

    `cwd` is the registration context run_checks forwards. The Hermes config
    is a single host file, so it is unused here.
    """
    return check_hermes_registration()


def _ct_entry_lines(text):
    """Lines of the mcp_servers.curated-thoughts entry body, or None."""
    lines = text.splitlines()
    in_section, entry_indent, body = False, None, None
    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            if body is not None:
                body.append(line)
            continue
        indent = len(line) - len(line.lstrip(" "))
        if indent == 0:
            if body is not None:
                break
            in_section = stripped.rstrip() == "mcp_servers:"
            continue
        if not in_section:
            continue
        if body is not None:
            if indent <= entry_indent:
                break
            body.append(line)
        elif re.match(re.escape(MCP_SERVER_KEY) + r":\s*$", stripped):
            entry_indent, body = indent, []
    return body


_YAML_PAIR = r"['\"]?([A-Za-z_][A-Za-z0-9_]*)['\"]?\s*:\s*(\"(?:[^\"\\\n]|\\.)*\"|'[^']*'|\$\{[^}]*\}|[^,}#]*)"


_YAML_ESCAPE_MAP = {
    "0": "\0", "a": "\a", "b": "\b", "t": "\t", "n": "\n",
    "v": "\v", "f": "\f", "r": "\r", "e": "\x1b", " ": " ",
    '"': '"', "/": "/", "\\": "\\", "N": "\u0085", "_": "\u00a0",
    "L": "\u2028", "P": "\u2029",
}


def _decode_yaml_double_quoted(inner):
    """Decode YAML double-quoted escapes.

    The checked value (and the redaction-overlap comparison) must be
    the value YAML actually means: `\x54OKEN` in a quoted scalar evaded
    the token-shaped detector and poisoned the overlap text (CodeRabbit
    review r4). Unknown escapes stay raw.
    """
    out = []
    i = 0
    while i < len(inner):
        ch = inner[i]
        if ch != "\\":
            out.append(ch)
            i += 1
            continue
        m = re.match(r"\\(x[0-9a-fA-F]{2}|u[0-9a-fA-F]{4}|U[0-9a-fA-F]{8}|.)", inner[i:], re.S)
        if not m:
            out.append(ch)
            i += 1
            continue
        esc = m.group(1)
        # Only the complete hex forms decode; a lone \x/\u/\U (as in a
        # Windows path segment like \Users) stays raw — int("") would
        # crash here on real-world quoted paths (Windows CI, fold-7).
        if (
            (esc[0] == "x" and len(esc) == 3)
            or (esc[0] == "u" and len(esc) == 5)
            or (esc[0] == "U" and len(esc) == 9)
        ):
            # A complete but out-of-range form (\U12345678) stays raw:
            # chr() would raise ValueError and abort the whole run
            # (CodeRabbit review, 2026-12-07).
            cp = int(esc[1:], 16)
            if cp <= 0x10FFFF:
                out.append(chr(cp))
            else:
                out.append(m.group(0))
        else:
            out.append(_YAML_ESCAPE_MAP.get(esc, m.group(0)))
        i += 1 + len(esc)
    return "".join(out)


def _yaml_scalar(text):
    text = text.strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in "'\"":
        inner = text[1:-1]
        if text[0] == "'":
            return inner.replace("''", "'")
        return _decode_yaml_double_quoted(inner)
    return text


def _forwarded_env(body):
    """The entry's `env:` mapping, name -> configured text (block or flow
    style). The text is used only for comparison, never printed."""
    found, env_indent = {}, None
    for line in body:
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(line) - len(line.lstrip(" "))
        if env_indent is None:
            m = re.match(r"env:\s*(.*)$", stripped)
            if m:
                env_indent = indent
                flow = m.group(1).strip()
                if flow.startswith("{"):
                    for name, value in re.findall(r"[{,]\s*" + _YAML_PAIR, flow):
                        found[name] = _yaml_scalar(value)
                    return found
            continue
        if indent <= env_indent:
            break
        m = re.match(_YAML_PAIR, stripped)
        if m:
            found[m.group(1)] = _yaml_scalar(m.group(2))
    return found


def _hermes_dotenv_names():
    """Names with a non-empty value in Hermes's env file (beside
    config.yaml). Hermes loads it before resolving ${VAR} references in
    mcp_servers. Values are read only to test emptiness, never kept."""
    text = _read_text_file(HERMES_CONFIG.parent / ".env") or ""
    names = set()
    for line in text.splitlines():
        m = re.match(r"\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)$", line)
        if m and m.group(2).strip().strip("'\""):
            names.add(m.group(1))
    return names


def _sidecar_env_route(cwd=None):
    """(6b) how this host routes env to the sidecar. `cwd` is unused: the
    Hermes config is a single host file.

    Hermes (tools/mcp_tool_config.py::_build_safe_env at the ee8dd6c8 pin)
    passes a stdio MCP server only PATH, HOME, USER, LANG, LC_ALL, TERM,
    SHELL, TMPDIR, XDG_* and names injected by an external secret source,
    plus the entry's own `env:` mapping, whose ${VAR} references it
    resolves from its environment and ~/.hermes/.env (unset ones stay
    literal). Returns (the entry's env mapping | None when there is no
    entry, names set in the env file, where).
    """
    text = _read_text_file(HERMES_CONFIG)
    body = _ct_entry_lines(text) if text is not None else None
    if body is None:
        return None, set(), str(HERMES_CONFIG)
    return _forwarded_env(body), _hermes_dotenv_names(), str(HERMES_CONFIG)


def _config_credential_entries(cwd=None):
    """One segment: (where, [(server key | None, name, value)] | None).

    `cwd` is accepted for the shared core contract and unused: hermes has no project scope. Every mcp_servers.*.env entry (read with
    `_forwarded_env`), plus every other scalar whose key name carries a
    credential word. String scan; the file is read in full (CodeRabbit
    review r2: a truncated read would report clean while unread tail held
    a key).
    """
    text = _read_text_file(HERMES_CONFIG, limit=None)
    if text is None:
        return [(str(HERMES_CONFIG), None)]
    servers, others = {}, []
    in_section, server_indent, server = False, None, None
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(line) - len(line.lstrip(" "))
        if indent == 0:
            in_section = bool(re.match(r"mcp_servers:\s*(#.*)?$", stripped))
            server_indent, server = None, None
        elif in_section:
            if server_indent is None:
                server_indent = indent
            if indent <= server_indent:
                m = re.match(r"['\"]?([A-Za-z0-9_.-]+)['\"]?\s*:\s*(.*)$", stripped)
                server = m.group(1) if m else None
                if server:
                    flow_env = re.search(r"\benv:\s*\{.*", m.group(2))
                    servers[server] = [flow_env.group()] if flow_env else []
            elif server:
                servers[server].append(line)
        pairs = re.findall(r"[{,]\s*" + _YAML_PAIR, stripped)
        m = re.match(
            r"(?:-\s+)?['\"]?([A-Za-z0-9_.-]+)['\"]?\s*:\s+"
            r"(\"[^\"]*\"|'[^']*'|.*?)(?:\s+#.*)?$",
            stripped,
        )
        if m:
            pairs.append(m.groups())
        others.extend(
            (server, name, _yaml_scalar(value))
            for name, value in pairs
            if _is_credential_name(name)
        )
    entries = [
        (key, name, value)
        for key, body in servers.items()
        for name, value in _forwarded_env(body).items()
    ]
    return [(str(HERMES_CONFIG), entries + others + _block_scalar_pairs(text))]


def _block_scalar_pairs(text):
    """(None, name, value) for credential-named YAML block scalars.

    CodeRabbit review r3: `api_key: |-` keeps the literal on the following
    more-indented lines; the single-line pair scan only sees the indicator
    and reports the config clean. The block text is used only for the
    credential-value shape test, never printed.
    """
    lines = text.splitlines()
    pairs = []
    i = 0
    while i < len(lines):
        stripped = lines[i].strip()
        m = (
            re.match(
                r"(?:-\s+)?['\"]?([A-Za-z0-9_.-]+)['\"]?\s*:\s*"
                r"([|>][0-9+\-]*)\s*(?:#.*)?$",
                stripped,
            )
            if stripped and not stripped.startswith("#")
            else None
        )
        if m:
            key_indent = len(lines[i]) - len(lines[i].lstrip(" "))
            parts = []
            j = i + 1
            while j < len(lines):
                nxt = lines[j]
                if not nxt.strip():
                    j += 1
                    continue
                if len(nxt) - len(nxt.lstrip(" ")) <= key_indent:
                    break
                parts.append(nxt.strip())
                j += 1
            block_text = "\n".join(parts)
            if _is_literal_credential(m.group(1), block_text):
                # Credential-like name, or a known-prefix value under any
                # name (CodeRabbit review r4).
                pairs.append((None, m.group(1), block_text))
            i = j
            continue
        i += 1
    return pairs


def _sidecar_env_fix(needs):
    """The exact config.yaml lines that forward `needs` (names only)."""
    rows = []
    for n in needs:
        value = n.value if n.kind == ct_env.NEED_PATH else "${" + n.name + "}"
        rows.append(f'      {n.name}: "{value}"')
    return (
        f"Set in mcp_servers.{MCP_SERVER_KEY} of {HERMES_CONFIG} (merge into "
        "an existing env: block):\n"
        "    env:\n" + "\n".join(rows) + "\n"
        "then restart Hermes. Hermes resolves ${NAME} from its environment "
        f"or {HERMES_CONFIG.parent / '.env'}, so only the name is written."
    )
# <<< harness-specific: registration-check


def check_import_preflight(path=None, brain_paths=None, env=None):
    """(8) import pre-flight: is this brain safe for an agent to trust?

    Replaces the old static okf-hygiene advisory with a check that actually
    inspects the brain. Two failure modes matter, both from curated-thoughts
    PR #188 (issue #186):

      * the engine's setup() rewrite destroys structured source_ref values,
        so a brain carrying JSON refs is damaged on the next app launch;
      * an imported brain brings that exposure with it, and arrives on a
        machine whose engine version decides what happens next.

    Read-only: the database is opened through a mode=ro URI.

    `env` (a mapping) is merged over os.environ for the engine-manifest
    lookup — issue #29: detect_engine_version's CT_ENGINE_PACKAGE_JSON
    override was read ambiently while brain paths came from the caller's
    merged view.
    """
    merged = _merged_env(env)
    paths = brain_paths or ct_env.resolve_brain_paths(env=merged)
    engine_version, engine_source = ct_preflight.detect_engine_version(
        sidecar_path=path, env=merged
    )
    engine_note = (
        f"engine core-llm-wiki {engine_version}"
        if engine_version
        else "engine version unknown"
    )

    census = ct_preflight.census_source_refs(paths.db_path)
    if census.error:
        return CheckResult(
            "import-preflight",
            WARN,
            f"could not census source_ref rows: {census.error} ({engine_note})",
            "The brain database could not be read for the pre-flight census. "
            "If the brain is on another volume or still being imported, "
            f"re-run once {paths.db_path} is in place.",
        )
    if not census.table_present:
        return CheckResult(
            "import-preflight",
            PASS,
            f"no llm_wiki_entries table yet — nothing to verify ({engine_note})",
        )

    damaged = census.damaged
    at_risk = census.at_risk
    tokens = census.tokens
    has_evidence = census.evidence_table_present
    shape = census.shape()
    if not census.scoped:
        shape += "; UNSCOPED (no source_type column)"
    hints = "; ".join(f"{k} ×{v}" for k, v in sorted(census.recovery_hints.items()))
    # Corpse accumulation is expected engine behavior (soft-delete with no
    # purge), so it is reported, never warned about — a permanent WARN would
    # be the same crying-wolf problem as the FAIL this change removes.
    dead_note = (
        f"; {census.dead_rows} soft-deleted rows excluded from this census "
        f"({census.dead_mangled} with mangled source_refs)"
        if census.dead_rows
        else ""
    )

    if damaged:
        return CheckResult(
            "import-preflight",
            FAIL,
            f"{damaged} of {census.total} librarian_inferred entries have a "
            f"mangled source_ref ({shape}; {engine_note})"
            + (f" [recovery: {hints}]" if hints else ""),
            "These rows lost their evidence JSON to the engine's setup() "
            "back-rewrite (curated-thoughts issue #186): provenance display "
            "is empty and proposal-based retraction cannot match them. Do not "
            "treat this graph's provenance as trustworthy. The V18 repair "
            "migration in curated-thoughts PR #188 re-derives the evidence "
            "(outbox-first, then proposal lookup) and exports before it "
            "mutates; run it before relying on this brain.",
        )
    if at_risk:
        return CheckResult(
            "import-preflight",
            FAIL,
            f"{at_risk} of {census.total} librarian_inferred entries carry a "
            f"source_ref the engine will rewrite on next launch "
            f"({shape}; {engine_note})",
            "These rows still hold structured (JSON) source_ref values, or a "
            "whitespace-padded ref. core-llm-wiki's setup() selects them via "
            "its five-predicate migration selector and strips them through "
            "normalizeSourceRef on every app launch, destroying the evidence. "
            "Do not open this brain with the desktop app until Curated "
            "Thoughts carries the PR #188 structural fix (source_ref becomes "
            f"an engine-proof token and evidence moves to {EVIDENCE_TABLE}). "
            f"The current engine pin, {ENGINE_PINNED_VERSION}, still mangles.",
        )
    if tokens and has_evidence is False:
        # The whole table is absent: the export was not brain-complete. This
        # is an import-contract failure, distinct from individual rows going
        # missing (below), and it is not something the destination can heal.
        return CheckResult(
            "import-preflight",
            FAIL,
            f"{tokens} engine-proof token refs but no {EVIDENCE_TABLE} "
            f"table ({shape}; {engine_note})",
            "This brain was written by a post-fix Curated Thoughts, but the "
            f"CT-owned {EVIDENCE_TABLE} table did not travel with it. The "
            "wiki entries survived; their provenance did not. PR #188 §2.5.5 "
            "defines a supported export as brain-complete — entries, "
            "evidence, chunks and proposals together. Re-export including "
            f"{EVIDENCE_TABLE}; an export copying only llm_wiki_entries "
            "silently drops every evidence link.",
        )
    if census.missing_evidence_rows:
        # Individual rows missing. PR #188 §2.3 rules these still-grounded
        # with a loud warning, never auto-purged — so this is a WARN, not a
        # FAIL: the graph is usable, the provenance for those rows is not.
        return CheckResult(
            "import-preflight",
            WARN,
            f"{census.missing_evidence_rows} of {tokens} token entries have no "
            f"{EVIDENCE_TABLE} row ({shape}; {engine_note})" + dead_note,
            "Per PR #188 §2.3 these entries are treated as still-grounded and "
            "are never auto-purged, so nothing is being deleted — but their "
            "provenance cannot be displayed and retraction cannot resolve "
            "them. Most often a partial export or an interrupted import. "
            "Re-export brain-complete (§2.5.5) to restore the links.",
        )
    detail = (
        f"{census.total} librarian_inferred entries, all source_refs "
        f"engine-proof ({shape}; {engine_note})"
    )
    if census.unanchored_rows:
        # Phase 1 of §2.4 deliberately writes unanchored facts so the drop
        # rate can be measured before the policy flips to skip+log. Their
        # presence is expected, not a defect.
        detail += (
            f"; {census.unanchored_rows} unanchored evidence rows "
            "(expected under PR #188 §2.4 Phase 1 write-with-flag)"
        )
    detail += dead_note
    return CheckResult("import-preflight", PASS, detail)


def check_version_compat(path, tool_count=None, gated=False):
    """(9) sidecar version — corroborating metadata, not the tier authority.

    The sidecar exposes no --version flag and MCP serverInfo reports the rmcp
    framework version, so on most installs the release version is simply not
    discoverable. That is informational, never a warning: the tool count in
    check 3 is what determines the capability tier. This check exists to catch
    the case where a discoverable version *disagrees* with the observed tools.

    `gated` (issue #28, /code-review r4 minor): when run_checks refused to spawn the
    sidecar (caller overrode PATH, discovery fell back to ambient), the
    version-compat check would otherwise still query dpkg-query and add a
    third WARN on top of sidecar-binary + sidecar-mcp for the same
    underlying PATH-override defect — diluting the actionable hint. PASS
    with a one-line pointer to sidecar-mcp instead; dpkg-query is not the
    sidecar spawn (so it stays legal), but emitting a third verdict for a
    problem already reported is not.
    """
    if gated:
        return CheckResult(
            "version-compat",
            PASS,
            "sidecar spawn was withheld by the bundled-fallback gate; "
            "see the sidecar-mcp check for the verdict",
        )
    # None = no live surface observed; an int = observed, and authoritative.
    # A count that maps to no tier (0, or anything below the read tier) is a
    # *known* surface, not an unknown one — it must still contradict a
    # discoverable version rather than fall through to the "undiscoverable"
    # PASS below.
    observed = tool_count is not None
    observed_tier = _tier_for_tool_count(tool_count) if observed else None
    observed_desc = (
        observed_tier
        if observed_tier
        else (f"below-tier ({tool_count} tools)" if observed else None)
    )

    version = None
    source = None
    # dpkg is a Linux-only convenience; its absence is not a problem.
    try:
        out = subprocess.run(
            ["dpkg-query", "-W", "-f=${Version}", "curated-thoughts"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        if out.returncode == 0 and out.stdout.strip():
            version = _parse_version(out.stdout)
            source = f"dpkg curated-thoughts {out.stdout.strip()}"
    except (OSError, subprocess.SubprocessError):
        pass

    if version is None and observed_tier:
        return CheckResult(
            "version-compat",
            PASS,
            f"sidecar release version not discoverable on this platform; "
            f"tier {observed_tier} determined from the live tool count",
        )
    if version is None and observed:
        # Observed a live surface that matches no tier. The version is not
        # discoverable either, so there is nothing to cross-check — but the
        # sidecar-mcp check has already failed/warned on it, so stay quiet
        # here rather than double-reporting the same defect.
        return CheckResult(
            "version-compat",
            PASS,
            "sidecar release version not discoverable on this platform; the "
            f"live surface exposed {tool_count} tools — see the sidecar-mcp "
            "check for that verdict",
        )
    if version is None:
        return CheckResult(
            "version-compat",
            PASS,
            "sidecar release version not discoverable and no tool count "
            "available; see the sidecar-mcp check for the capability tier",
        )

    tier = _tier_for(version)
    vtxt = f"{version[0]}.{version[1]}.{version[2]}"
    if tier is None:
        return CheckResult(
            "version-compat",
            WARN,
            f"sidecar version {vtxt} ({source}) is outside every tier in "
            "shared/compat.yaml",
            "The installed Curated Thoughts predates 2.4 (or is a "
            "pre-release). Upgrade to the latest release; tiers are v2.4-read "
            f"(>=2.4,<2.5, {READ_TIER_TOOLS} tools) and v2.5-full (>=2.5, "
            f"{FULL_TIER_TOOLS} tools).",
        )
    name, lo, hi, tools, wp = tier
    rng = f">={lo[0]}.{lo[1]}" + (f",<{hi[0]}.{hi[1]}" if hi else "")
    if observed and observed_tier != name:
        return CheckResult(
            "version-compat",
            WARN,
            f"version {vtxt} ({source}) implies tier {name}, but the live "
            f"sidecar exposed a {observed_desc} tool surface",
            "The installed package and the running sidecar disagree. A stale "
            "sidecar process may still be serving an older binary: kill all "
            f"{SIDECAR_NAME} processes so the next MCP call respawns the "
            "upgraded one, then re-run this doctor.",
        )
    return CheckResult(
        "version-compat",
        PASS,
        f"sidecar {vtxt} ({source}) → tier {name} ({rng}, {tools} tools, "
        f"write path {wp})",
    )


# --------------------------------------------------------------------------
# runner
# --------------------------------------------------------------------------

def run_checks(timeout=MCP_TIMEOUT, env=None, cwd=None):
    """Run all checks; returns list of CheckResult.

    `env` (a mapping) is merged over os.environ (ct_env.merged_env) for
    every check except check 7, whose harness config belongs to the host
    install and is resolved at import time. `cwd` is the registration
    context handed to check 7 through `_check_registration` — a harness with
    project-scope registrations (Claude Code's .mcp.json) resolves them
    against it, defaulting to os.getcwd(); a harness without them ignores it.

    Issue #28 guard: when the CALLER's raw env overrides PATH but discovery
    resolved the sidecar from the ambient install locations (`source` is
    "bundled", not "PATH"), the override failed to resolve — the found binary
    is an ambient one, and spawning it under the caller's env is the exact
    pollution path #28 tracks (a test's fixture brain reached by the real
    installed sidecar). In that case: WARN on sidecar-binary, skip the
    sidecar-mcp spawn, and withhold the path from import-preflight's engine
    lookup. The discriminator reads the RAW caller env (not the merged view,
    which always has a PATH) and checks for a NON-None value, so the
    documented empty-string suppression counts as an override but a None
    (caller did not specify) does not — that aligns with `_merged_env`'s
    documented None=ambient semantics.
    """
    results = []
    # Discovery and brain-path resolution must honor the same env view the
    # spawn will use (issue #14, GLM r1 follow-up: resolve_brain_paths had
    # the same ambient-env divergence one line below the original fix).
    merged = _merged_env(env)
    # find_sidecar's wrapper re-merges from raw env (its contract); passing
    # raw here avoids a redundant dict copy + filter pass per check (/code-review
    # r4 minor — double-merge produced two semantically identical views).
    path, resolved, source = find_sidecar(env=env)
    brain_paths = ct_env.resolve_brain_paths(env=merged)

    # The bundled-fallback spawn gate: caller claimed PATH control and lost.
    # CT_DOCTOR_ALLOW_BUNDLED=1 (read from the RAW caller env) is the explicit
    # opt-out for callers that run a restricted PATH deliberately and accept
    # the ambient install being probed under their env (GLM r2 minor 3).
    # The discriminator checks for a NON-None PATH on the raw caller env —
    # not key presence — so it aligns with _merged_env's documented None
    # semantics: a None means "the caller did not specify this key, ambient
    # shows through" (same as a missing key), distinct from "" which is the
    # documented suppression of the ambient value. Per /code-review r4 minor.
    allow_bundled = env is not None and env.get("CT_DOCTOR_ALLOW_BUNDLED") == "1"
    gated = (
        env is not None
        and env.get("PATH") is not None
        and source == ct_env.SOURCE_BUNDLED
        and not allow_bundled
    )

    results.append(check_sidecar_binary((path, resolved, source), gated=gated))
    results.append(check_sidecar_identity(path, resolved))

    # No live surface is observed when the spawn is gated (issue #28): the
    # count feeds check_version_compat, which treats None as "unobserved".
    tool_count = None
    if gated:
        # Refuse to execute an ambient binary under a caller-owned env.
        results.append(
            CheckResult(
                "sidecar-mcp",
                WARN,
                "skipped: refusing to spawn the bundled sidecar against an "
                "env whose PATH override failed to resolve",
                f"Discovery found {SIDECAR_NAME} in an ambient install "
                "location, not via your PATH override — the override "
                "probably points at a missing or non-executable binary. "
                "Not spawning it: fix the override so it resolves the "
                "intended binary. If you deliberately run a restricted PATH "
                "and accept the ambient install being probed under this "
                "env, set CT_DOCTOR_ALLOW_BUNDLED=1 in the env.",
            )
        )
    else:
        # One probe, and the count comes back structurally — see _probe_sidecar.
        mcp_result, tool_count = _probe_sidecar(
            path, timeout=timeout, env=env, brain_paths=brain_paths
        )
        results.append(mcp_result)

    results.append(check_brain_dir(brain_paths, env=merged))
    results.append(check_vault(brain_paths, env=merged))
    results.append(check_embedding(brain_paths, env=merged))
    results.append(check_sidecar_env(brain_paths, env=merged, cwd=cwd))
    results.append(_check_registration(cwd=cwd))
    results.append(check_config_credentials(brain_paths, env=merged, cwd=cwd))
    results.append(
        check_import_preflight(
            path=None if gated else path, brain_paths=brain_paths, env=merged
        )
    )
    # GLM r3 (PR #31): the path withhold here is future-proofing — the
    # current body reads only tool_count (path is dead, pre-existing), but
    # if it ever grows a path-derived metadata source the gate already
    # withholds the bundled path from it.
    # /code-review r4 minor: when gated, pass gated=True so version-compat short-
    # circuits to a single PASS line — it has no live surface to verify
    # against, and probing dpkg-query here would emit a third WARN on top
    # of sidecar-binary + sidecar-mcp for the same defect.
    results.append(check_version_compat(None if gated else path, tool_count=tool_count, gated=gated))
# >>> harness-specific: registry-liveness-run
    results.append(check_registry_liveness(env=merged))
    results.append(check_install_drift(env=merged))
# <<< harness-specific: registry-liveness-run
    return results


def exit_code_for(results):
    if any(r.status == FAIL for r in results):
        return 1
    if any(r.status == WARN for r in results):
        return 2
    return 0


def format_text(results):
    lines = []
    for r in results:
        lines.append(f"[{r.status}] {r.name}: {r.detail}")
        if r.hint:
            lines.append(f"       fix: {r.hint}")
    n_fail = sum(1 for r in results if r.status == FAIL)
    n_warn = sum(1 for r in results if r.status == WARN)
    lines.append(
        f"\n{n_fail} FAIL, {n_warn} WARN, {len(results) - n_fail - n_warn} PASS "
        f"— exit {exit_code_for(results)}"
    )
    return "\n".join(lines)


def cmd_check(json_output=False):
    results = run_checks()
    if json_output:
        summary = {
            "exit_code": exit_code_for(results),
            "checks": [r.as_dict() for r in results],
        }
        print(json.dumps(summary, indent=2))
    else:
        print(format_text(results))
    return exit_code_for(results)


# --------------------------------------------------------------------------
# self-test: mock-sidecar fixture suite (embedded)
# --------------------------------------------------------------------------

def _self_test_suite():
    # tests/ lives inside this integration:
    # integrations/<id>/{scripts/ct_doctor.py, tests/test_ct_doctor.py}.
    # Resolve relative to __file__ so the self-test works from any cwd.
    import importlib.util

    tests_dir = Path(__file__).resolve().parents[1] / "tests"
    sys.path.insert(0, str(tests_dir))
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    # Loaded via importlib rather than a bare import: a shipped script must
    # not import test modules (CONTRIBUTING rule 4, enforced by gate_arch).
    candidate = tests_dir / "test_ct_doctor.py"
    if not candidate.exists():
        # With tests inside the integration there is exactly one location,
        # so a missing suite is a real error, not an alternate layout.
        raise RuntimeError(
            f"self-test suite not found at {candidate}; the doctor must ship "
            f"alongside its tests"
        )
    spec = importlib.util.spec_from_file_location("test_ct_doctor", candidate)
    module = importlib.util.module_from_spec(spec)
    sys.modules["test_ct_doctor"] = module
    spec.loader.exec_module(module)
    return unittest.defaultTestLoader.loadTestsFromModule(module)


def cmd_self_test():
    suite = _self_test_suite()
    runner = unittest.TextTestRunner(verbosity=2)
    result = runner.run(suite)
    return 0 if result.wasSuccessful() else 1


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="ct_doctor.py",
        description=f"Curated Thoughts {HARNESS_LABEL} plugin doctor (read-only).",
    )
    sub = parser.add_subparsers(dest="command")
    p_check = sub.add_parser("check", help="run all checks against the live system")
    p_check.add_argument("--json", action="store_true", help="machine-readable output")
    parser.add_argument("--self-test", action="store_true", help="run the embedded mock-sidecar test suite")
    # --self-test is a global flag and must be accepted in any position,
    # including after the subcommand (`check --self-test`). Strip it out
    # ourselves rather than using parse_known_args, so every *other*
    # unrecognized option (e.g. `check --jsno`) still errors out.
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    self_test = "--self-test" in raw_argv
    args = parser.parse_args([a for a in raw_argv if a != "--self-test"])

    if self_test:
        return cmd_self_test()
    if args.command == "check":
        return cmd_check(json_output=args.json)
    parser.print_help()
    return 0


if __name__ == "__main__":
    sys.exit(main())
