"""``--to`` is a guard: it verifies the source checkout and never moves it."""

import json
import os
import shutil
import subprocess

import pytest

from scripts import module_upgrade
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
        ("modified", "apps/audit/helper.py (modified)"),
        ("untracked", "stray.txt (untracked)"),
        ("ignored", "apps/audit/local_override.py (not in the commit)"),
        ("unknown", "Unknown ref"),
        ("option_like", "A ref must not start with '-': --all"),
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
        assert f"git -C {source} checkout --detach {tagged}" in output.err
    else:
        assert "checkout" not in output.err.replace("Git checkout root", "").replace(
            "Source checkout", ""
        )
    assert snapshot(client) == client_before
    assert snapshot(source) == source_before


def commit_release(source, message="release content"):
    """Commit new source content and move the release tag onto it."""
    git(source, "add", "-f", "apps", ".")
    identity = ("-c", "user.name=Tests", "-c", "user.email=tests@example.test")
    git(source, *identity, "commit", "-qm", message)
    git(source, *identity, "tag", "-f", "-a", "v1.0.0", "-m", "release")


def tasks_release(tmp_path):
    source, client = released(tmp_path)
    folder = source / "apps" / "extra"
    (folder / "migrations").mkdir(parents=True)
    (folder / "__init__.py").write_text("")
    (folder / "migrations" / "0001_initial.py").write_text("# released history\n")
    (folder / "notice.txt").write_text("released text\n")
    commit_release(source)
    return source, client


def refused(source, client, capsys, *mode):
    source_before, client_before = snapshot(source / "apps"), snapshot(client)
    assert run(source, client, *mode, "--to", "v1.0.0") == 1
    output = capsys.readouterr()
    assert output.out == ""
    assert snapshot(client) == client_before
    assert snapshot(source / "apps") == source_before
    return output.err


@pytest.mark.parametrize(
    ("hiding", "expected"),
    [
        ("skip_worktree_module", "apps/extra/__init__.py (missing)"),
        ("sparse_checkout", "apps/extra/__init__.py (missing)"),
        ("ignored_migration", "apps/extra/migrations/0099_local.py (not in the commit)"),
        ("assumed_migration", "apps/extra/migrations/0001_initial.py (modified)"),
        ("assumed_text_file", "apps/extra/notice.txt (modified)"),
        ("symlinked_file", "apps/extra/notice.txt (modified)"),
    ],
)
def test_changes_hidden_from_git_status_are_refused(tmp_path, capsys, hiding, expected):
    source, client = tasks_release(tmp_path)
    extra = source / "apps" / "extra"
    migration = "apps/extra/migrations/0001_initial.py"
    if hiding == "skip_worktree_module":
        files = git(source, "ls-files", "apps/extra").splitlines()
        git(source, "update-index", "--skip-worktree", *files)
        shutil.rmtree(extra)
    elif hiding == "sparse_checkout":
        git(source, "sparse-checkout", "set", "apps/core", "apps/users", "apps/audit", "scripts")
        assert not extra.exists()
    elif hiding == "ignored_migration":
        (source / ".git" / "info" / "exclude").write_text("*_local.py\n")
        (extra / "migrations" / "0099_local.py").write_text("# local history\n")
    elif hiding == "assumed_migration":
        git(source, "update-index", "--assume-unchanged", migration)
        (source / migration).write_text("# edited history\n")
    else:
        git(source, "update-index", "--assume-unchanged", "apps/extra/notice.txt")
        if hiding == "assumed_text_file":
            (extra / "notice.txt").write_text("edited text\n")
        else:
            (extra / "notice.txt").unlink()
            (extra / "notice.txt").symlink_to(extra / "__init__.py")
    assert git(source, "status", "--porcelain") == ""

    assert expected in refused(source, client, capsys)


def test_replace_ref_cannot_stand_in_for_the_release(tmp_path, capsys):
    source, client = tasks_release(tmp_path)
    identity = ("-c", "user.name=Tests", "-c", "user.email=tests@example.test")
    wanted = git(source, "rev-parse", "v1.0.0^{commit}").strip()
    (source / "apps" / "extra" / "notice.txt").write_text("not the released text\n")
    git(source, *identity, "commit", "-qam", "stand-in", "--amend")
    stand_in = git(source, "rev-parse", "HEAD").strip()
    git(source, "replace", wanted, stand_in)
    git(source, "reset", "-q", "--hard", wanted)
    assert git(source, "rev-parse", "HEAD").strip() == wanted
    assert git(source, "status", "--porcelain") == ""

    refused(source, client, capsys)


