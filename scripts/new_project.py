#!/usr/bin/env python3
"""Copy a standalone PrimaryKit Django backend with selected optional apps."""

import argparse
import functools
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

SOURCE_ROOT = Path(__file__).resolve().parents[1]
# Direct execution (python scripts/new_project.py) has scripts/ as sys.path[0].
if __package__ in (None, ""):
    sys.path.insert(0, str(SOURCE_ROOT))

from apps.core.doctor import inspect_project  # noqa: E402
from apps.core.module_registry import (  # noqa: E402
    dependency_closure,
    discover_modules,
    migration_apps,  # noqa: E402
)
from scripts.presets import PRESETS  # noqa: E402

REQUIRED_APPS = frozenset({"core", "users", "notifications"})
AVAILABLE_MODULES = discover_modules()
OPTIONAL_APPS = frozenset(AVAILABLE_MODULES) - REQUIRED_APPS
MIGRATION_APPS = migration_apps(AVAILABLE_MODULES)

# A copied client must never inherit unrelated checkout files (backups,
# downloaded artifacts, maintainer workflows, or unpublished source scripts).
# Keep this explicit: new root assets need a reviewed generator change.
COPYABLE_ROOT_ENTRIES = frozenset(
    {
        ".agents",
        ".dockerignore",
        ".env.example",
        ".gitignore",
        ".python-version",
        "AGENTS.md",
        "LICENSE",
        "README.md",
        "apps",
        "compose.yaml",
        "compose.prod.yaml",
        "compose.redis.yaml",
        "compose.celery.yaml",
        "compose.celery.prod.yaml",
        "compose.seaweedfs.yaml",
        "config",
        "deploy",
        "docker",
        "docs",
        "manage.py",
        "pyproject.toml",
        "uv.lock",
    }
)
# The client workflow is a dedicated reviewed file, never the source workflow
# with parts removed: a client has no scripts/, no fixed module set and no
# optional infrastructure. It belongs to the generator, not to the copied tree.
CLIENT_WORKFLOW_TEMPLATE = Path(__file__).resolve().parent / "templates" / "client-ci.yaml"
_MARKDOWN_LINK = re.compile(r"(?<!!)\[([^\]\n]*)\]\(([^()\s]+)\)")


def _selected_copy_ignore(root: Path, selected: set[str]):
    """Restrict source copies before walking or reading non-client files."""

    def ignore(directory, names):
        ignored = _ignore_excluded(directory, names)
        relative = Path(directory).relative_to(root).parts
        if not relative:
            ignored.update(set(names) - COPYABLE_ROOT_ENTRIES)
        elif relative == ("apps",):
            ignored.update(set(names) - (selected | {"__init__.py"}))
        elif relative[0] == ".github":
            # Source workflows and community files are never client material.
            ignored.update(names)
        return ignored

    return ignore


def _ignore_excluded(directory, names):
    ignored = set()
    for name in names:
        # Source catalog migrations are transient per-mode CI files. Each copied
        # client must generate its own schema after CATALOG_MODE/INVENTORY_MODE is pinned.
        if Path(directory).parent.name == "apps" and name == "migrations":
            # Only reviewed versioned source histories are copied; older modules
            # retain the existing independent client-migration policy.
            module = AVAILABLE_MODULES.get(Path(directory).name)
            if module is None or module.migration_policy != "bundled":
                ignored.add(name)
        if name in {
            ".git",
            ".venv",
            ".quality-tools",
            ".metrics",
            "target",
            "__pycache__",
            ".pytest_cache",
            ".ruff_cache",
            "media",
            "privatefiles",
            "staticfiles",
            ".idea",
            ".vscode",
        }:
            ignored.add(name)
        if name.startswith(".env") and name != ".env.example":
            ignored.add(name)
        if name.endswith(".sqlite3") or name.endswith(".pyc"):
            ignored.add(name)
    return ignored


