import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
VALIDATOR = REPO / "tools" / "validate.py"


def git(directory: Path, *arguments: str) -> str:
    return subprocess.run(
        ["git", "-C", str(directory), *arguments],
        check=True,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    ).stdout.strip()


class ValidateModesTests(unittest.TestCase):
    profile_text = """\
schema_version: 1
profile_id: h200-r1
kind: hardware-profile
profile_revision: {revision}
accelerator_key: nvidia-h200-x8
accelerators:
  vendor: nvidia
  model: H200
  count_per_node: 8
correction_log:
  - revision: 1
    summary: Initial profile.
{correction}"""

    def make_repo(self) -> tuple[Path, Path, Path]:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        directory = Path(temp.name)
        shutil.copytree(REPO / "schema", directory / "schema")
        shutil.copytree(REPO / "engine-versions", directory / "engine-versions")
        git(directory, "init", "-q")
        git(directory, "config", "user.email", "test@example.com")
        git(directory, "config", "user.name", "Test User")
        profile = directory / "hardware-profiles" / "h200-r1.yaml"
        profile.parent.mkdir(parents=True)
        profile.write_text(self.profile_text.format(revision=1, correction=""), encoding="utf-8")
        model = directory / "models" / "glm" / "model.yaml"
        model.parent.mkdir(parents=True)
        model.write_text(
            "schema_version: 1\nmodel_id: glm\nname: GLM\nfamily: GLM\nquantizations:\n  - name: FP8\n",
            encoding="utf-8",
        )
        git(directory, "add", ".")
        git(directory, "commit", "-qm", "initial")
        return directory, profile, model

    def run_validator(self, directory: Path, *arguments: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(VALIDATOR), "--repo", str(directory), *arguments],
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )

    def test_working_tree_and_current_match_on_uncommitted_edit(self) -> None:
        directory, profile, _ = self.make_repo()
        # Uncommitted edit to hardware profile without a revision bump:
        # both working-tree spellings skip the Git-diff profile check and pass.
        profile.write_text(
            self.profile_text.format(revision=1, correction="").replace("Initial profile.", "Local edit."),
            encoding="utf-8",
        )
        wt = self.run_validator(directory, "--working-tree")
        cur = self.run_validator(directory, "--current")
        self.assertEqual(wt.returncode, 0, wt.stderr)
        self.assertEqual(cur.returncode, 0, cur.stderr)
        self.assertEqual(wt.stdout, cur.stdout)

        # Uncommitted schema error is caught identically by both spellings.
        profile.write_text("schema_version: 1\nprofile_id: broken\n", encoding="utf-8")
        wt_fail = self.run_validator(directory, "--working-tree")
        cur_fail = self.run_validator(directory, "--current")
        self.assertNotEqual(wt_fail.returncode, 0)
        self.assertEqual(wt_fail.returncode, cur_fail.returncode)
        self.assertEqual(wt_fail.stderr, cur_fail.stderr)

    def test_missing_mode_points_to_working_tree(self) -> None:
        directory, _, _ = self.make_repo()
        result = self.run_validator(directory)
        self.assertEqual(result.returncode, 2)
        self.assertIn("error: pass --working-tree", result.stderr)

    def test_conflicting_and_incomplete_modes_fail_clearly(self) -> None:
        directory, _, _ = self.make_repo()
        cases = [
            ("--working-tree", "--cached"),
            ("--current", "--cached"),
            ("--working-tree", "--base", "HEAD", "--head", "HEAD"),
            ("--current", "--base", "HEAD", "--head", "HEAD"),
            ("--working-tree", "--base", "HEAD"),
            ("--cached", "--head", "HEAD"),
            ("--cached", "--base", "HEAD", "--head", "HEAD"),
            ("--base", "HEAD"),
            ("--head", "HEAD"),
        ]
        for args in cases:
            with self.subTest(args=args):
                result = self.run_validator(directory, *args)
                self.assertEqual(result.returncode, 2, f"expected usage error for {args}: {result.stdout} {result.stderr}")

    def test_cached_and_base_head_still_check_hardware_profiles(self) -> None:
        directory, profile, _ = self.make_repo()
        base_sha = git(directory, "rev-parse", "HEAD")

        # Modify hardware profile without incrementing profile_revision or correction_log.
        profile.write_text(
            self.profile_text.format(revision=1, correction="").replace("count_per_node: 8", "count_per_node: 4"),
            encoding="utf-8",
        )
        git(directory, "add", str(profile))

        cached = self.run_validator(directory, "--cached")
        self.assertNotEqual(cached.returncode, 0)
        self.assertIn("hardware profile correction validation failed", cached.stderr)

        git(directory, "commit", "-qm", "unlogged profile edit")
        head_sha = git(directory, "rev-parse", "HEAD")

        ranged = self.run_validator(directory, "--base", base_sha, "--head", head_sha)
        self.assertNotEqual(ranged.returncode, 0)
        self.assertIn("hardware profile correction validation failed", ranged.stderr)

    def test_help_explains_working_tree_and_current_alias(self) -> None:
        directory, _, _ = self.make_repo()
        result = self.run_validator(directory, "--help")
        self.assertEqual(result.returncode, 0)
        self.assertIn("--working-tree", result.stdout)
        self.assertIn("--current", result.stdout)
        self.assertIn("uncommitted edits", " ".join(result.stdout.split()))


if __name__ == "__main__":
    unittest.main()
