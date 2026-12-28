"""``--to`` is a guard: it verifies the source checkout and never moves it."""

import json
import shutil

import pytest

from scripts.module_upgrade import main
from scripts.tests.test_three_way_apply import commit, fixtures, git

MODES = [
    [],
    ["--three-way-plan"],
    ["--apply-safe"],
    ["--apply-three-way"],
    ["--apply-three-way", "--accept-reviewed", "audit"],
]


def released(tmp_path):
    """A source one commit ahead of the client's baseline, tagged as a release."""
    source, client = fixtures(tmp_path)
    helper = source / "apps" / "audit" / "helper.py"
    helper.write_text(helper.read_text().replace("# original 60", "# upstream 60"))
    commit(source, "upstream")
    git(
        source,
        "-c",
        "user.name=Tests",
        "-c",
        "user.email=tests@example.test",
        "tag",
        "-a",
        "v1.0.0",
        "-m",
        "release",
    )
    return source, client


def run(source, client, *extra):
    return main(["--source", str(source), "--project", str(client), *extra])


def snapshot(root):
    """Every byte, including .git, so index refreshes and checkouts are caught."""
    return {p.relative_to(root): p.read_bytes() for p in root.rglob("*") if p.is_file()}


@pytest.mark.parametrize("form", ["tag", "sha", "short_sha"])
@pytest.mark.parametrize("mode", MODES)
def test_matching_release_behaves_as_without_to_and_reports_it(tmp_path, capsys, form, mode):
    source, client = released(tmp_path)
    head = git(source, "rev-parse", "HEAD")
    ref = {"tag": "v1.0.0", "sha": head, "short_sha": head[:12]}[form]
    pristine = tmp_path / "pristine"
    shutil.copytree(client, pristine)

    def reset():
        # A fresh copy at the same path: apply-safe keeps source mtimes and these
        # edits keep file sizes, so ``git checkout`` can miss the change.
        shutil.rmtree(client)
        shutil.copytree(pristine, client)

    assert run(source, client, *mode) == 0
    plain_text = capsys.readouterr().out
    plain_files = snapshot(client / "apps")
    reset()
    assert run(source, client, *mode, "--json") == 0
    plain = json.loads(capsys.readouterr().out)
    reset()

    assert run(source, client, *mode, "--to", ref) == 0
    assert capsys.readouterr().out == f"Source release: {ref} (commit {head})\n{plain_text}"
    assert snapshot(client / "apps") == plain_files
    reset()
    assert run(source, client, *mode, "--to", ref, "--json") == 0
    result = json.loads(capsys.readouterr().out)
    assert result == plain | {"requested_ref": ref, "resolved_commit": head}
    assert "requested_ref" not in plain and "resolved_commit" not in plain


@pytest.mark.parametrize(
    ("problem", "message"),
    [
        ("other_head", "different commit"),
        ("modified", "uncommitted or untracked"),
        ("untracked", "uncommitted or untracked"),
        ("ignored", "differ from the commit"),
        ("unknown", "Unknown ref"),
        ("option_like", "Unknown ref"),
        ("no_git", "Git checkout root"),
        ("nested", "Git checkout root"),
    ],
)
@pytest.mark.parametrize("mode", [MODES[0], MODES[3]])
def test_unverifiable_release_is_refused_without_writes(tmp_path, capsys, problem, message, mode):
    source, client = released(tmp_path)
    tagged = git(source, "rev-parse", "v1.0.0^{commit}")
    ref = "v1.0.0"
    if problem == "other_head":
        (source / "NEXT.md").write_text("after the release\n")
        commit(source, "after release")
    elif problem == "modified":
        (source / "apps" / "audit" / "helper.py").write_text("# local edit\n")
    elif problem == "untracked":
        (source / "stray.txt").write_text("stray\n")
    elif problem == "ignored":
        (source / ".git" / "info" / "exclude").write_text("local_*.py\n")
        (source / "apps" / "audit" / "local_override.py").write_text("IGNORED = True\n")
    elif problem == "unknown":
        ref = "v9.9.9"
    elif problem == "option_like":
        ref = "--all"
    elif problem == "no_git":
        (source / ".git").rename(tmp_path / "moved-git")
    elif problem == "nested":
        (source / ".git").rename(tmp_path / ".git")
    head = None
    if problem == "other_head":
        head = git(source, "rev-parse", "HEAD")
    source_before, client_before = snapshot(source), snapshot(client)

    assert run(source, client, *mode, f"--to={ref}", "--json") == 1
    output = capsys.readouterr()
    assert output.out == ""
    assert message in output.err
    if problem == "other_head":
        assert tagged in output.err and head in output.err
        assert f"git -C {source} checkout v1.0.0" in output.err
    assert snapshot(client) == client_before
    assert snapshot(source) == source_before
