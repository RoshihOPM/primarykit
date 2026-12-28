#!/usr/bin/env python3
"""Inspect or safely copy conflict-free module changes. No Django or network."""

import argparse
import ast
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from tempfile import TemporaryDirectory

CONTRACT_FILES = frozenset(
    {
        "manifest.py",
        "models.py",
        "urls.py",
        "domain.py",
        "services.py",
        "serializers.py",
        "permissions.py",
        "authentication.py",
        "views.py",
        "apps.py",
        "middleware.py",
        "signals.py",
        "jobs.py",
        "ports.py",
        "gateways.py",
    }
)
CONTRACT_PREFIXES = ("migrations/",)


def is_contract_path(path: str) -> bool:
    """Protect contract filenames even when modules use nested Python packages."""
    return path.rsplit("/", 1)[-1] in CONTRACT_FILES or path.startswith(CONTRACT_PREFIXES)


def _hashes(folder: Path) -> dict[str, str]:
    """Hash only regular module files; never follow module symlinks.

    A catalog or client checkout is not trusted merely because its provenance
    exists. Symlinks must not allow the planner to read arbitrary local files.
    """
    if folder.is_symlink():
        raise ValueError("Symlinked module directory is unsafe")
    if not folder.is_dir():
        return {}

    files = []
    for entry in folder.rglob("*"):
        if entry.is_symlink():
            raise ValueError(f"Symlinked module entry is unsafe: {entry.relative_to(folder)}")
        if entry.is_file() and entry.suffix == ".py":
            files.append(entry)
    return {
        file.relative_to(folder).as_posix(): hashlib.sha256(file.read_bytes()).hexdigest()
        for file in sorted(files)
        if not {"migrations", "tests", "__pycache__"} & set(file.relative_to(folder).parts)
    }


def source_differs_from_commit(source: Path, modules) -> list[str]:
    """List module files whose working-tree bytes are not the committed HEAD blobs.

    ``git status`` hides ignored files and applies end-of-line filters, so a
    "clean" checkout can still hold bytes that no immutable commit contains.
    Such files must never be copied or fingerprinted as a historical baseline.
    """
    skipped = {"migrations", "tests", "__pycache__"}
    problems = []
    for module in sorted(modules):
        prefix = f"apps/{module}/"
        listing = subprocess.run(
            ["git", "-C", str(source), "ls-tree", "-r", "-z", "HEAD", "--", prefix],
            check=True,
            capture_output=True,
        ).stdout.decode("utf-8")
        committed = {}
        for entry in filter(None, listing.split("\0")):
            details, path = entry.split("\t", 1)
            relative = path[len(prefix) :]
            if path.endswith(".py") and not skipped & set(relative.split("/")):
                committed[relative] = details.split()[2]
        working = sorted(_hashes(source / "apps" / module))
        problems += [f"{module}/{path}: not committed" for path in working if path not in committed]
        problems += [f"{module}/{path}: missing" for path in committed if path not in working]
        tracked = [path for path in working if path in committed]
        if not tracked:
            continue
        raw = subprocess.run(
            ["git", "-C", str(source), "hash-object", "--no-filters", "--stdin-paths"],
            input="".join(f"{prefix}{path}\n" for path in tracked),
            check=True,
            capture_output=True,
            text=True,
        ).stdout.split()
        problems += [
            f"{module}/{path}: differs from the committed blob"
            for path, digest in zip(tracked, raw, strict=True)
            if digest != committed[path]
        ]
    return problems


class ReleaseError(ValueError):
    """The ``--to`` guard cannot vouch for the source checkout."""


