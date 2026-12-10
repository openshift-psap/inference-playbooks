#!/usr/bin/env python3
"""Surface schema changes carried by model recipe PRs in CI checks.

Forge evidence import validates a candidate against the trusted ``main`` tools
and schemas. A recipe PR that also edits ``schema/`` can therefore pass recipe
validation and still fail import. This check makes that dependency explicit: it
compares the tested merge against its actual base parent, reports every schema
change in the check summary and file annotations, and fails only when the same
comparison also changes model recipes.
"""

from __future__ import annotations

import argparse
import html
import os
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote

from recipe_evidence import changed_paths

SCHEMA_ROOT = "schema"
RECIPE_PATTERN = re.compile(r"^models/[^/]+/recipes(?:/|$)")
MODEL_PATTERN = re.compile(r"^models/[^/]+/model\.yaml$")
REPOSITORY_PATTERN = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")

STATUS_LABELS = {
    "A": "Added",
    "C": "Copied",
    "D": "Deleted",
    "M": "Modified",
    "R": "Renamed",
    "T": "Type changed",
    "U": "Unmerged",
}


@dataclass(frozen=True)
class PathChange:
    """One name-status row from Git, including rename/copy source paths."""

    status: str
    path: str
    previous: str | None = None

    @property
    def kind(self) -> str:
        return self.status[0]

    @property
    def label(self) -> str:
        return STATUS_LABELS.get(self.kind, "Changed")


@dataclass(frozen=True)
class Comparison:
    """Schema and model-recipe changes between two revisions."""

    schema: tuple[PathChange, ...]
    recipes: tuple[PathChange, ...]

    @property
    def blocks(self) -> bool:
        """Schema changes block only when model recipes change in the same diff."""
        return bool(self.schema and self.recipes)


def parse_changes(rows: list[tuple[str, list[str]]]) -> tuple[PathChange, ...]:
    """Expand Git name-status rows into per-path changes."""
    changes = []
    for status, paths in rows:
        if status.startswith(("R", "C")):
            if len(paths) != 2:
                raise ValueError(f"malformed {status} row: {paths}")
            changes.append(PathChange(status, paths[1], paths[0]))
            continue
        for path in paths:
            changes.append(PathChange(status, path))
    return tuple(changes)


def is_schema(change: PathChange) -> bool:
    """Treat a move into or out of schema/ as a schema change."""
    return any(
        path.startswith(f"{SCHEMA_ROOT}/")
        for path in (change.previous, change.path)
        if path
    )


def is_recipe(change: PathChange) -> bool:
    """Count model metadata and any file below a recipe as recipe changes."""
    return any(
        RECIPE_PATTERN.match(path) or MODEL_PATTERN.match(path)
        for path in (change.previous, change.path)
        if path
    )


def compare(repo: Path, base: str, head: str, cached: bool = False) -> Comparison:
    """Classify the comparison for recipe and schema changes."""
    changes = parse_changes(changed_paths(repo, base, head, cached))
    return Comparison(
        schema=tuple(change for change in changes if is_schema(change)),
        recipes=tuple(change for change in changes if is_recipe(change)),
    )


def resolve_revision(repo: Path, revision: str) -> str:
    """Resolve a revision to a commit so generated links remain valid."""
    result = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "--verify", f"{revision}^{{commit}}"],
        check=True,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    return result.stdout.strip()


def blob_url(repository: str, revision: str, path: str) -> str:
    """Return a stable source link for a path at one revision."""
    return (
        f"https://github.com/{repository}/blob/"
        f"{quote(revision, safe='')}/{quote(path, safe='/')}"
    )


def compare_url(repository: str, base: str, head: str) -> str:
    """Return the full diff for the tested comparison."""
    return (
        f"https://github.com/{repository}/compare/"
        f"{quote(base, safe='')}...{quote(head, safe='')}"
    )


def display_path(path: str) -> str:
    """Render a path safely inside a Markdown table cell."""
    return html.escape(path).replace("|", "&#124;")


def change_cell(change: PathChange, repository: str, base: str, head: str) -> str:
    """Render the schema path column, linking rename sources and destinations."""
    if change.kind == "R" and change.previous:
        labels = [
            f"<code>{display_path(change.previous)}</code>",
            f"<code>{display_path(change.path)}</code>",
        ]
        if not repository:
            return " → ".join(labels)
        return " → ".join(
            [
                f"[{labels[0]}]({blob_url(repository, base, change.previous)})",
                f"[{labels[1]}]({blob_url(repository, head, change.path)})",
            ]
        )
    revision = base if change.kind == "D" else head
    label = f"<code>{display_path(change.path)}</code>"
    if not repository:
        return label
    return f"[{label}]({blob_url(repository, revision, change.path)})"