def _reject_source_symlinks(root: Path, *, ignore=None) -> None:
    """Fail closed on selected symlinks, skipping paths excluded from the template."""
    ignore = ignore or _ignore_excluded
    for current, directories, files in os.walk(root, followlinks=False):
        ignored = ignore(current, directories + files)
        for name in (*directories, *files):
            entry = Path(current) / name
            if name not in ignored and entry.is_symlink():
                raise ValueError(
                    f"Refusing symlinked source path: {entry.relative_to(root).as_posix()}"
                )
        directories[:] = [name for name in directories if name not in ignored]


def _replace_one(path: Path, old: str, new: str):
    source = path.read_text(encoding="utf-8")
    if source.count(old) != 1:
        raise RuntimeError(f"Template drift in {path}: expected one match for {old!r}")
    path.write_text(source.replace(old, new), encoding="utf-8")


def _unlink_missing_markdown_targets(project: Path) -> None:
    """Keep the text of relative links whose target was not copied to the client.

    Source-only policies and maintainer documents stay upstream. Their link text
    remains readable; fenced and inline code is never rewritten.
    """

    def plain_text(folder: Path, match: re.Match) -> str:
        path = match.group(2).split("#", 1)[0].split("?", 1)[0]
        if not path or path.startswith("/") or re.match(r"[A-Za-z][A-Za-z0-9+.-]*:", path):
            return match.group(0)
        return match.group(0) if (folder / path).exists() else match.group(1)

    for document in sorted(project.rglob("*.md")):
        fenced = False
        replace = functools.partial(plain_text, document.parent)
        original = document.read_text(encoding="utf-8")
        lines = original.splitlines(keepends=True)
        for index, line in enumerate(lines):
            if line.lstrip().startswith(("```", "~~~")):
                fenced = not fenced
            elif not fenced:
                # Odd segments of a backtick split are inline code.
                parts = line.split("`")
                parts[::2] = [_MARKDOWN_LINK.sub(replace, part) for part in parts[::2]]
                lines[index] = "`".join(parts)
        if "".join(lines) != original:
            document.write_text("".join(lines), encoding="utf-8")


def project_plan(*, requested_apps: set[str], preset: str | None = None) -> dict:
    """Resolve a preset without changing either the kit or the destination."""
    if preset is not None and preset not in PRESETS:
        raise ValueError(f"Unknown preset: {preset}")
    apps = set(requested_apps) | set(PRESETS[preset]["apps"] if preset else ())
    if not apps <= OPTIONAL_APPS:
        raise ValueError("Unknown optional apps: " + ", ".join(sorted(apps - OPTIONAL_APPS)))
    selected = dependency_closure(AVAILABLE_MODULES, set(REQUIRED_APPS) | apps)
    return {
        "preset": preset,
        "requested_apps": sorted(apps),
        "included_apps": sorted(selected),
        "catalog_mode": "tenant" if {"catalog", "organizations"} <= selected else "standalone",
        "inventory_mode": (
            "tenant" if {"inventory", "catalog", "organizations"} <= selected else "standalone"
        ),
        "migrations": [app for app in MIGRATION_APPS if app in selected],
    }


def _module_fingerprints(root: Path, selected: set[str]) -> dict[str, dict[str, str]]:
    """Persist initial module file digests, not client secrets or file contents."""
    result = {}
    for name in sorted(selected):
        folder = root / "apps" / name
        result[name] = {
            file.relative_to(folder).as_posix(): hashlib.sha256(file.read_bytes()).hexdigest()
            for file in sorted(folder.rglob("*.py"))
            if not {"migrations", "tests", "__pycache__"} & set(file.relative_to(folder).parts)
        }
    return result


