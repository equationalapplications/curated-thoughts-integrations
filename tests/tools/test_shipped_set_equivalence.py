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
class TestShippedSetEquivalence(unittest.TestCase):
    def test_install_manifest_matches_packaged_files(self):
        self._run_install_and_compare(make_git_repo=False)

    def test_git_checkout_install_matches_packaged_files(self):
        # T3 review r1 MINOR 4 (owner pin 1a): the GIT path must agree with
        # the tarball set too — a clone install takes `git ls-files`.
        self._run_install_and_compare(make_git_repo=True)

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
                repo_root = tmp / "checkout"
                (repo_root / "integrations").mkdir(parents=True)
                shutil.move(str(pristine / "integrations" / "hermes"),
                            str(repo_root / "integrations" / "hermes"))
                shutil.rmtree(pristine)
                subprocess.run(
                    ["git", "-C", str(repo_root), "init", "-q"], check=True)
                subprocess.run(
                    ["git", "-C", str(repo_root), "add", "-A"], check=True)
                subprocess.run(
                    ["git", "-C", str(repo_root),
                     # The global gitleaks pre-commit hook rejects the fixture
                     # tree: it ships literal fake-key shapes for the doctor
                     # redaction tests. Hooks are irrelevant to this fixture.
                     "-c", "core.hooksPath=/dev/null",
                     "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                     "-c", "commit.gpgsign=false",
                     "commit", "-qm", "fixture"], check=True)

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