def summary_markdown(
    comparison: Comparison, repository: str, base: str, head: str
) -> str:
    """Build the GitHub check summary for the detected changes."""
    lines = ["## Recipe schema changes", ""]
    if comparison.blocks:
        lines += [
            "❌ **Schema changes accompany model recipe changes.**",
            "",
            "Forge evidence import validates this recipe against the trusted "
            "`main` tools and `schema/`. This PR can pass recipe checks and still "
            "fail import because it carries schema changes that are not on "
            "trusted `main`.",
            "",
            "Move the schema files below into a separate schema-only PR, merge "
            "that PR into trusted `main`, and update this PR. This check passes "
            "once the comparison no longer changes `schema/`.",
        ]
    elif comparison.schema:
        lines += [
            "ℹ️ **Schema-only change; no model recipe changes detected.**",
            "",
            "Schema-only prerequisite PRs are allowed. Merge this change into "
            "trusted `main` before opening a recipe PR that depends on it; a "
            "recipe PR that also carries these schema changes will fail this "
            "check and may fail Forge evidence import.",
        ]
    else:
        lines += [
            "✅ **No schema changes detected.**",
            "",
            "This comparison does not change files under `schema/`.",
        ]
        if comparison.recipes:
            lines.append(
                "This model recipe PR can proceed without a separate schema "
                "prerequisite."
            )
        else:
            lines.append("No model recipe changes were detected either.")
        return "\n".join(lines) + "\n"

    lines += ["", "| Status | Schema file | Review |", "| --- | --- | --- |"]
    diff = compare_url(repository, base, head) if repository else ""
    for change in comparison.schema:
        cell = change_cell(change, repository, base, head)
        review = f"[diff]({diff})" if diff else "local diff"
        lines.append(f"| {change.label} | {cell} | {review} |")
    if repository:
        lines += ["", f"[Full comparison]({compare_url(repository, base, head)})"]
    return "\n".join(lines) + "\n"


def escape_annotation(value: str, property_value: bool = False) -> str:
    """Escape GitHub workflow command data without altering display text."""
    value = value.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
    if property_value:
        return value.replace(":", "%3A").replace(",", "%2C")
    return value


def publish(comparison: Comparison, repository: str, base: str, head: str) -> int:
    """Write the check summary, annotations, and console status."""
    summary = summary_markdown(comparison, repository, base, head)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with Path(os.environ["GITHUB_STEP_SUMMARY"]).open("a") as output:
            output.write(summary)
    print(summary, end="")

    if not comparison.schema:
        print("No schema changes detected in this comparison.")
        return 0

    level = "error" if comparison.blocks else "notice"
    if comparison.blocks:
        message = (
            "Schema change in a model recipe PR. Merge this change into trusted "
            "main separately before Forge evidence import can proceed."
        )
    else:
        message = (
            "Schema-only change. Merge it into trusted main before a dependent "
            "recipe PR is imported."
        )
    for change in comparison.schema:
        path = change.path if change.kind != "D" else change.previous or change.path
        print(
            f"::{level} file={escape_annotation(path, True)},"
            f"title=Recipe schema changes::{escape_annotation(message)}"
        )

    if comparison.blocks:
        print(
            f"Schema changes found alongside model recipe changes "
            f"({len(comparison.schema)} schema file(s), "
            f"{len(comparison.recipes)} recipe change(s)).",
            file=sys.stderr,
        )
        return 1
    print(
        f"Schema-only changes detected ({len(comparison.schema)} file(s)); "
        "no model recipe changes."
    )
    return 0


def main() -> int:
    """Run the recipe-schema-change check."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, default=Path.cwd())
    parser.add_argument("--base", default="HEAD")
    parser.add_argument("--head", default="HEAD")
    parser.add_argument(
        "--repository",
        default=os.environ.get("GITHUB_REPOSITORY", ""),
        help="GitHub owner/repo used for source and diff links",
    )
    parser.add_argument(
        "--cached",
        action="store_true",
        help="compare the staged index with --base instead of a head commit",
    )
    arguments = parser.parse_args()
    repository = arguments.repository.strip()
    if repository and (
        not REPOSITORY_PATTERN.fullmatch(repository)
        or any(part in (".", "..") for part in repository.split("/"))
    ):
        parser.error("--repository must be a GitHub owner/repo identity")

    repo = arguments.repo.resolve()
    try:
        base = resolve_revision(repo, arguments.base)
        head = resolve_revision(repo, arguments.head)
    except subprocess.CalledProcessError as error:
        parser.error(f"cannot resolve comparison revision: {error}")

    comparison = compare(repo, base, head, arguments.cached)
    return publish(comparison, repository, base, head)


if __name__ == "__main__":
    raise SystemExit(main())
