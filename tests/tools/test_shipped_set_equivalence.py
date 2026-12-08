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
        dirty = subprocess.run(
            ["git", "-C", str(REPO), "status", "--porcelain",
             "--", "integrations/hermes"],
            capture_output=True, text=True, check=True,
        )
        if dirty.stdout.strip():
            self.skipTest(
                "dirty checkout; equivalence is defined against a clean tree")
        packages = {
            ident: (directory, data.get("package") or {})
            for ident, directory, data in ct_ci_manifest.discover_manifests(REPO)
        }
        source, package = packages["hermes"]
        # Expected is built from git ls-files + the package RULES — not from
        # rglob (T3 delta r2 MINOR 2): rglob includes gitignored files, so a
        # tree that "looks clean" via status --porcelain can still diverge.
        # This catches the real pin-1a divergence: a tracked file that the
        # package rules drop (or vice versa).
        out = subprocess.run(
            ["git", "-C", str(REPO), "ls-files", "--", "integrations/hermes"],
            capture_output=True, text=True, check=True,
        ).stdout.splitlines()
        prefix = "integrations/hermes/"
        tracked = {line[len(prefix):] for line in out if line.startswith(prefix)}

        import fnmatch

        def _rules_apply(rel: str) -> bool:
            if ct_ci_package._is_tool_cache(Path(rel).parts):
                return False
            exclude = package.get("exclude") or []
            if any(fnmatch.fnmatch(rel, pat) for pat in exclude if pat):
                return False
            include = package.get("include") or ["**"]
            return any(fnmatch.fnmatch(rel, pat) or pat == "**" for pat in include)

        tracked_rules_applied = {rel for rel in tracked if _rules_apply(rel)}
        rglob_set = {rel for _, rel in ct_ci_package._selected_files(source, package)}
        self.assertIn("plugin.yaml", rglob_set)
        self.assertEqual(tracked_rules_applied, rglob_set)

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
