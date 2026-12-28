"""Statements the generator writes into the client README must match the code."""

from scripts.new_project import create_project


def test_generated_readme_does_not_invite_deleting_provenance(tmp_path):
    """The origin file carries upgrade baselines and pinned schema modes."""
    target = tmp_path / "client"
    create_project(target, name="client")

    readme = (target / "README.md").read_text(encoding="utf-8")
    assert "may be deleted" not in readme
    assert "primarykit-origin.json is not needed at runtime, but keep it" in readme
    assert "removes module upgrade support" in readme
    assert (target / "primarykit-origin.json").is_file()
