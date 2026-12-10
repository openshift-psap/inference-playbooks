import io
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

import yaml

from schema_changes import (
    compare,
    escape_annotation,
    publish,
    summary_markdown,
)

REPO = Path(__file__).resolve().parents[1]
TOOL = REPO / "tools" / "schema_changes.py"


def git(directory, *arguments):
    return subprocess.run(
        ["git", "-C", str(directory), *arguments],
        check=True,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    ).stdout.strip()


class SchemaChangesTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.repo = Path(self.temp.name)
        git(self.repo, "init", "-q", "-b", "main")
        git(self.repo, "config", "user.email", "test@example.com")
        git(self.repo, "config", "user.name", "Test User")
        self.write("schema/recipe.schema.json", '{"title": "base"}\n')
        self.write("schema/model.schema.json", '{"title": "base"}\n')
        self.write("schema/old.schema.json", '{"title": "old"}\n')
        self.write("schema/leaving.json", '{"title": "leaving"}\n')
        self.write("docs/outside.json", '{"title": "outside"}\n')
        self.write("models/demo/model.yaml", "model_id: demo\n")
        self.write(
            "models/demo/recipes/demo/recipe.yaml",
            "recipe_id: demo\n",
        )
        self.commit("base")
        self.base = git(self.repo, "rev-parse", "HEAD")
        git(self.repo, "checkout", "-qb", "pr")

    def write(self, path, text):
        target = self.repo / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)

    def commit(self, message):
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-qm", message)
        return git(self.repo, "rev-parse", "HEAD")

    def compare(self):
        return compare(self.repo, self.base, git(self.repo, "rev-parse", "HEAD"))

    def run_tool(self, head, *arguments):
        return subprocess.run(
            [
                sys.executable,
                str(TOOL),
                "--repo",
                str(self.repo),
                "--base",
                self.base,
                "--head",
                head,
                *arguments,
            ],
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )

    def test_recipe_only_change_reports_no_schema_changes(self):
        self.write(
            "models/demo/recipes/demo/recipe.yaml",
            "recipe_id: demo\nserving:\n  model: demo\n",
        )
        self.commit("recipe only")
        comparison = self.compare()
        self.assertTrue(comparison.recipes)
        self.assertEqual(comparison.schema, ())
        self.assertFalse(comparison.blocks)
        self.assertIn("No schema changes detected.", summary_markdown(
            comparison, "owner/repo", self.base, "head"
        ))
        self.assertIn("model recipe PR", summary_markdown(
            comparison, "owner/repo", self.base, "head"
        ))

    def test_schema_only_change_is_visible_and_passes(self):
        self.write("schema/recipe.schema.json", '{"title": "changed"}\n')
        self.write("schema/added.schema.json", "{}\n")
        self.commit("schema only")
        comparison = self.compare()
        self.assertEqual(comparison.recipes, ())
        self.assertEqual(
            sorted((change.kind, change.path) for change in comparison.schema),
            [("A", "schema/added.schema.json"),
             ("M", "schema/recipe.schema.json")],
        )
        self.assertFalse(comparison.blocks)
        summary = summary_markdown(comparison, "owner/repo", "base", "head")
        self.assertIn("Schema-only change", summary)
        self.assertIn("schema/added.schema.json", summary)

    def test_recipe_and_schema_changes_block_with_all_statuses(self):
        self.write("schema/recipe.schema.json", '{"title": "changed"}\n')
        self.write("schema/added.schema.json", "{}\n")
        (self.repo / "schema/model.schema.json").unlink()
        git(self.repo, "mv", "schema/old.schema.json", "schema/renamed.schema.json")
        self.write(
            "models/demo/recipes/demo/recipe.yaml",
            "recipe_id: demo\nserving:\n  model: demo\n",
        )
        head = self.commit("recipe with schema")
        comparison = self.compare()
        self.assertTrue(comparison.blocks)
        self.assertIn(("R", "schema/renamed.schema.json", "schema/old.schema.json"),
                      [(change.kind, change.path, change.previous)
                       for change in comparison.schema])
        self.assertIn(("D", "schema/model.schema.json", None),
                      [(change.kind, change.path, change.previous)
                       for change in comparison.schema])
        summary = summary_markdown(comparison, "owner/repo", self.base, head)
        self.assertIn("Schema changes accompany model recipe changes", summary)
        self.assertIn("schema/old.schema.json", summary)
        self.assertIn("schema/renamed.schema.json", summary)
        self.assertIn("schema/model.schema.json", summary)
        self.assertIn("compare/", summary)
        result = self.run_tool(head, "--repository", "owner/repo")
        self.assertEqual(result.returncode, 1)
        self.assertIn("::error file=schema/model.schema.json", result.stdout)

    def test_renames_into_and_out_of_schema_are_detected(self):
        git(self.repo, "mv", "docs/outside.json", "schema/entered.json")
        git(self.repo, "mv", "schema/leaving.json", "docs/left.json")
        self.commit("move schema files")
        comparison = self.compare()
        self.assertEqual(
            sorted(change.path for change in comparison.schema),
            ["docs/left.json", "schema/entered.json"],
        )
        self.assertFalse(comparison.blocks)

    def test_model_metadata_change_counts_as_recipe_change(self):
        self.write("schema/recipe.schema.json", '{"title": "changed"}\n')
        self.write("models/demo/model.yaml", "model_id: demo\nname: Demo\n")
        self.commit("schema and model metadata")
        comparison = self.compare()
        self.assertTrue(comparison.recipes)
        self.assertTrue(comparison.blocks)

    def test_publish_writes_summary_and_file_level_errors(self):
        self.write("schema/recipe.schema.json", '{"title": "changed"}\n')
        self.write(
            "models/demo/recipes/demo/recipe.yaml",
            "recipe_id: demo\nserving:\n  model: demo\n",
        )
        head = self.commit("recipe with schema")
        summary = self.repo / "summary.md"
        with patch.dict(os.environ, {"GITHUB_STEP_SUMMARY": str(summary)}):
            stdout, stderr = io.StringIO(), io.StringIO()
            with redirect_stdout(stdout), redirect_stderr(stderr):
                code = publish(
                    self.compare(), "owner/repo", self.base, head
                )
        self.assertEqual(code, 1)
        self.assertIn("Schema changes accompany", summary.read_text())
        self.assertIn("::error file=schema/recipe.schema.json", stdout.getvalue())
        self.assertIn("1 schema file(s)", stderr.getvalue())

    def test_local_output_has_no_broken_github_links(self):
        self.write("schema/recipe.schema.json", '{"title": "changed"}\n')
        self.commit("schema only")
        summary = summary_markdown(self.compare(), "", "base", "head")
        self.assertNotIn("github.com", summary)
        self.assertIn("local diff", summary)

    def test_summary_escapes_markdown_table_delimiters(self):
        self.write("schema/a|b.schema.json", "{}\n")
        head = self.commit("pipe in filename")
        summary = summary_markdown(
            self.compare(), "owner/repo", self.base, head
        )
        self.assertIn("a&#124;b.schema.json", summary)
        self.assertNotIn("a|b.schema.json", summary)

    def test_annotation_escaping_preserves_display_text(self):
        self.assertEqual(
            escape_annotation("schema/a,b:c%d\n.json", True),
            "schema/a%2Cb%3Ac%25d%0A.json",
        )
        self.assertEqual(escape_annotation("a,b:c\n", False), "a,b:c%0A")

    def test_cli_rejects_invalid_repository_identity(self):
        self.write("schema/recipe.schema.json", '{"title": "changed"}\n')
        head = self.commit("schema only")
        for repository in ["owner", "../repo", "owner/repo/extra", ""]:
            with self.subTest(repository=repository):
                result = self.run_tool(head, "--repository", repository)
                expected = 0 if repository == "" else 2
                self.assertEqual(result.returncode, expected)
        result = self.run_tool(head, "--repository", "owner/repo")
        self.assertEqual(result.returncode, 0)
        self.assertIn("::notice", result.stdout)
        self.assertIn("Schema-only", result.stdout)

    def test_required_job_runs_schema_gate_after_earlier_failures(self):
        workflow = yaml.safe_load(
            (REPO / ".github/workflows/recipe-evidence.yml").read_text()
        )
        steps = workflow["jobs"]["hardware-profiles"]["steps"]
        step = next(
            step for step in steps
            if step.get("name") == "Recipe schema changes"
        )
        self.assertIn("always()", step["if"])
        self.assertIn("steps.comparison.outcome == 'success'", step["if"])
        self.assertIn("tools/schema_changes.py", step["run"])
        self.assertEqual(
            step["env"]["BASE"], "${{ steps.comparison.outputs.base }}"
        )


if __name__ == "__main__":
    unittest.main()