def _release_differences(source: Path, listing: str) -> dict[str, str]:
    """Compare everything on disk under ``apps/`` with an ``ls-tree -r -z`` listing.

    ``git status`` cannot be trusted for this: it hides ignored files, index
    flags and sparse checkouts. Only bytecode caches are not part of a release.
    """
    committed = {}
    for record in filter(None, listing.split("\0")):
        details, path = record.split("\t", 1)
        if "__pycache__" not in path.split("/") and not path.endswith(".pyc"):
            mode, _, oid = details.split()
            committed[path] = (mode, oid)
    apps = source / "apps"
    if apps.is_symlink():
        raise ReleaseError("Symlinked apps directory is unsafe")
    differences, found = {}, set()
    for current, directories, files in os.walk(apps, followlinks=False):
        links = [name for name in directories if os.path.islink(os.path.join(current, name))]
        directories[:] = [name for name in directories if name not in {"__pycache__", *links}]
        for name in (*files, *links):
            if name == "__pycache__" or name.endswith(".pyc"):
                continue
            file = Path(current) / name
            path = file.relative_to(source).as_posix()
            found.add(path)
            if path not in committed:
                differences[path] = "not in the commit"
                continue
            mode, oid = committed[path]
            if file.is_symlink():
                data = os.fsencode(os.readlink(file)) if mode == "120000" else None
            else:
                data = file.read_bytes() if mode != "120000" and file.is_file() else None
            algorithm = "sha1" if len(oid) == 40 else "sha256"
            if (
                data is None
                or oid != hashlib.new(algorithm, b"blob %d\0" % len(data) + data).hexdigest()
            ):
                differences[path] = "modified"
    differences.update(dict.fromkeys(committed.keys() - found, "missing"))
    return differences


def require_release(*, source: Path, ref: str) -> str:
    """Return the commit of ``ref`` only if the source checkout already is that commit.

    A guard, never a checkout: nothing is fetched, switched or refreshed in the
    source, so the operator decides which code is on disk.
    """
    source = source.expanduser().resolve()
    # A partial clone must not download objects just to answer the guard (Git >= 2.43.4).
    # Replace refs would let the checkout hold bytes that are not in the named commit.
    environment = {**os.environ, "GIT_NO_LAZY_FETCH": "1", "GIT_NO_REPLACE_OBJECTS": "1"}

    def git(*args: str) -> str | None:
        try:
            done = subprocess.run(
                # --no-optional-locks: even ``status`` must not rewrite the source index.
                [
                    "git",
                    "--no-optional-locks",
                    # A configured fsmonitor hook or daemon must not run for a read-only check.
                    "-c",
                    "core.fsmonitor=false",
                    "-C",
                    str(source),
                    *args,
                ],
                capture_output=True,
                encoding="utf-8",
                errors="surrogateescape",
                env=environment,
                check=False,
            )
        except OSError:
            return None
        return done.stdout if done.returncode == 0 else None

    def commit_of(name: str) -> str | None:
        found = git("rev-parse", "--verify", "--end-of-options", f"{name}^{{commit}}")
        return found.strip() if found else None

    top = git("rev-parse", "--show-toplevel")
    if top is None or Path(top.rstrip("\n")).resolve() != source:
        raise ReleaseError(f"--to needs the source to be a Git checkout root: {source}")
    if ref.startswith("-"):
        raise ReleaseError(f"A ref must not start with '-': {ref}")
    wanted = commit_of(ref)
    if wanted is None:
        raise ReleaseError(f"Unknown ref in the source repository: {ref}")
    head = commit_of("HEAD")
    if head is None:
        raise ReleaseError(f"Cannot read HEAD of the source checkout: {source}")
    if head != wanted:
        raise ReleaseError(
            f"Source checkout is at a different commit. Requested {ref} is commit {wanted}; "
            f"source HEAD is commit {head}. Nothing was written. Check it out yourself: "
            f"git -C {shlex.quote(str(source))} checkout --detach {wanted}"
        )
    status = git("status", "--porcelain", "-z", "--no-renames", "--untracked-files=all")
    listing = git("ls-tree", "-r", "-z", "--full-tree", wanted, "--", "apps/")
    if status is None or listing is None:
        raise ReleaseError(f"Git cannot compare the source checkout with commit {wanted}")
    differences = {
        entry[3:]: "untracked" if entry.startswith("??") else "uncommitted change"
        for entry in status.split("\0")
        if entry
    }
    differences.update(_release_differences(source, listing))
    if differences:
        shown = ", ".join(f"{path} ({differences[path]})" for path in sorted(differences)[:5])
        more = f" and {len(differences) - 5} more" if len(differences) > 5 else ""
        raise ReleaseError(
            f"Source checkout does not match commit {wanted} (requested {ref}). "
            f"{len(differences)} path(s) differ: {shown}{more}. Nothing was written."
        )
    if not (source / "apps" / "core" / "manifest.py").is_file():
        raise ReleaseError("Source is missing a PrimaryKit module catalog")
    return wanted


