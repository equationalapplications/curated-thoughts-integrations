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

            packages = {
                ident: (directory, data.get("package") or {})
                for ident, directory, data in ct_ci_manifest.discover_manifests(pristine)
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
            self.assertIn("walking the source tree", proc.stdout)

            manifest = home / ".hermes" / "plugins" / "curated-thoughts" / "files.manifest"
            actual = manifest.read_text(encoding="utf-8").splitlines()[1:]
            self.assertIn("plugin.yaml", expected)
            self.assertEqual(set(actual), expected)


if __name__ == "__main__":
    unittest.main()
