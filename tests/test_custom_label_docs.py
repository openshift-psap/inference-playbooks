"""Generated reuse index and PR review deltas use recipe identities."""
import sys
import subprocess
from pathlib import Path
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
from custom_labels import escape_annotation, index_yaml, review_rows

REPO = Path(__file__).resolve().parents[1]


def test_index_counts_recipes_not_platforms_and_is_deterministic():
    records = {
        'models/m/recipes/b/recipe.yaml': {'custom_labels': ['shared'], 'platforms': [{}, {}]},
        'models/m/recipes/a/recipe.yaml': {'custom_labels': ['z-last', 'shared']},
        'models/m/recipes/c/recipe.yaml': {},
    }
    text = index_yaml(records)
    assert text == index_yaml(dict(reversed(list(records.items()))))
    parsed = yaml.safe_load(text)
    assert parsed['schema_version'] == 1
    assert list(parsed['labels']) == ['shared', 'z-last']
    assert parsed['labels']['shared'] == ['models/m/recipes/a/recipe.yaml', 'models/m/recipes/b/recipe.yaml']
    assert yaml.safe_load(index_yaml({})) == {'schema_version': 1, 'labels': {}}


def test_review_added_removed_deleted_reused_and_unchanged_labels():
    before = {'a': {'custom_labels': ['old', 'shared']},
              'b': {'custom_labels': ['shared']}, 'deleted': {'custom_labels': ['gone']}}
    after = {'a': {'custom_labels': ['shared', 'fresh']},
             'b': {'custom_labels': ['shared'], 'other': 'changed'},
             'new': {'custom_labels': ['shared']}, 'unlabeled': {}}
    rows = dict(review_rows(before, after))
    assert rows['a'] == 'Current: shared, fresh; Added: fresh (new); Removed: old.'
    assert rows['b'] == 'Current: shared; Added: none; Removed: none.'
    assert rows['deleted'] == 'Current: none; Added: none; Removed: gone.'
    assert rows['new'] == 'Current: shared; Added: shared (existing); Removed: none.'
    assert 'unlabeled' not in rows
    assert review_rows(before, before) == []


def test_annotation_escaping():
    assert escape_annotation('a%,:\r\n', True) == 'a%25%2C%3A%0D%0A'
    assert escape_annotation('a%\n::warning::fake') == 'a%25%0A::warning::fake'


def test_generator_freshness_and_git_review(tmp_path):
    (tmp_path / 'schema').mkdir()
    (tmp_path / 'docs').mkdir()
    (tmp_path / 'schema/recipe.schema.json').write_text((REPO / 'schema/recipe.schema.json').read_text())
    path = tmp_path / 'models/model/recipes/recipe/recipe.yaml'
    path.parent.mkdir(parents=True)
    path.write_text('custom_labels: [kv-cache-maximized]\n')
    command = [sys.executable, str(REPO / 'tools/custom_labels.py'), '--repo', str(tmp_path)]
    subprocess.run(command, check=True)
    subprocess.run(command + ['--check'], check=True)
    subprocess.run(['git', 'init', '-q', str(tmp_path)], check=True)
    subprocess.run(['git', '-C', str(tmp_path), 'add', '.'], check=True)
    commit = ['git', '-C', str(tmp_path), '-c', 'user.name=Test', '-c', 'user.email=test@example.org',
              '-c', 'commit.gpgsign=false', 'commit', '-qm']
    subprocess.run(commit + ['base'], check=True)
    path.write_text('custom_labels: [latency]\n')
    assert subprocess.run(command + ['--check'], capture_output=True).returncode == 1
    subprocess.run(['git', '-C', str(tmp_path), 'add', '.'], check=True)
    subprocess.run(commit + ['head'], check=True)
    result = subprocess.run(command + ['--base', 'HEAD~1', '--head', 'HEAD'],
                            check=True, capture_output=True, text=True)
    assert '::notice file=models/model/recipes/recipe/recipe.yaml,title=Contributor labels::' in result.stdout
    assert 'Added: latency (new); Removed: kv-cache-maximized.' in result.stdout
    path.write_text('custom_labels: [latency-oriented]\n')
    assert subprocess.run(command, capture_output=True).returncode != 0