def compare_modules(*, source: Path, project: Path) -> dict:
    """Never mutate either checkout, load arbitrary Python, or print file contents."""
    source = source.expanduser().resolve()
    project = project.expanduser().resolve()
    if source == project:
        raise ValueError("Source and target must be distinct repositories")
    if not (source / "apps" / "core" / "manifest.py").is_file():
        raise ValueError("Source is missing a PrimaryKit module catalog")
    if (source / "apps").is_symlink() or (project / "apps").is_symlink():
        raise ValueError("Symlinked apps directory is unsafe")
    origin = project / "primarykit-origin.json"
    if not origin.is_file():
        raise ValueError("Client provenance is missing; use manual Git diff review")
    metadata = json.loads(origin.read_text(encoding="utf-8"))
    baseline = metadata.get("module_fingerprints")
    installed = metadata.get("included_apps")
    if not isinstance(baseline, dict) or not isinstance(installed, list):
        raise ValueError("Client provenance has no baseline hashes; use manual Git diff")
    modules = {}
    for name in sorted(installed):
        if (
            not isinstance(name, str)
            or not name.isidentifier()
            or (name in baseline and not isinstance(baseline[name], dict))
        ):
            raise ValueError("Invalid provenance module metadata")
        if name not in baseline:
            # Older installers recorded the module name without an original
            # snapshot. Never invent an ancestor for a three-way comparison.
            modules[name] = {
                "changes": [
                    {
                        "path": "<baseline>",
                        "change": "baseline_unknown",
                        "contract_review": True,
                        "source_deleted": not (source / "apps" / name).is_dir(),
                        "client_deleted": not (project / "apps" / name).is_dir(),
                    }
                ],
                "needs_review": True,
            }
            continue
        before = baseline[name]
        current = _hashes(project / "apps" / name)
        incoming = _hashes(source / "apps" / name)
        changes = []
        for path in sorted(set(before) | set(current) | set(incoming)):
            if not isinstance(path, str) or not isinstance(before.get(path, ""), str):
                raise ValueError("Invalid provenance file metadata")
            original, local, remote = before.get(path), current.get(path), incoming.get(path)
            if local == remote:
                continue
            local_changed = local != original
            source_changed = remote != original
            if local_changed and source_changed:
                classification = "conflict_review"
            elif local_changed:
                classification = "client_modified"
            else:
                classification = "source_update"
            sensitive = is_contract_path(path)
            changes.append(
                {
                    "path": path,
                    "change": classification,
                    "contract_review": sensitive,
                    "source_deleted": remote is None,
                    "client_deleted": local is None,
                }
            )
        modules[name] = {"changes": changes, "needs_review": bool(changes)}
    return {
        "module_versions": metadata.get("module_versions", {}),
        "source_commit": metadata.get("source_commit"),
        "source": str(source),
        "project": str(project),
        "source_version_at_creation": metadata.get("source_version"),
        "modules": modules,
        "review_required": any(item["needs_review"] for item in modules.values()),
    }