def test_many_differences_are_summarised_and_bytecode_is_ignored(tmp_path, capsys):
    source, client = released(tmp_path)
    cache = source / "apps" / "audit" / "__pycache__"
    cache.mkdir(exist_ok=True)
    (cache / "helper.cpython-315.pyc").write_bytes(b"cache")
    (source / "apps" / "audit" / "stray.pyc").write_bytes(b"cache")
    assert run(source, client, "--to", "v1.0.0") == 0
    capsys.readouterr()

    for number in range(8):
        (source / "apps" / "audit" / f"extra{number}.txt").write_text("x\n")
    error = refused(source, client, capsys)
    assert "8 path(s) differ" in error and "and 3 more" in error


@pytest.mark.parametrize("mode", MODES)
def test_to_never_rewrites_the_source_index(tmp_path, capsys, mode):
    source, client = released(tmp_path)
    index = source / ".git" / "index"
    # Stale stat data is what makes an ordinary ``git status`` rewrite the index.
    os.utime(source / "apps" / "audit" / "helper.py", (1_000_000_000, 1_000_000_000))
    before = index.read_bytes()

    assert run(source, client, *mode, "--to", "v1.0.0") == 0
    assert index.read_bytes() == before


@pytest.mark.parametrize("mode", [["--apply-safe"], ["--apply-three-way"]])
@pytest.mark.parametrize("move", ["commit", "edit"])
def test_apply_refuses_when_the_source_moves_after_the_guard(
    tmp_path, capsys, monkeypatch, mode, move
):
    source, client = released(tmp_path)
    guard = module_upgrade.require_release
    calls = []

    def moving_guard(**kwargs):
        result = guard(**kwargs)
        if not calls:
            if move == "commit":
                (source / "NEXT.md").write_text("concurrent commit\n")
                commit(source, "concurrent")
            else:
                (source / "apps" / "audit" / "helper.py").write_text("# concurrent\n")
        calls.append(kwargs["ref"])
        return result

    monkeypatch.setattr(module_upgrade, "require_release", moving_guard)
    before = snapshot(client / "apps"), (client / "primarykit-origin.json").read_bytes()

    if move == "edit" and mode == ["--apply-three-way"]:
        # The apply's own clean-tree check already refuses this one.
        with pytest.raises(ValueError, match="immutable checkout"):
            run(source, client, *mode, "--to", "v1.0.0")
    else:
        assert run(source, client, *mode, "--to", "v1.0.0") == 1
        assert "Nothing was written" in capsys.readouterr().err
    assert (snapshot(client / "apps"), (client / "primarykit-origin.json").read_bytes()) == before
    assert not list(client.glob(".primarykit-*"))


def test_source_without_a_module_catalog_is_an_error_line(tmp_path, capsys):
    _, client = released(tmp_path)
    source = tmp_path / "bare"
    source.mkdir()
    git(source, "init", "-q")
    (source / "README.md").write_text("no apps here\n")
    commit(source, "bare")

    assert run(source, client, "--to", "HEAD") == 1
    assert "error: Source is missing a PrimaryKit module catalog" in capsys.readouterr().err


def test_failing_git_comparison_is_an_error_line(tmp_path, capsys, monkeypatch):
    source, client = released(tmp_path)
    real = subprocess.run

    def broken(command, **kwargs):
        if "ls-tree" in command:
            return subprocess.CompletedProcess(command, 128, "", "fatal: bad object")
        return real(command, **kwargs)

    monkeypatch.setattr(module_upgrade.subprocess, "run", broken)
    assert run(source, client, "--to", "v1.0.0") == 1
    assert "error: Git cannot compare" in capsys.readouterr().err


def test_guard_does_not_lazily_fetch_in_a_partial_clone(tmp_path, capsys):
    origin, client = released(tmp_path)
    git(origin, "config", "uploadpack.allowFilter", "true")
    git(origin, "config", "uploadpack.allowAnySHA1InWant", "true")
    source = tmp_path / "partial"
    subprocess.run(
        ["git", "clone", "-q", "--filter=blob:none", origin.as_uri(), str(source)], check=True
    )
    (origin / "NEXT.md").write_text("only on the remote\n")
    commit(origin, "remote only")
    missing = git(origin, "rev-parse", "HEAD")

    def objects():
        return sorted(p for p in (source / ".git" / "objects").rglob("*") if p.is_file())

    before = objects()
    probe = subprocess.run(
        ["git", "-C", str(source), "cat-file", "-e", missing],
        env={**os.environ, "GIT_NO_LAZY_FETCH": "1"},
        capture_output=True,
    )
    if probe.returncode == 0 or objects() != before:
        pytest.skip("This Git does not support GIT_NO_LAZY_FETCH")

    assert run(source, client, "--to", missing) == 1
    assert f"Unknown ref in the source repository: {missing}" in capsys.readouterr().err
    assert objects() == before
