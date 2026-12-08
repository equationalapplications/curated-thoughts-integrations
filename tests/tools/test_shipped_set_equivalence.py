"""A real install and the release tarball agree on the shipped set (issue #134)."""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "tools"))

import ct_ci_manifest  # noqa: E402
import ct_ci_package  # noqa: E402


@unittest.skipIf(os.name == "nt", "install.sh needs a POSIX shell")
@unittest.skipUnless(shutil.which("git"), "git is required to build the fixtures")
class TestShippedSetEquivalence(unittest.TestCase):
    def test_install_manifest_matches_packaged_files(self):
        self._run_install_and_compare(make_git_repo=False)

    def test_git_checkout_install_matches_packaged_files(self):
        # Owner pin 1a, git leg: a CLONE install's manifest (git ls-files
        # after the installer's own filtering) equals the packaged set. The
        # fixture equals the tarball by construction, so the real-repo
        # divergence check lives in
        # test_real_repo_tracked_set_matches_packaged_files.
        self._run_install_and_compare(make_git_repo=True)

    def test_real_repo_tracked_set_matches_packaged_files(self):
        # Owner pin 1a, the divergence pin 1a is actually about: a file
        # TRACKED in the real repo that integration.yaml's package rules
        # would drop from the tarball (or vice versa) breaks clone/tarball
        # equivalence; the fixture-based tests cannot see it.
        prefix = "integrations/hermes/"
        st = subprocess.run(
            ["git", "-C", str(REPO), "status", "--porcelain", "-z",
             "--", "integrations/hermes"],
            capture_output=True, text=True, check=True,
        )
        # When CI is set to a truthy value (anything but empty, "0" or
        # "false") the guards FAIL on a dirty or non-cache-ignored tree;
        # otherwise they skip (T3 delta r7 MINOR 1, tightened per delta r8
        # MINOR 2).
        enforce = os.environ.get("CI", "").lower() not in ("", "0", "false")
        # Bytecode caches created by running the tests are untracked but are
        # never clean-tree-relevant: they are filtered on BOTH sides
        # (T3 delta r4 MAJOR 1 — the check must not skip on a tree where
        # Python has run). Entries are -z fields: paths are exact, no
        # quoting, so use entry[3:]/line[3:] verbatim (T3 delta r7 MINOR 2).
        # Any other change means the tree cannot vouch for the tracked set
        # and the test skips locally (fails under CI, see the CI= check
        # above); a rename's second NUL field (the old path) is consumed
        # and skipped.
        dirty = []
        entries = [e for e in st.stdout.split("\0") if e]
        i = 0
        while i < len(entries):
            line = entries[i]
            code, path = line[:2], line[3:]
            is_dir = path.endswith("/")
            rel = path.rstrip("/").removeprefix(prefix)
            parts = Path(rel).parts
            if is_dir:
                cache = ct_ci_package._is_tool_cache(parts + ("x",))
            else:
                cache = ct_ci_package._is_tool_cache(parts)
            if not cache:
                dirty.append(path)
            if "R" in code or "C" in code:
                i += 1  # consume the rename's old-path field
            i += 1
        if dirty:
            if enforce:
                self.fail(
                    f"dirty checkout (non-cache changes): {dirty[:3]}; CI must "
                    "enforce shipped-set equivalence on a clean tree")
            self.skipTest(
                f"dirty checkout (non-cache changes): {dirty[:3]}; equivalence "
                "is defined against a clean tree")
        packages = {
            ident: (directory, data.get("package") or {})
            for ident, directory, data in ct_ci_manifest.discover_manifests(REPO)
        }
        source, package = packages["hermes"]
        # Expected is built from git ls-files + the SAME rule implementation
        # the packager uses (T3 delta r2 items 2-3): `_rules_accept` was
        # extracted from `_selected_files` so both sides share one code path,
        # and the test-side copy (which silently diverged on the exclude
        # substring branch) is gone.
        out = subprocess.run(
            ["git", "-C", str(REPO), "ls-files", "--", "integrations/hermes"],
            capture_output=True, text=True, check=True,
        ).stdout.splitlines()
        tracked = {line[len(prefix):] for line in out if line.startswith(prefix)}

        # A gitignored non-cache file (a local .env, .venv/, build/) is in
        # rglob but not tracked — equivalence is defined against a tree whose
        # ignored entries are all caches; skip on anything else (delta r2
        # item 2) rather than fail on machines that "look clean". Entries are
        # parsed with -z (no C-style quoting, T3 delta r4 MINOR 4), and a
        # COLLAPSED ignored directory entry ("!! …/__pycache__/") is tested as
        # a parent so cache dirs count as caches and never trigger the skip
        # (T3 delta r4 MAJOR 1).
        ignored_raw = subprocess.run(
            ["git", "-C", str(REPO), "status", "--porcelain", "--ignored",
             "-z", "--", "integrations/hermes"],
            capture_output=True, text=True, check=True,
        ).stdout
        for entry in ignored_raw.split("\0"):
            if not entry.startswith("!! "):
                continue
            rel = entry[3:]
            is_dir = rel.endswith("/")
            rel = rel.rstrip("/").removeprefix(prefix)
            if not rel:
                continue
            parts = Path(rel).parts
            if is_dir:
                cache = ct_ci_package._is_tool_cache(parts + ("x",))
            else:
                cache = ct_ci_package._is_tool_cache(parts)
            if not cache:
                if enforce:
                    self.fail(
                        f"gitignored non-cache entry present: {rel}; CI must "
                        "enforce shipped-set equivalence on a clean tree")
                self.skipTest(
                    f"gitignored non-cache entry present: {rel}; equivalence "
                    "is defined against a tree whose ignored entries are all caches")

        tracked_rules_applied = {
            rel for rel in tracked
            if ct_ci_package._rules_accept(Path(rel).parts, rel, package)
        }
        rglob_set = {rel for _, rel in ct_ci_package._selected_files(source, package)}
        self.assertIn("plugin.yaml", rglob_set)
        self.assertEqual(tracked_rules_applied, rglob_set)
        # INVARIANT (T3 delta r5 M2): package.exclude must never drop a
        # tracked non-cache file — the checkout leg (closed cache list only)
        # and the tarball leg (rules) would silently diverge. See
        # docs/spec-hermes-plugin-v0.md §6.
        tracked_cache_filtered = {
            rel for rel in tracked
            if not ct_ci_package._is_tool_cache(Path(rel).parts)
        }
        self.assertEqual(
            tracked_cache_filtered, tracked_rules_applied,
            "package include/exclude rules dropped a tracked non-cache file — "
            "checkout and tarball installs would diverge (see §6)")

    def _run_install_and_compare(self, make_git_repo):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            pristine = tmp / "pristine"
            pristine.mkdir()
            archive = tmp / "head.tar"
            subprocess.run(
                ["git", "-C", str(REPO), "archive", "-o", str(archive),
                 "HEAD", "integrations/hermes"],
                check=True,
            )
            shutil.unpack_archive(str(archive), str(pristine), "tar")

            # The fixture is built from `git archive HEAD`: uncommitted edits
            # to install.sh (or any shipped file) are NOT exercised by this
            # suite locally — commit before relying on it (T4 Fable r1 MINOR
            # 6). CI always runs on a clean checkout, so CI runs see HEAD.

            if make_git_repo:
                # Turn the extracted tree into a real checkout (tracked files,
                # working tree clean) so the installer takes the git path.
                # Git config is fully isolated (T3 delta r1 MINOR 3): a global
                # core.excludesFile could leave a shipped file untracked and
                # fail this test only on one machine; hooks (gitleaks) would
                # reject the fake-key fixtures outright.
                git_env = dict(os.environ)
                git_env["GIT_CONFIG_GLOBAL"] = "/dev/null"
                git_env["GIT_CONFIG_NOSYSTEM"] = "1"
                repo_root = tmp / "checkout"
                (repo_root / "integrations").mkdir(parents=True)
                shutil.move(str(pristine / "integrations" / "hermes"),
                            str(repo_root / "integrations" / "hermes"))
                shutil.rmtree(pristine)
                subprocess.run(
                    ["git", "-C", str(repo_root), "init", "-q"],
                    env=git_env, check=True)
                subprocess.run(
                    ["git", "-C", str(repo_root), "add", "-A"],
                    env=git_env, check=True)
                subprocess.run(
                    ["git", "-C", str(repo_root),
                     "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                     "-c", "commit.gpgsign=false",
                     "commit", "-qm", "fixture"],
                    env=git_env, check=True)

            packages = {
                ident: (directory, data.get("package") or {})
                for ident, directory, data in ct_ci_manifest.discover_manifests(pristine if not make_git_repo else repo_root)
            }
            source, package = packages["hermes"]
            expected = {rel for _, rel in ct_ci_package._selected_files(source, package)}

            home = tmp / "home"
            env = {
                "PATH": os.environ["PATH"],
                "HOME": str(home),
                "HERMES_HOME": str(home / ".hermes"),
                # Keep git from finding a repository above the temp dir.
                "GIT_CEILING_DIRECTORIES": str(tmp.resolve()),
            }
            proc = subprocess.run(
                ["bash", str(source / "scripts" / "install.sh")],
                env=env, capture_output=True, text=True, timeout=120,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            if make_git_repo:
                # The git gate (`ls-files --error-unmatch plugin.yaml`) must
                # have been taken, not the walk fallback.
                self.assertNotIn("walking the source tree", proc.stdout)
            else:
                self.assertIn("walking the source tree", proc.stdout)

            manifest = home / ".hermes" / "plugins" / "curated-thoughts" / "files.manifest"
            actual = manifest.read_text(encoding="utf-8").splitlines()[1:]
            self.assertIn("plugin.yaml", expected)
            self.assertEqual(set(actual), expected)


if __name__ == "__main__":
    unittest.main()
