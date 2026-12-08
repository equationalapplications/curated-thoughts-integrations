"""Tests for the ct_doctor `install-drift` check (issue #134, spec items 8-13)."""

from __future__ import annotations

import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "scripts"))

import ct_doctor  # noqa: E402

SHIPPED = ("plugin.yaml", "scripts/ct_doctor.py", "skills/usage/SKILL.md")
SECRET = "SENTINEL-FILE-CONTENTS-do-not-print"


def _put(root, rel, text=SECRET):
    # newline="" (T3 closeout): a plain write_text translates \n to \r\n on
    # Windows, silently poisoning every byte-exact manifest fixture here —
    # the doctor compares names byte-for-byte (T4 delta r2/r3).
    path = Path(root) / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="") as fh:
        fh.write(text)


def _output(result):
    return f"{result.detail}\n{result.hint}"


class _Base(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.home = Path(td.name).resolve()
        self.pdir = self.home / "plugins" / "curated-thoughts"
        old = os.environ.get("HERMES_HOME")
        os.environ["HERMES_HOME"] = str(self.home)
        self.addCleanup(self._restore_home, old)

    @staticmethod
    def _restore_home(old):
        if old is None:
            os.environ.pop("HERMES_HOME", None)
        else:
            os.environ["HERMES_HOME"] = old

    def install(self, manifest=True):
        for rel in SHIPPED:
            _put(self.pdir, rel)
        if manifest:
            _put(self.pdir, "files.manifest",
                 "# cti-shipped-manifest 0.16.0\n"
                 + "".join(f"{rel}\n" for rel in sorted(SHIPPED)))

    def check(self):
        result = ct_doctor.check_install_drift(
            env={"HERMES_HOME": str(self.home)})
        self.assertEqual(result.name, "install-drift")
        self.assertNotIn(SECRET, _output(result))
        return result


class ManifestMissingTests(_Base):
    def test_no_manifest_warns_and_names_installer(self):
        self.install(manifest=False)
        result = self.check()
        self.assertEqual(result.status, ct_doctor.WARN)
        self.assertIn("install.sh", result.hint)


class HeaderlessManifestTests(_Base):
    # T4 delta r2 MINOR 3 / r3 nit: "missing" (no manifest) and "header-less"
    # (present but not the installer's) are distinct shapes.
    def test_manifest_without_header_counts_as_missing(self):
        self.install(manifest=False)
        _put(self.pdir, "files.manifest", "\n".join(SHIPPED) + "\n")
        result = self.check()
        self.assertEqual(result.status, ct_doctor.WARN)
        # T4 delta r2 MINOR 3: a manifest WITHOUT the installer header is no
        # longer worded as a pre-manifest install (that case is the lexists
        # -false branch); it is its own drift shape with the same re-install
        # hint.
        self.assertIn("no usable shipped-file manifest", _output(result))
        self.assertIn("re-run install.sh", _output(result))


class DiffTests(_Base):
    def test_clean_tree_passes(self):
        self.install()
        self.assertEqual(self.check().status, ct_doctor.PASS)

    def test_extra_file_is_named(self):
        self.install()
        _put(self.pdir, "skills/usage/references/old.md")
        result = self.check()
        self.assertEqual(result.status, ct_doctor.WARN)
        self.assertIn("skills/usage/references/old.md", result.detail)
        self.assertNotIn(str(self.pdir), _output(result))

    def test_missing_file_is_named(self):
        self.install()
        (self.pdir / "skills/usage/SKILL.md").unlink()
        result = self.check()
        self.assertEqual(result.status, ct_doctor.WARN)
        self.assertIn("skills/usage/SKILL.md", result.detail)

    def test_extra_and_missing_are_both_named(self):
        self.install()
        (self.pdir / "plugin.yaml").unlink()
        _put(self.pdir, "stale.bak")
        result = self.check()
        self.assertIn("plugin.yaml", result.detail)
        self.assertIn("stale.bak", result.detail)

    def test_drift_detail_is_capped(self):
        # T1.5 review r1 MINOR 3: >DRIFT_MAX_PATHS extras summarize, not flood.
        self.install()
        for i in range(12):
            _put(self.pdir, f"extra{i:02d}.txt")
        result = self.check()
        self.assertEqual(result.status, ct_doctor.WARN)
        detail_before_cap = result.detail.split("(+")[0]
        self.assertIn("+2 more", result.detail)
        self.assertIn("extra00.txt", detail_before_cap)
        self.assertNotIn("extra10.txt", detail_before_cap)
        self.assertNotIn("extra11.txt", detail_before_cap)


class IgnoreTests(_Base):
    def test_bytecode_is_ignored(self):
        self.install()
        _put(self.pdir, "scripts/__pycache__/x.pyc")
        _put(self.pdir, "scripts/loose.pyc")
        _put(self.pdir, "scripts/loose.pyo")
        self.assertEqual(self.check().status, ct_doctor.PASS)

    def test_dev_caches_are_drift(self):
        for rel in (".ruff_cache/0/a", ".pytest_cache/v/b", ".mypy_cache/c"):
            with self.subTest(rel=rel):
                self.install()
                _put(self.pdir, rel)
                result = self.check()
                self.assertEqual(result.status, ct_doctor.WARN)
                self.assertIn(rel, result.detail)
                (self.pdir / rel).unlink()

    def test_manifest_never_reports_itself(self):
        self.install()
        _put(self.pdir, "stale.bak")
        self.assertNotIn("files.manifest", self.check().detail)


class ResolutionTests(_Base):
    def test_inspects_installed_dir_under_hermes_home(self):
        self.install()
        _put(self.pdir, "marker-only-installed.txt")
        result = self.check()
        self.assertEqual(result.status, ct_doctor.WARN)
        self.assertIn("marker-only-installed.txt", result.detail)

    def test_uninstalled_is_pass_note(self):
        result = self.check()
        self.assertEqual(result.status, ct_doctor.PASS)
        self.assertIn("plugin not installed", result.detail)


class SymlinkTests(_Base):
    # T4 Fable delta r1 MINOR 3/4: a symlinked plugin dir with no manifest
    # is a dev checkout install (PASS); with a manifest it is a real install
    # reached through a link (stow/dotfiles) and the drift diff must run.
    def test_symlinked_without_manifest_passes(self):
        target = self.home / "checkout" / "curated-thoughts"
        target.mkdir(parents=True)
        _put(target, "plugin.yaml")
        self.pdir.parent.mkdir(parents=True, exist_ok=True)
        self.pdir.symlink_to(target)
        result = self.check()
        self.assertEqual(result.status, ct_doctor.PASS)

    def test_symlinked_with_manifest_diff_runs(self):
        target = self.home / "checkout" / "curated-thoughts"
        target.mkdir(parents=True)
        for rel in SHIPPED:
            _put(target, rel)
        _put(target, "files.manifest",
             "# cti-shipped-manifest 0.16.0\n"
             + "".join(f"{rel}\n" for rel in sorted(SHIPPED)))
        _put(target, "extra.txt")
        self.pdir.parent.mkdir(parents=True, exist_ok=True)
        self.pdir.symlink_to(target)
        result = self.check()
        self.assertEqual(result.status, ct_doctor.WARN)
        self.assertIn("extra", _output(result))

    def test_symlinked_headerless_manifest_warns(self):
        # T4 delta r2 MINOR 3: a manifest file without the installer header
        # is drift even through a symlink — it is not a dev checkout shape.
        target = self.home / "checkout" / "curated-thoughts"
        target.mkdir(parents=True)
        _put(target, "files.manifest", "not-a-manifest\n")
        self.pdir.parent.mkdir(parents=True, exist_ok=True)
        self.pdir.symlink_to(target)
        result = self.check()
        self.assertEqual(result.status, ct_doctor.WARN)
        self.assertIn("usable", _output(result))


class ManifestNameTests(_Base):
    # T4 Fable r1 nit / delta r1 nit / delta r2 MINOR 1+6: manifest names are
    # compared byte-exact — the reader uses newline="" (no universal-newline
    # translation) and errors="surrogateescape", so a name containing \r (or
    # \x0c, U+2028, ...) is reported as drift, never split or normalized.
    def test_whitespace_name_is_not_normalized(self):
        _put(self.pdir, "padded")
        _put(self.pdir, "files.manifest",
             "# cti-shipped-manifest 0.16.0\n padded\n")
        result = self.check()
        self.assertEqual(result.status, ct_doctor.WARN)
        self.assertIn("missing", _output(result))

    @unittest.skipIf(os.name == "nt",
                     "Win32 forbids control characters in filenames")
    def test_cr_name_is_not_split_or_translated(self):
        # Discriminates split("\n") + newline="" from the old splitlines()
        # (T4 delta r3 MINOR 2 wording: byte-for-byte matching has TWO
        # directions — a name containing such bytes matches itself, no
        # phantom drift; a manifest differing only in such bytes, e.g. CRLF
        # line endings, is drift, no phantom agreement).
        name = "weird\rname"
        _put(self.pdir, name)
        _put(self.pdir, "files.manifest",
             "# cti-shipped-manifest 0.16.0\n" + name + "\n")
        result = self.check()
        self.assertEqual(result.status, ct_doctor.PASS)

    def test_crlf_manifest_is_drift_not_phantom_agreement(self):
        # T4 delta r3 MINOR 3: pins the second direction of the byte-for-byte
        # rule — a CRLF-terminated manifest must NOT silently agree with
        # LF-named files (universal newlines used to normalize it).
        _put(self.pdir, "scripts/ct_doctor.py")
        _put(self.pdir, "files.manifest",
             "# cti-shipped-manifest 0.16.0\r\n" + "\r\n".join(SHIPPED) + "\r\n")
        result = self.check()
        self.assertEqual(result.status, ct_doctor.WARN)
        self.assertIn("missing", _output(result))

    def test_non_utf8_name_matches_itself_and_prints(self):
        # T4 delta r3 MINOR 1+3: pins errors="surrogateescape" (reverting it
        # to "replace" fails this) and the isprintable() formatter escape —
        # the detail must survive a UTF-8 encode (no UnicodeEncodeError at
        # print time) and the name must not become phantom drift.
        # T3 resume nit: filesystems requiring valid UTF-8 names (macOS
        # APFS) reject \xff with EILSEQ, and on Windows os.fsdecode itself
        # raises UnicodeDecodeError (surrogatepass) — guard BOTH.
        mpath = self.pdir / "files.manifest"
        self.pdir.mkdir(parents=True, exist_ok=True)
        try:
            raw = os.fsdecode(b"bad\xffname")
            _put(self.pdir, raw)
        except (OSError, UnicodeDecodeError):
            self.skipTest("filesystem rejects non-UTF-8 filenames "
                          "(e.g. APFS, Win32)")
        with open(mpath, "wb") as fh:
            fh.write(b"# cti-shipped-manifest 0.16.0\nbad\xffname\n")
        result = self.check()
        self.assertEqual(result.status, ct_doctor.PASS)
        _output(result).encode("utf-8")

    def test_non_utf8_missing_name_is_repr_escaped(self):
        # T4 delta r3 MINOR 1: the same name in the manifest but ABSENT on
        # disk lands in "missing:" — with errors="surrogateescape" it used
        # to carry a lone surrogate past _has_control and crash the
        # human-format print. T3 resume nit: skipped on filesystems that
        # reject non-UTF-8 names (APFS).
        mpath = self.pdir / "files.manifest"
        self.pdir.mkdir(parents=True, exist_ok=True)
        try:
            # FS probe ONLY: the \xff name must stay ABSENT for the missing
            # branch, so the probe file is removed immediately after.
            _put(self.pdir, os.fsdecode(b"bad\xffname"))
            os.remove(self.pdir / os.fsdecode(b"bad\xffname"))
        except (OSError, UnicodeDecodeError):
            self.skipTest("filesystem rejects non-UTF-8 filenames "
                          "(e.g. APFS, Win32)")
        with open(mpath, "wb") as fh:
            fh.write(b"# cti-shipped-manifest 0.16.0\nbad\xffname\n")
        result = self.check()
        self.assertEqual(result.status, ct_doctor.WARN)
        out = _output(result)
        out.encode("utf-8")
        self.assertIn("missing", out)

    def test_unreadable_manifest_is_not_a_false_green(self):
        # T4 delta r3 MINOR 4; T3 resume MINOR 1: made files.manifest a
        # DIRECTORY instead of chmod 000 — root ignores mode bits, and a
        # root-run CI container would read the manifest fine and PASS. open()
        # on a directory raises IsADirectoryError (an OSError), lexists is
        # true, so the read-None-but-exists branch is exercised root-proof.
        self.install(manifest=True)
        os.remove(self.pdir / "files.manifest")
        os.mkdir(self.pdir / "files.manifest")
        result = self.check()
        self.assertEqual(result.status, ct_doctor.WARN)
        self.assertIn("no usable shipped-file manifest", _output(result))


class ExitContractTests(_Base):
    def test_exit_code_for(self):
        ok = ct_doctor.CheckResult("a", ct_doctor.PASS, "")
        warn = ct_doctor.CheckResult("install-drift", ct_doctor.WARN, "")
        self.assertEqual(ct_doctor.exit_code_for([ok]), 0)
        self.assertEqual(ct_doctor.exit_code_for([ok, warn]), 2)

    def _stub_other_checks(self):
        def passing(name):
            return ct_doctor.CheckResult(name, ct_doctor.PASS, "stub")

        stubs = {
            "find_sidecar": (None, None, "stub"),
            "_probe_sidecar": (passing("sidecar-mcp"), None),
        }
        for func in ("check_sidecar_binary", "check_sidecar_identity",
                     "check_brain_dir", "check_vault", "check_embedding",
                     "check_sidecar_env", "_check_registration",
                     "check_config_credentials", "check_import_preflight",
                     "check_version_compat", "check_registry_liveness"):
            stubs[func] = passing(func)
        for func, value in stubs.items():
            patcher = mock.patch.object(ct_doctor, func, return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = mock.patch.object(
            ct_doctor.ct_env, "resolve_brain_paths", return_value=None)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_install_drift_warn_alone_exits_2_in_json(self):
        self.install()
        _put(self.pdir, "stale.bak")
        self._stub_other_checks()
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = ct_doctor.cmd_check(json_output=True)
        self.assertEqual(code, 2)
        self.assertNotIn(SECRET, out.getvalue())
        data = json.loads(out.getvalue())
        self.assertEqual(
            [c["name"] for c in data["checks"] if c["status"] != "PASS"],
            ["install-drift"])


if __name__ == "__main__":
    unittest.main()
