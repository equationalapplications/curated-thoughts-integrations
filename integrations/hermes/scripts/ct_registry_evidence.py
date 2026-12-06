"""Registration evidence writer (spec: upgrade-liveness, Design 1).

Fail-safe contract: record() NEVER raises. Any failure is logged at WARNING
and swallowed, so evidence can never break plugin registration.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import os
import sys
import threading
import time
from pathlib import Path

try:  # POSIX only; absent -> thread lock only
    import fcntl
except ImportError:  # pragma: no cover
    fcntl = None

logger = logging.getLogger("curated-thoughts.evidence")
_DIR = "ct-plugin-evidence"
_FILE = "registrations.jsonl"
_TRIM_KEEP, _TRIM_OVER = 100, 150
_LOCK = threading.Lock()


def _hermes_home() -> Path:
    return Path(os.environ.get("HERMES_HOME") or (Path.home() / ".hermes"))


def evidence_path(home=None) -> Path:
    base = Path(home) if home else _hermes_home()
    return base / "cache" / _DIR / _FILE


def _proc_start_ticks():
    """Raw /proc/self/stat field 22 (clock ticks); None where /proc is absent."""
    try:
        with open("/proc/self/stat", "rb") as f:
            return int(f.read().rsplit(b")", 1)[1].split()[19])
    except Exception:
        return None


def _pid_alive(pid) -> bool:
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        return False
    if os.name == "nt":
        return False
    try:
        os.kill(pid, 0)
    except PermissionError:
        return True
    except Exception:
        return False
    return True


def _maybe_trim(path: Path) -> None:
    try:
        with open(path, encoding="utf-8") as f:
            lines = f.readlines()
    except OSError:
        return
    if len(lines) <= _TRIM_OVER:
        return
    keep = set(range(max(0, len(lines) - _TRIM_KEEP), len(lines)))
    seen = set()
    for i in range(len(lines) - 1, -1, -1):
        try:
            r = json.loads(lines[i])
            key = (r["pid"], r.get("pid_start"))
            hash(key)
        except Exception:
            continue
        if key in seen:
            continue
        seen.add(key)
        # a dead pid's reused-pid record may be kept here; acceptable.
        if _pid_alive(key[0]):
            keep.add(i)  # never evict a live process's newest record
    tmp = path.with_name(path.name + ".tmp")
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            f.writelines(lines[i] for i in sorted(keep))
        os.replace(tmp, path)
    except OSError:
        with contextlib.suppress(OSError):
            tmp.unlink()


# Modules the GATEWAY process loads (derived from __init__.py's imports).
# CLI-side tools (ct_doctor, ct_env, ...) are deliberately not hashed.
GATEWAY_LOADED = ("ct_status", "ct_wisdom", "ct_wisdom_live",
                  "ct_wisdom_activity_delivery", "ct_tool_dedup",
                  "ct_registry_evidence")
PRELOADED_SENTINEL = "unknown-preloaded"


def script_hashes(plugin_path, loaded_only=True) -> dict:
    """{scripts/<name>.py: sha256} (sorted keys) over the gateway-loaded modules.

    __init__.py is excluded: its staleness is cycle-fixable and covered by ts.
    `loaded_only=False` hashes every scripts/*.py (not used by the doctor).
    """
    root = Path(plugin_path)
    if loaded_only:
        files = [root / "scripts" / f"{n}.py" for n in GATEWAY_LOADED]
    else:
        files = sorted((root / "scripts").glob("*.py"))
    out = {}
    for f in files:
        try:
            out[f.relative_to(root).as_posix()] = hashlib.sha256(f.read_bytes()).hexdigest()
        except OSError:
            pass
    return dict(sorted(out.items()))


def _snapshot():
    """Hashes of the code this process LOADED, or the preloaded sentinel.

    If any gateway-loaded sibling is already in sys.modules, it was imported
    before this module (a pre-evidence-era gateway's first post-upgrade cycle):
    the disk now describes NEW code while those siblings still run OLD code, so
    a map would be a false assurance. No eviction: we only observe.
    """
    me = Path(__file__).resolve().stem
    if any(n in sys.modules for n in GATEWAY_LOADED if n != me):
        return PRELOADED_SENTINEL
    return script_hashes(Path(__file__).resolve().parent.parent)


# Taken at module import and never refreshed: a stale process must not stamp
# hashes of the NEW disk.
_LOADED_SCRIPT_HASHES = _snapshot()


class _LockBusy(Exception):
    pass


@contextlib.contextmanager
def _file_lock(path: Path):
    """Cross-process lock held across append+trim.

    Locks a sibling .lock file, not the evidence file: trim swaps the evidence
    inode via os.replace, which would orphan a lock (and a waiter's append).
    """
    if fcntl is None:
        yield
        return
    fd = os.open(str(path.with_name(path.name + ".lock")),
                 os.O_RDWR | os.O_CREAT, 0o600)
    try:
        for attempt in range(4):  # 4 x 250 ms ~ 1 s bounded window
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if attempt == 3:
                    logger.debug("registration-evidence lock busy; skipping write")
                    raise _LockBusy()
                time.sleep(0.25)
        yield
    finally:
        os.close(fd)  # closing releases the flock


def record(plugin_path, plugin_name, version, skills, *, home=None) -> None:
    """Append one registration-evidence line. Best-effort: never raises."""
    try:
        base = Path(home) if home else _hermes_home()
        path = evidence_path(base)
        d = path.parent
        d.mkdir(parents=True, exist_ok=True, mode=0o700)
        with contextlib.suppress(OSError):
            os.chmod(d, 0o700)
        entry = {
            "ts": time.time(),
            "pid": os.getpid(),
            "pid_start": _proc_start_ticks(),
            "home": str(base.resolve()),
            "plugin_path": str(Path(plugin_path).resolve()),
            "version": str(version),
            "skills": sorted(str(s) for s in skills),
            "script_hashes": (_LOADED_SCRIPT_HASHES
                              if isinstance(_LOADED_SCRIPT_HASHES, str)
                              else dict(_LOADED_SCRIPT_HASHES)),
        }
        with _LOCK, _file_lock(path):
            with open(path, "a", encoding="utf-8") as f:
                f.write(json.dumps(entry, separators=(",", ":")) + "\n")
            _maybe_trim(path)
    except _LockBusy:
        pass
    except Exception:
        logger.warning("registration-evidence write failed", exc_info=True)