def apply_safe_updates(
    *, source: Path, project: Path, recheck: Callable[[str | None], None] | None = None
) -> dict:
    """Copy only conflict-free, non-contract Python changes into a client.

    Fails closed if *any* installed module requires review. This is not a
    schema migration, a dependency updater, or a three-way merge.
    """
    report = compare_modules(source=source, project=project)
    source, project = source.expanduser().resolve(), project.expanduser().resolve()
    operations = []
    blocked = []
    for module, info in report["modules"].items():
        for change in info["changes"]:
            path = change["path"]
            if (
                change["change"] != "source_update"
                or change["contract_review"]
                or change["source_deleted"]
            ):
                blocked.append(f"{module}/{path}: {change['change']}")
                continue
            source_file = source / "apps" / module / path
            target_file = project / "apps" / module / path
            source_root = (source / "apps" / module).resolve()
            target_root = (project / "apps" / module).resolve()
            if (
                not path.endswith(".py")
                or source_file.is_symlink()
                or target_file.is_symlink()
                or not source_file.resolve().is_relative_to(source_root)
                or not target_file.resolve().is_relative_to(target_root)
                or not source_file.is_file()
            ):
                blocked.append(f"{module}/{path}: unsafe path")
                continue
            operations.append((module, path, source_file, target_file))
    # Source migrations are excluded from the file fingerprints. Never silently
    # advance code while ignoring a newly introduced catalog schema history.
    for module in report["modules"]:
        migration_dir = source / "apps" / module / "migrations"
        if migration_dir.is_dir() and any(
            file.is_file() and file.name != "__init__.py" for file in migration_dir.glob("*.py")
        ):
            blocked.append(f"{module}/migrations: manual schema review required")
    if blocked:
        raise ValueError("Manual review required; no files changed: " + "; ".join(blocked))
    if not operations:
        return {"updated": [], "applied": False}

    origin = project / "primarykit-origin.json"
    metadata = json.loads(origin.read_text(encoding="utf-8"))
    fingerprints = metadata["module_fingerprints"]
    # Revalidate file hashes immediately before applying. A developer may have
    # changed the client after the report was prepared.
    for module, path, _, target_file in operations:
        expected = fingerprints[module].get(path)
        actual = (
            hashlib.sha256(target_file.read_bytes()).hexdigest() if target_file.is_file() else None
        )
        if expected != actual:
            raise ValueError(f"Client changed during update: {module}/{path}")

    with TemporaryDirectory(prefix=".primarykit-upgrade-", dir=project) as directory:
        stage = Path(directory)
        prepared = []
        for module, path, source_file, target_file in operations:
            staged_file = stage / "incoming" / module / path
            staged_file.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source_file, staged_file, follow_symlinks=False)
            data_hash = hashlib.sha256(staged_file.read_bytes()).hexdigest()
            backup = stage / "backup" / module / path
            if target_file.is_file():
                backup.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(target_file, backup, follow_symlinks=False)
            prepared.append((module, path, staged_file, target_file, backup, data_hash))

        # Re-anchor module ancestry only when source files exactly match a
        # committed Git snapshot; an uncommitted source checkout has no immutable base.
        refs = metadata.get("module_source_refs")
        revision = None
        if isinstance(refs, dict):
            try:
                head = subprocess.run(
                    ["git", "-C", str(source), "rev-parse", "--verify", "HEAD"],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                dirty = subprocess.run(
                    [
                        "git",
                        "--no-optional-locks",
                        "-C",
                        str(source),
                        "status",
                        "--porcelain",
                        "--",
                        "apps",
                    ],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                revision = head.stdout.strip()
            except OSError:
                revision = None
            if (
                revision is not None
                and head.returncode == 0
                and dirty.returncode == 0
                and not dirty.stdout.strip()
                and re.fullmatch(r"[0-9a-f]{40,64}", revision)
                and not source_differs_from_commit(source, {m for m, *_ in prepared})
            ):
                for module, *_ in prepared:
                    refs[module] = revision
        # Update provenance only after every file has been staged successfully.
        for module, path, _, _, _, data_hash in prepared:
            fingerprints[module][path] = data_hash
        staged_origin = stage / "primarykit-origin.json"
        staged_origin.write_text(
            json.dumps(metadata, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )
        if recheck:
            recheck(revision)
        applied = []
        created_dirs = []
        try:
            for _module, _path, staged_file, target_file, backup, _ in prepared:
                missing = []
                parent = target_file.parent
                while not parent.exists():
                    missing.append(parent)
                    parent = parent.parent
                for folder in reversed(missing):
                    folder.mkdir()
                    created_dirs.append(folder)
                os.replace(staged_file, target_file)
                applied.append((target_file, backup))
            os.replace(staged_origin, origin)
        except OSError:
            for target_file, backup in reversed(applied):
                if backup.is_file():
                    os.replace(backup, target_file)
                else:
                    target_file.unlink(missing_ok=True)
            for folder in reversed(created_dirs):
                folder.rmdir()
            raise
    return {
        "updated": [f"{module}/{path}" for module, path, *_ in operations],
        "applied": True,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Read-only copied-module upgrade report")
    parser.add_argument("--source", type=Path, default=Path.cwd())
    parser.add_argument("--project", required=True, type=Path)
    parser.add_argument("--json", action="store_true")
    parser.add_argument(
        "--to",
        metavar="REF",
        help="Require a clean source checkout whose HEAD is the commit of this tag, SHA or ref",
    )
    parser.add_argument(
        "--three-way-plan", action="store_true", help="Read-only Git-backed merge assessment"
    )
    parser.add_argument(
        "--apply-safe",
        action="store_true",
        help="Copy clean non-contract Python changes; abort on any conflict or contract change",
    )
    parser.add_argument(
        "--apply-three-way",
        action="store_true",
        help="Opt-in non-schema merge in a clean client feature branch",
    )
    parser.add_argument(
        "--accept-reviewed",
        nargs="+",
        default=[],
        metavar="MODULE",
        help="With --apply-three-way: record contract/schema changes of these modules "
        "that a human already reviewed and placed in the client",
    )
    parser.add_argument(
        "--merged-path",
        action="append",
        default=[],
        metavar="MODULE/PATH",
        help="Hand-merged file of an accepted module that intentionally differs from source",
    )
    parser.add_argument(
        "--keep-client-migrations",
        nargs="+",
        default=[],
        metavar="MODULE",
        help="Accepted modules that keep their applied client-generated migration history",
    )
    args = parser.parse_args(argv)
    if args.apply_safe and args.apply_three_way:
        parser.error("Choose only one apply mode")
    if (
        args.accept_reviewed or args.merged_path or args.keep_client_migrations
    ) and not args.apply_three_way:
        parser.error("Reviewed acceptance options require --apply-three-way")
    if args.to is None:
        return _run(args)
    try:
        commit = require_release(source=args.source, ref=args.to)

        def recheck(revision: str | None) -> None:
            """Just before an apply writes: the source must not have moved meanwhile."""
            if revision is not None and revision != commit:
                raise ReleaseError(
                    f"Source HEAD moved from commit {commit} to {revision} during the run. "
                    "Nothing was written."
                )
            require_release(source=args.source, ref=commit)

        return _run(args, {"requested_ref": args.to, "resolved_commit": commit}, recheck)
    except (ReleaseError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


def _run(args: argparse.Namespace, release: dict | None = None, recheck=None) -> int:
    release = release or {}
    heading = (
        f"Source release: {release['requested_ref']} (commit {release['resolved_commit']})"
        if release
        else ""
    )
    if args.apply_three_way:
        # Run as a script, only scripts/ is on sys.path; the package lives one level up.
        root = str(Path(__file__).resolve().parents[1])
        if root not in sys.path:
            sys.path.append(root)
        from scripts.apply_module_upgrade import apply_three_way_updates

        result = apply_three_way_updates(
            source=args.source,
            project=args.project,
            accept_reviewed=tuple(args.accept_reviewed),
            merged_paths=tuple(args.merged_path),
            keep_client_migrations=tuple(args.keep_client_migrations),
            recheck=recheck,
        )
        if args.json:
            print(json.dumps(result | release, indent=2, ensure_ascii=False))
        else:
            if release:
                print(heading)
            print(
                f"Applied {len(result['updated'])} non-schema changes to client branch; "
                f"accepted reviewed modules: {', '.join(result['accepted']) or 'none'}."
            )
        return 0
    result = (
        apply_safe_updates(source=args.source, project=args.project, recheck=recheck)
        if args.apply_safe
        else (
            three_way_plan(source=args.source, project=args.project)
            if args.three_way_plan
            else compare_modules(source=args.source, project=args.project)
        )
    )
    if release and not args.json:
        print(heading)
    if args.json:
        print(json.dumps(result | release, indent=2, ensure_ascii=False))
    elif args.three_way_plan:
        for item in result["candidates"]:
            print(f"{item['module']}/{item['path']}: {item['reason'] or 'clean merge possible'}")
    elif args.apply_safe:
        print(f"Applied {len(result['updated'])} safe file update(s).")
    else:
        for name, info in result["modules"].items():
            for item in info["changes"]:
                level = "CONTRACT" if item["contract_review"] else "review"
                print(f"{name}/{item['path']}: {item['change']} ({level})")
        if not result["review_required"]:
            print("All installed module files match the source catalog.")
    return 0  # Report mode remains advisory; apply-safe is explicitly opt-in.


def three_way_plan(*, source: Path, project: Path) -> dict:
    """Assess mergeability using immutable Git blobs; never write client files."""
    report = compare_modules(source=source, project=project)
    source = source.expanduser().resolve()
    project = project.expanduser().resolve()
    meta = json.loads((project / "primarykit-origin.json").read_text(encoding="utf-8"))
    refs = meta.get("module_source_refs", {})
    fingerprints = meta["module_fingerprints"]
    results = []
    for module, data in report["modules"].items():
        for change in data["changes"]:
            if change["change"] != "conflict_review":
                continue
            path = change["path"]
            result = {"module": module, "path": path, "mergeable": False}
            results.append(result)
            if change["contract_review"] or change["source_deleted"] or change["client_deleted"]:
                result["reason"] = "contract_or_deletion"
                continue
            revision = refs.get(module) if isinstance(refs, dict) else None
            if not isinstance(revision, str) or not re.fullmatch(r"[0-9a-f]{40,64}", revision):
                result["reason"] = "missing_immutable_baseline"
                continue
            if Path(path).is_absolute() or ".." in Path(path).parts or not path.endswith(".py"):
                result["reason"] = "invalid_path"
                continue
            original = subprocess.run(
                ["git", "-C", str(source), "show", f"{revision}:apps/{module}/{path}"],
                capture_output=True,
                check=False,
            )
            if original.returncode != 0:
                result["reason"] = "source_commit_unavailable"
                continue
            if hashlib.sha256(original.stdout).hexdigest() != fingerprints.get(module, {}).get(
                path
            ):
                result["reason"] = "baseline_hash_mismatch"
                continue
            with TemporaryDirectory(prefix=".primarykit-merge-") as directory:
                folder = Path(directory)
                mine = folder / "mine.py"
                ancestor = folder / "ancestor.py"
                theirs = folder / "theirs.py"
                mine.write_bytes((project / "apps" / module / path).read_bytes())
                ancestor.write_bytes(original.stdout)
                theirs.write_bytes((source / "apps" / module / path).read_bytes())
                merged = subprocess.run(
                    ["git", "merge-file", "--stdout", str(mine), str(ancestor), str(theirs)],
                    capture_output=True,
                    check=False,
                )
                if merged.returncode != 0:
                    result["reason"] = "merge_conflict"
                else:
                    try:
                        ast.parse(merged.stdout.decode("utf-8"))
                    except (SyntaxError, UnicodeDecodeError):
                        result["reason"] = "merged_python_invalid"
                    else:
                        result["mergeable"] = True
                        result["reason"] = None
    blockers = [
        f"{module}/{item['path']}"
        for module, data in report["modules"].items()
        for item in data["changes"]
        if item["contract_review"] or item["source_deleted"] or item["change"] == "baseline_unknown"
    ]
    return {
        "candidates": results,
        "blocked": blockers,
        "all_mergeable": bool(results) and not blockers and all(r["mergeable"] for r in results),
    }


if __name__ == "__main__":
    raise SystemExit(main())