def _source_git_revision(root: Path) -> str | None:
    """Record a Git commit only when module source bytes have a trusted ancestor.

    Uncommitted module changes do not correspond to a historical Git blob.
    Never advertise an immutable module baseline for dirty source files.
    """
    try:
        top = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "--show-toplevel"],
            capture_output=True,
            text=True,
            check=False,
        )
        head = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "--verify", "HEAD"],
            capture_output=True,
            text=True,
            check=False,
        )
        dirty = subprocess.run(
            [
                "git",
                "-C",
                str(root),
                "status",
                "--porcelain=v1",
                "--untracked-files=all",
                "--",
                "apps",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError:
        # Exported archives and minimal images may lack Git.
        return None
    if (
        top.returncode != 0
        or Path(top.stdout.strip()).resolve() != root.resolve()
        or head.returncode != 0
        or dirty.returncode != 0
        or dirty.stdout.strip()
    ):
        return None
    revision = head.stdout.strip()
    return revision if re.fullmatch(r"[0-9a-f]{40,64}", revision) else None


def create_project(
    destination: Path,
    *,
    name: str,
    optional_apps: set[str] | frozenset[str] = frozenset(),
    git_init: bool = False,
    preset: str | None = None,
) -> Path:
    """Copy the template. No network, package install, migrations or deployment."""
    if not re.fullmatch(r"[a-z][a-z0-9-]{1,62}", name):
        raise ValueError("Project name must be lowercase kebab-case, 2-63 characters")
    plan = project_plan(requested_apps=set(optional_apps), preset=preset)

    target = destination.expanduser().resolve()
    root = SOURCE_ROOT.resolve()
    if target == root or target.is_relative_to(root):
        raise ValueError("Create projects outside the PrimaryKit source repository")
    if target.exists():
        raise FileExistsError(f"Destination already exists: {target}")

    selected = set(plan["included_apps"])
    copy_ignore = _selected_copy_ignore(root, selected)
    if CLIENT_WORKFLOW_TEMPLATE.is_symlink() or not CLIENT_WORKFLOW_TEMPLATE.is_file():
        raise RuntimeError(f"Client CI workflow template missing: {CLIENT_WORKFLOW_TEMPLATE}")
    _reject_source_symlinks(root, ignore=copy_ignore)
    target.parent.mkdir(parents=True, exist_ok=True)
    # Claim the destination exclusively before entering the cleanup scope.
    # If another process creates it after the exists() check, never delete
    # that process's files on our failure path.
    target.mkdir()
    try:
        # Never dereference a link introduced after the preflight during copy.
        shutil.copytree(root, target, ignore=copy_ignore, dirs_exist_ok=True, symlinks=True)
        # Fail before any read/write transform touches a newly copied link.
        _reject_source_symlinks(target)
        # Verify that versioned owners really ship immutable baseline migrations.
        # A typo must never silently regenerate their schema under another history.
        for module_name in selected:
            if AVAILABLE_MODULES[module_name].migration_policy != "bundled":
                continue
            folder = target / "apps" / module_name / "migrations"
            if not folder.is_dir() or not any(folder.glob("[0-9]*.py")):
                raise RuntimeError(f"Bundled migrations missing for {module_name}")
        # Clients own their community policies; only the MIT notice follows copied code.
        for source_only in (
            "CONTRIBUTING.md",
            "SECURITY.md",
            "CODE_OF_CONDUCT.md",
            "docs/maintainer-playbook.md",
            "CHANGELOG.md",
        ):
            (target / source_only).unlink(missing_ok=True)
        if "storage" not in selected:
            (target / "compose.seaweedfs.yaml").unlink()
        if not {"cache", "celery_tasks"} & selected:
            (target / "compose.redis.yaml").unlink()
        if "celery_tasks" not in selected:
            (target / "compose.celery.yaml").unlink()
            (target / "compose.celery.prod.yaml").unlink()

        # Source-only scripts and maintainer workflows are excluded before copying.
        (target / "apps" / "core" / "tests" / "test_project_generator.py").unlink()
        (target / "apps" / "core" / "tests" / "test_doctor.py").unlink()
        (target / "apps" / "core" / "tests" / "test_module_upgrade.py").unlink()
        (target / "apps" / "core" / "tests" / "test_module_scaffold.py").unlink()
        # Installed apps and URLs are discovered from each copied manifest.py.

        migrations = " ".join(a for a in MIGRATION_APPS if a in selected)
        workflow = target / ".github" / "workflows" / "ci.yaml"
        workflow.parent.mkdir(parents=True)
        workflow.write_bytes(CLIENT_WORKFLOW_TEMPLATE.read_bytes())

        # Pin app schemas before the first migration; later module copies cannot
        # implicitly switch personal data into tenant-owned tables.
        catalog_mode = plan["catalog_mode"]
        inventory_mode = plan["inventory_mode"]
        if catalog_mode != "tenant":
            _replace_one(
                target / "config/settings/base.py",
                'CATALOG_MODE = "tenant"',
                'CATALOG_MODE = "standalone"',
            )
        if inventory_mode != "tenant":
            _replace_one(
                target / "config/settings/base.py",
                'INVENTORY_MODE = "tenant"',
                'INVENTORY_MODE = "standalone"',
            )
        if "cache" in selected:
            _replace_one(
                target / ".env.example",
                "REDIS_CACHE_KEY_PREFIX=primarykit-dev",
                f"REDIS_CACHE_KEY_PREFIX={name}-dev",
            )
        # Client-facing API branding belongs to the generated product, not the kit.
        _replace_one(
            target / "config/settings/base.py",
            '"TITLE": "PrimaryKit API"',
            f'"TITLE": "{name} API"',
        )
        _replace_one(
            target / "config/settings/base.py",
            '"DESCRIPTION": "Reusable Django API backend"',
            '"DESCRIPTION": "Independent Django API backend"',
        )
        # uv.lock's only virtual root package entry has to match pyproject.name.
        _replace_one(target / "pyproject.toml", 'name = "primarykit"', f'name = "{name}"')
        _replace_one(target / "uv.lock", 'name = "primarykit"', f'name = "{name}"')

        source_version = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))[
            "project"
        ]["version"]
        source_commit = _source_git_revision(root)
        metadata = {
            "source_commit": source_commit,
            "module_source_refs": {name: source_commit for name in sorted(selected)}
            if source_commit
            else {},
            "module_versions": {name: source_version for name in sorted(selected)},
            "origin": "RoshihOPM/primarykit",
            "source_version": source_version,
            "preset": preset,
            "included_apps": sorted(selected),
            "module_fingerprints": _module_fingerprints(target, selected),
            "migration_policy": "Commit client-owned migrations; never regenerate bundled histories",
            "module_migration_policies": {
                name: AVAILABLE_MODULES[name].migration_policy for name in sorted(selected)
            },
            "schema_modes": {
                name: plan[f"{name}_mode"] for name in ("catalog", "inventory") if name in selected
            },
        }
        (target / "primarykit-origin.json").write_text(
            json.dumps(metadata, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )
        (target / "README.md").write_text(
            f"# {name}\n\n"
            "Independent Django project created from copied starter source.\n\n"
            "This repository owns all business rules, Django apps, dependencies, migrations "
            "and deployments. The source constructor is not needed at runtime.\n"
            "primarykit-origin.json is not needed at runtime, but keep it: deleting it removes "
            "module upgrade support and the doctor's schema-mode drift checks.\n\n"
            f"## Selected apps\n\n{', '.join(sorted(selected))}\n\n"
            f"Preset: {preset or 'custom'}\n\n"
            "## Development startup\n\n"
            "```bash\n"
            "cp .env.example .env\n"
            "docker compose up --build -d\n"
            f"docker compose exec api python manage.py makemigrations {migrations}\n"
            "docker compose exec api python manage.py migrate\n"
            "```\n\n"
            "Commit the generated migrations to **this project's Git repository**.\n"
            "`.github/workflows/ci.yaml` never generates migrations and fails until "
            "they are committed.\n"
            "Run `uv run python -m apps.core.agent_context --format markdown` to brief AI "
            "agents "
            "about the selected modules and safe implementation boundaries.\n"
            "Run `uv run python -m apps.core.doctor --strict` to validate copied modules "
            "without Django startup, database access, or the source kit.\n"
            "Portable CLI: `uv run python -m apps.core.cli --help` (new is source-only).\n"
            "Generate a typed Vue/React client from this project with `uv run python -m "
            "apps.core.cli sdk typescript --frontend ../frontend --out src/api`; "
            "install openapi-fetch/openapi-typescript in the frontend first.\n"
            "Configure SMTP, object storage, secrets and reverse proxy before production.\n"
            + (
                "SeaweedFS: docker compose -f compose.yaml -f compose.seaweedfs.yaml up -d --build\n"
                if "storage" in selected
                else ""
            )
            + (
                "\nNative CacheService: install `uv add 'redis>=8,<9'` (Cache only), "
                "set REDIS_CACHE_ENABLED=true and configure a unique Redis key prefix. "
                "Use compose.redis.yaml for development.\n"
                if "cache" in selected and "celery_tasks" not in selected
                else ""
            )
            + (
                "\nCache + Celery: install `uv add 'celery[redis]>=5.6,<6' "
                "'redis>=6.2,<6.5'` for the shared Redis result-backend stack. "
                "The native CacheService works with this compatible redis-py line.\n"
                if {"cache", "celery_tasks"} <= selected
                else ""
            )
            + (
                "\nCelery: install `uv add 'celery>=5.6,<6'` for RabbitMQ-only, "
                "or `uv add 'celery[redis]>=5.6,<6' 'redis>=6.2,<6.5'` "
                "if a Redis result backend is needed. Configure the broker and "
                "use compose.celery.yaml. PostgreSQL Tasks remains independent.\n"
                if "celery_tasks" in selected and "cache" not in selected
                else ""
            )
            + (
                "\nFeature flags: configure FEATURE_FLAGS in your own Django settings; "
                "missing flags are disabled and never grant permissions.\n"
                if "feature_flags" in selected
                else ""
            )
            + (
                "\nAPI keys: configure API_KEY_SCOPE_PERMISSIONS and your own authorized "
                "issuance/revocation endpoints. No credentials are exposed by default. "
                "Create and commit client-owned api_keys migrations.\n"
                if "api_keys" in selected
                else ""
            )
            + "\n## License notices\n\n"
            + "Copied PrimaryKit code is distributed under MIT; preserve the included "
            "LICENSE and applicable copyright notices. Client-authored code may have "
            "its own separate licensing terms. Configure this client's own SECURITY, "
            "CONTRIBUTING and repository protection policies.\n\n"
            + "See docs/architecture.md and AGENTS.md for conventions.\n",
            encoding="utf-8",
        )

        _unlink_missing_markdown_targets(target)

        # Fail during generation when copied modules or dependencies violate
        # the offline portability contract. No DB or Django startup is needed.
        report = inspect_project(target)
        if report.failed(strict=True):
            details = "; ".join(f"{item.code}: {item.detail}" for item in report.findings)
            raise RuntimeError(f"Generated project did not pass doctor: {details}")

        if git_init:
            subprocess.run(
                ["git", "init", "-b", "main"],
                cwd=target,
                check=True,
                capture_output=True,
                text=True,
            )
        return target
    except Exception:
        shutil.rmtree(target, ignore_errors=True)
        raise


def main():
    parser = argparse.ArgumentParser(
        description="Create independent Django backend from PrimaryKit"
    )
    parser.add_argument("destination", type=Path, nargs="?", help="New project directory")
    parser.add_argument("--name", help="New pyproject name, e.g. auto-market")
    parser.add_argument("--preset", choices=sorted(PRESETS), help="Optional starter profile")
    parser.add_argument("--list-presets", action="store_true", help="Show available profiles")
    parser.add_argument(
        "--dry-run", action="store_true", help="Print plan without any filesystem writes"
    )
    parser.add_argument("--apps", nargs="*", choices=sorted(OPTIONAL_APPS), default=[])
    parser.add_argument("--git-init", action="store_true", help="Initialize new Git main branch")
    args = parser.parse_args()
    if args.list_presets:
        print(json.dumps(PRESETS, indent=2, ensure_ascii=False))
        return
    if not args.name or args.destination is None:
        parser.error("destination and --name are required unless --list-presets is set")
    if args.dry_run:
        print(json.dumps(project_plan(requested_apps=set(args.apps), preset=args.preset), indent=2))
        return
    target = create_project(
        args.destination,
        name=args.name,
        optional_apps=set(args.apps),
        git_init=args.git_init,
        preset=args.preset,
    )
    copied = set(project_plan(requested_apps=set(args.apps), preset=args.preset)["included_apps"])
    print(f"Created {target} with apps: {', '.join(sorted(copied))}")
    print(
        "Next: run python -m apps.core.doctor --strict, configure .env, "
        "uv sync --locked, create and commit client-owned migrations."
    )


if __name__ == "__main__":
    main()
