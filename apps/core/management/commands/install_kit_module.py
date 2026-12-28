"""Install a portable module and its hard dependencies from a trusted source kit.

Usage in a generated project:
    python manage.py install_kit_module storage --source ../primarykit --dry-run
    python manage.py install_kit_module storage --source ../primarykit
    python manage.py install_kit_module inventory --source ../primarykit
Restart Django afterwards. Generate and commit migrations for modules whose
manifest declares ``migration_policy="client"``; ``bundled`` modules ship theirs.

Self-contained on purpose: this file is copied into clients, so it never imports
``scripts.*`` or any Python from the source checkout. Manifests are read statically.
"""

import ast
import hashlib
import json
import os
import re
import shutil
import subprocess
import tomllib
from pathlib import Path
from tempfile import TemporaryDirectory

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from apps.core.doctor import _manifest as _validate_manifest
from apps.core.doctor import _mode

MODULE_NAME = re.compile(r"^[a-z][a-z0-9_]*$")
NEVER_COPIED = ("__pycache__", "*.pyc", ".pytest_cache")


def _declared_dependencies(source: Path, name: str) -> tuple[str, ...]:
    """Read only literal metadata, never import/execute code from source kit."""
    if not MODULE_NAME.fullmatch(name):
        raise CommandError("Invalid module name.")
    directory = source / "apps" / name
    path = directory / "manifest.py"
    if not path.is_file() or not (directory / "apps.py").is_file():
        raise CommandError(f"Missing installable module apps/{name} in {source}")
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        definitions = [
            stmt.value
            for stmt in tree.body
            if isinstance(stmt, ast.Assign)
            and any(
                isinstance(target, ast.Name) and target.id == "MODULE" for target in stmt.targets
            )
        ]
        if len(definitions) != 1 or not isinstance(definitions[0], ast.Call):
            raise ValueError("Expected one Module() declaration")
        values = {kw.arg: kw.value for kw in definitions[0].keywords}
        if ast.literal_eval(values["name"]) != name:
            raise ValueError("Manifest name mismatch")
        requires = ast.literal_eval(values.get("requires", ast.Tuple(elts=[], ctx=ast.Load())))
        if not isinstance(requires, tuple) or not all(
            isinstance(dep, str) and MODULE_NAME.fullmatch(dep) for dep in requires
        ):
            raise ValueError("Dependencies must be a tuple of module names")
        return requires
    except (SyntaxError, ValueError, KeyError, TypeError) as exc:
        raise CommandError(f"Invalid module manifest: {path}") from exc


def install_order(*, source: Path, existing: set[str], requested: str) -> list[str]:
    ordered: list[str] = []
    visiting: set[str] = set()
    processed: set[str] = set()

    def visit(name: str):
        if name in processed:
            return
        if name in visiting:
            raise CommandError(f"Cyclic dependency at {name}")
        visiting.add(name)
        for dependency in _declared_dependencies(source, name):
            visit(dependency)
        visiting.remove(name)
        processed.add(name)
        if name not in existing:
            ordered.append(name)

    visit(requested)
    return ordered


def _copy_ignore(module: Path, policy: str):
    """Skip caches and, unless the history is bundled, the module's migrations."""
    caches = shutil.ignore_patterns(*NEVER_COPIED)

    def ignore(directory, names):
        ignored = set(caches(directory, names))
        if policy != "bundled" and Path(directory) == module:
            ignored.add("migrations")
        return ignored

    return ignore


def _declaration(manifest: Path) -> dict[str, ast.expr]:
    """Keyword arguments of ``MODULE = Module(...)``, parsed and never executed."""
    call = next(
        node.value
        for node in ast.parse(manifest.read_text(encoding="utf-8")).body
        if isinstance(node, ast.Assign)
        and any(isinstance(t, ast.Name) and t.id == "MODULE" for t in node.targets)
    )
    return {keyword.arg: keyword.value for keyword in call.keywords}


def _literal(declaration: dict[str, ast.expr], name: str, default):
    return ast.literal_eval(declaration[name]) if name in declaration else default


def _inspect_modules(apps: Path, order: list[str]) -> dict[str, str]:
    """Check module trees under ``apps`` and return each migration policy.

    Runs on the source before anything is written and again on the staged copy,
    so the bytes that get installed are the bytes that were validated. Manifests
    are parsed by this project's own static validator and never executed.
    """
    policies = {}
    for name in order:
        module = apps / name
        manifest = module / "manifest.py"
        if module.is_symlink() or manifest.is_symlink():
            raise CommandError(f"Refusing symlinked source path: apps/{name}")
        try:
            _validate_manifest(manifest, name)
            policy = _literal(_declaration(manifest), "migration_policy", "none")
        except (OSError, SyntaxError, ValueError, KeyError, TypeError) as exc:
            raise CommandError(
                f"apps/{name}/manifest.py is not supported by this project's module "
                f"registry ({exc}). Upgrade this project's apps/core first; "
                "no modules installed."
            ) from exc
        ignore = _copy_ignore(module, policy)
        for current, directories, files in os.walk(module, followlinks=False):
            ignored = ignore(current, directories + files)
            for entry in (*directories, *files):
                if entry not in ignored and (Path(current) / entry).is_symlink():
                    relative = (Path(current) / entry).relative_to(apps).as_posix()
                    raise CommandError(f"Refusing symlinked source path: apps/{relative}")
            directories[:] = [entry for entry in directories if entry not in ignored]
        # A bundled owner without history must never get a regenerated schema.
        if policy == "bundled" and not any((module / "migrations").glob("[0-9]*.py")):
            raise CommandError(f"Bundled migrations missing for {name}")
        policies[name] = policy
    return policies


def _git(source: Path, *arguments: str) -> str | None:
    try:
        done = subprocess.run(
            ["git", "-C", str(source), *arguments], capture_output=True, text=True, check=False
        )
    except OSError:  # Exported archives and minimal images may lack Git.
        return None
    return done.stdout if done.returncode == 0 else None


def _trusted_source_ref(source: Path, name: str, staged: Path) -> str | None:
    """Return HEAD only when it really is the ancestor of the installed bytes.

    Mirrors the generator's clean-Git-root rule for this one module, and also
    requires every installed file to equal its committed blob, which catches
    ignored files and index flags that ``git status`` does not report.
    """
    top = _git(source, "rev-parse", "--show-toplevel")
    head = (_git(source, "rev-parse", "--verify", "HEAD") or "").strip()
    if not top or Path(top.strip()).resolve() != source:
        return None
    if not re.fullmatch(r"[0-9a-f]{40,64}", head):
        return None
    prefix = f"apps/{name}/"
    dirty = _git(source, "status", "--porcelain=v1", "--untracked-files=all", "--", prefix)
    listing = _git(source, "ls-tree", "-r", "-z", "--full-tree", head, "--", prefix)
    if dirty is None or dirty.strip() or listing is None:
        return None
    committed = {}
    for record in filter(None, listing.split("\0")):
        details, path = record.split("\t", 1)
        mode, kind, blob = details.split()
        if kind != "blob" or mode not in {"100644", "100755"}:
            return None  # Committed symlinks or submodules are not plain source.
        committed[path.removeprefix(prefix)] = blob
    algorithm = "sha1" if len(head) == 40 else "sha256"
    for path in staged.rglob("*"):
        if not path.is_file():
            continue
        data = path.read_bytes()
        digest = hashlib.new(algorithm, b"blob %d\0" % len(data) + data).hexdigest()
        if committed.get(path.relative_to(staged).as_posix()) != digest:
            return None
    # A deleted runtime file would make the recorded snapshot differ from HEAD.
    runtime = {
        path
        for path in committed
        if path.endswith(".py") and not {"migrations", "tests"} & set(Path(path).parts)
    }
    return head if runtime == set(_module_fingerprint(staged)) else None


def _module_fingerprint(folder: Path) -> dict[str, str]:
    """Snapshot copied runtime Python files, matching the project generator."""
    return {
        path.relative_to(folder).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(folder.rglob("*.py"))
        if not {"migrations", "tests", "__pycache__"} & set(path.parts)
    }


def _updated_origin(
    origin: Path, order: list[str], stage: Path, source: Path, policies: dict[str, str]
) -> str | None:
    """Prepare provenance before moving any module into the running project."""
    if not origin.is_file():
        return None  # Provenance is optional for existing client projects.
    try:
        data = json.loads(origin.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise CommandError("Cannot read client provenance; no modules installed.") from exc
    if not isinstance(data, dict):
        raise CommandError("Invalid client provenance object; no modules installed.")
    included = data.get("included_apps")
    fingerprints = data.get("module_fingerprints")
    if (
        not isinstance(included, list)
        or not all(isinstance(name, str) for name in included)
        or not isinstance(fingerprints, dict)
    ):
        raise CommandError("Invalid client provenance metadata; no modules installed.")
    # Older provenance has no per-module policies; start recording from now on.
    pinned = data.setdefault("module_migration_policies", {})
    if not isinstance(pinned, dict):
        raise CommandError("Invalid provenance migration policies; no modules installed.")
    # A leftover pin is a recorded history decision: never overwrite it silently.
    if set(order) & (set(included) | set(fingerprints) | set(pinned)):
        raise CommandError("Client provenance already names a module missing on disk.")
    pinned.update({name: policies[name] for name in order})

    for name in order:
        fingerprints[name] = _module_fingerprint(stage / name)
    data["included_apps"] = sorted(set(included) | set(order))
    module_refs = data.setdefault("module_source_refs", {})
    module_versions = data.setdefault("module_versions", {})
    if not isinstance(module_refs, dict) or not isinstance(module_versions, dict):
        raise CommandError("Invalid version tracking metadata; no modules installed.")
    source_version = tomllib.loads((source / "pyproject.toml").read_text(encoding="utf-8"))[
        "project"
    ]["version"]
    for name in order:
        # Dirty or non-Git sources still install, but claim no immutable ancestor.
        source_ref = _trusted_source_ref(source, name, stage / name)
        if source_ref:
            module_refs[name] = source_ref
        module_versions[name] = source_version
    # Record schema mode on first installation. Never rewrite an existing pin.
    schema_modes = data.setdefault("schema_modes", {})
    if not isinstance(schema_modes, dict):
        raise CommandError("Invalid provenance schema_modes; no modules installed.")
    settings_file = origin.parent / "config" / "settings" / "base.py"
    for name in order:
        if name not in {"catalog", "inventory"} or name in schema_modes:
            continue
        if not settings_file.is_file():
            raise CommandError("Missing settings file for schema mode pinning.")
        tree = ast.parse(settings_file.read_text(encoding="utf-8"))
        values = [
            node.value
            for node in tree.body
            if isinstance(node, ast.Assign)
            and any(
                isinstance(target, ast.Name) and target.id == f"{name.upper()}_MODE"
                for target in node.targets
            )
        ]
        if len(values) != 1:
            raise CommandError(f"Cannot detect pinned {name} schema mode")
        try:
            mode = ast.literal_eval(values[0])
        except (SyntaxError, ValueError, TypeError) as exc:
            raise CommandError(f"Invalid {name} schema mode") from exc
        if mode not in {"tenant", "standalone"}:
            raise CommandError(f"Invalid {name} schema mode")
        schema_modes[name] = mode
    return json.dumps(data, indent=2, ensure_ascii=False) + "\n"


def _stage_modules(
    source: Path, stage: Path, order: list[str], existing: set[str], policies: dict[str, str]
) -> None:
    """Build in ``stage`` the exact folders that installation moves into ``apps/``."""
    for name in order:
        module = source / "apps" / name
        # Never dereference a link that appears after the preflight.
        shutil.copytree(
            module,
            stage / name,
            ignore=_copy_ignore(module, policies[name]),
            symlinks=True,
        )
    # Validate the staged bytes themselves before anything is moved.
    if _inspect_modules(stage, order) != policies:
        raise CommandError("Source manifests changed during installation.")
    final = existing | set(order)
    if "storage" in order and "organizations" not in final:
        # Tenant test modules require optional Organizations models.
        for name in ("test_storage.py", "test_seaweedfs_integration.py"):
            (stage / "storage" / "tests" / name).unlink(missing_ok=True)


def _follow_up(order: list[str], policies: dict[str, str]) -> list[str]:
    """Commands the operator runs after installing; the installer runs none."""
    client = [name for name in order if policies[name] == "client"]
    commands = [f"python manage.py makemigrations {' '.join(client)}"] if client else []
    if client or "bundled" in {policies[name] for name in order}:
        commands.append("python manage.py migrate")
    return commands


def _compare_present(source_module: Path, project_module: Path) -> tuple[list[str], list[str]]:
    """Files of a present module that differ from, or are absent from, the project.

    Project symlinks are never followed.
    """
    try:
        policy = _literal(_declaration(source_module / "manifest.py"), "migration_policy", "none")
    except (OSError, SyntaxError, ValueError, TypeError, StopIteration) as exc:
        raise CommandError(f"Invalid module manifest: {source_module}") from exc
    ignore = _copy_ignore(source_module, policy)
    differing, missing = [], []
    for current, directories, files in os.walk(source_module, followlinks=False):
        ignored = ignore(current, directories + files)
        directories[:] = sorted(entry for entry in directories if entry not in ignored)
        for entry in sorted(set(files) - set(ignored)):
            incoming = Path(current) / entry
            relative = incoming.relative_to(source_module)
            target = project_module / relative
            if not target.exists() and not target.is_symlink():
                missing.append(relative.as_posix())
            elif (
                not target.is_file()
                or incoming.is_symlink()
                or target.is_symlink()
                or not target.resolve().is_relative_to(project_module.resolve())
                or incoming.read_bytes() != target.read_bytes()
            ):
                differing.append(relative.as_posix())
    return sorted(differing), sorted(missing)


def _contributions(module: Path) -> dict:
    """Settings-facing manifest declarations of an already validated module."""
    declaration = _declaration(module / "manifest.py")
    env_settings = declaration["env_settings"].elts if "env_settings" in declaration else []
    fields = (tuple(ast.literal_eval(arg) for arg in item.args) for item in env_settings)
    return {
        "env_settings": [
            {"name": name, "kind": kind, "default": default} for name, kind, default in fields
        ],
        "middleware": list(_literal(declaration, "middleware", ())),
        "throttle_rates": dict(_literal(declaration, "throttle_rates", ())),
        "job_handlers": dict(_literal(declaration, "job_handlers", ())),
    }


def _routes(module: Path, mode: str | None, installed: set[str]) -> list[dict]:
    """Manifest routes, and whether this project would register each one.

    Raises ValueError when a manifest builds its routes from non-literals.
    """
    declaration = _declaration(module / "manifest.py")
    calls = declaration["routes"].elts if "routes" in declaration else []
    routes = []
    for call in calls:
        if not isinstance(call, ast.Call):
            raise ValueError("Route() call expected")
        values = dict(zip(("prefix", "requires", "mode", "urlconf"), call.args, strict=False))
        values |= {keyword.arg: keyword.value for keyword in call.keywords}
        route = {"requires": (), "mode": None} | {
            key: ast.literal_eval(value) for key, value in values.items() if key != "urlconf"
        }
        routes.append(
            {
                "prefix": route["prefix"],
                "requires": list(route["requires"]),
                "mode": route["mode"],
                "active": route["mode"] in {None, mode} and set(route["requires"]) <= installed,
            }
        )
    return routes


def build_plan(*, source: Path, destination: Path, requested: str, existing: set[str]) -> dict:
    """Describe an installation without writing to the project.

    Modules are staged in a system temporary directory and pass the same checks
    as a real installation, so whatever would refuse it is raised here too.
    """
    closure = install_order(source=source, existing=set(), requested=requested)
    order = [name for name in closure if name not in existing]
    if order and (source / "apps").is_symlink():
        raise CommandError("Refusing symlinked source path: apps")
    policies = _inspect_modules(source / "apps", order)
    origin = destination / "primarykit-origin.json"
    modules, warnings, updates = [], [], []
    with TemporaryDirectory(prefix="primarykit-plan-") as temp:
        stage = Path(temp)
        try:
            if order:
                _stage_modules(source, stage, order, existing, policies)
                for name in order:
                    target = destination / "apps" / name
                    if target.exists() or target.is_symlink():
                        raise CommandError(f"Module already exists: {target}")
                if _updated_origin(origin, order, stage, source, policies) is not None:
                    updates.append(origin.name)
        except (OSError, ValueError, CommandError) as exc:
            raise CommandError(f"Module installation would fail: {exc}") from exc
        for name in closure:
            installed = destination / "apps" / name
            if name in order:
                created = sorted(
                    f"apps/{name}/{path.relative_to(stage / name).as_posix()}"
                    for path in (stage / name).rglob("*")
                    if path.is_file()
                )
                mode = _mode(
                    destination / "config" / "settings" / "base.py", f"{name.upper()}_MODE"
                )
                try:
                    routes = _routes(stage / name, mode, existing | set(order))
                except (ValueError, KeyError, TypeError, AttributeError):
                    routes = []
                    warnings.append(f"Routes of {name} are not literal and are not listed.")
                modules.append(
                    {
                        "name": name,
                        "status": "install",
                        "migration_policy": policies[name],
                        "creates": created,
                        "differs": [],
                        "missing": [],
                        "routes": routes,
                        **_contributions(stage / name),
                    }
                )
                continue
            policy = None
            if (installed / "manifest.py").is_file():
                try:
                    declaration = _declaration(installed / "manifest.py")
                    policy = _literal(declaration, "migration_policy", "none")
                except (OSError, SyntaxError, ValueError, TypeError, StopIteration):
                    warnings.append(f"apps/{name}/manifest.py in this project cannot be read.")
            else:
                warnings.append(
                    f"apps/{name}/ exists without manifest.py: the installer treats it as "
                    "present and will not install the kit module."
                )
            differs, missing = _compare_present(source / "apps" / name, installed)
            modules.append(
                {
                    "name": name,
                    "status": "present",
                    "migration_policy": policy,
                    "creates": [],
                    "differs": [f"apps/{name}/{path}" for path in differs],
                    "missing": [f"apps/{name}/{path}" for path in missing],
                }
            )

    # Schema modes come from this project; installation never changes them.
    schema_modes = {}
    for name in ("catalog", "inventory"):
        if name not in closure:
            continue
        setting = f"{name.upper()}_MODE"
        mode = _mode(destination / "config" / "settings" / "base.py", setting)
        schema_modes[setting] = mode
        needed = {"organizations"} | ({"catalog"} if name == "inventory" else set())
        missing = sorted(needed - existing - set(order))
        if mode not in {"tenant", "standalone"}:
            warnings.append(f"Pin {setting} to 'standalone' or 'tenant' before makemigrations.")
        elif mode == "tenant" and missing:
            warnings.append(
                f"{setting} is 'tenant' but {', '.join(missing)} will be missing: "
                "Django will not start."
            )
    return {
        "module": requested,
        "source": str(source),
        "project": str(destination),
        "install_order": order,
        "modules": modules,
        "updates": updates,
        "schema_modes": schema_modes,
        "follow_up": _follow_up(order, policies),
        "warnings": warnings,
    }


def render_plan(plan: dict) -> str:
    order = plan["install_order"]
    lines = [
        "Will install: " + ", ".join(order)
        if order
        else "Module and all dependencies are already present.",
        "Dry run: nothing was written to the project.",
        "",
        "Dependency closure, in install order:",
    ]
    for module in plan["modules"]:
        policy = module["migration_policy"] or "unknown"
        lines.append(f"  {module['name']}: {module['status']} (migrations: {policy})")
    for module in plan["modules"]:
        name = module["name"]
        if module["status"] == "install":
            lines += ["", f"{name}: creates {len(module['creates'])} files"]
            lines += [f"  {path}" for path in module["creates"]]
            for field in module["env_settings"]:
                default = field["default"]
                lines.append(f"  env {field['name']} ({field['kind']}, default {default!r})")
            lines += [f"  middleware {path}" for path in module["middleware"]]
            lines += [f"  throttle rate {k} = {v}" for k, v in module["throttle_rates"].items()]
            lines += [f"  job handler {k} = {v}" for k, v in module["job_handlers"].items()]
            for route in module["routes"]:
                note = "" if route["active"] else " (not registered in this project)"
                lines.append(f"  route {route['prefix']}{note}")
        elif module["differs"] or module["missing"]:
            lines += [
                "",
                f"{name}: already present. The real command leaves it as it is "
                "(see scripts/module_upgrade.py in the kit).",
            ]
            for key in ("differs", "missing"):
                lines += [f"  {key}: {path}" for path in module[key]]
    if plan["updates"]:
        lines += ["", "Also updates: " + ", ".join(plan["updates"])]
    if plan["schema_modes"]:
        lines += ["", "Schema mode pins in config/settings/base.py:"]
        lines += [f"  {key} = {value!r}" for key, value in plan["schema_modes"].items()]
    if order:
        lines += ["", "After installing, restart Django."]
        if plan["follow_up"]:
            lines.append("Then run:")
            lines += [f"  {command}" for command in plan["follow_up"]]
    lines += [f"WARNING: {warning}" for warning in plan["warnings"]]
    return "\n".join(lines)


class Command(BaseCommand):
    help = "Copy a selected PrimaryKit module and all required module folders."

    def add_arguments(self, parser):
        parser.add_argument("module")
        parser.add_argument(
            "--source", required=True, type=Path, help="Trusted PrimaryKit checkout"
        )
        parser.add_argument(
            "--dry-run", action="store_true", help="Print the plan; write nothing to the project"
        )
        parser.add_argument("--json", action="store_true", help="Print the --dry-run plan as JSON")

    def handle(self, *args, **options):
        if options.get("json") and not options["dry_run"]:
            raise CommandError("--json is only available with --dry-run.")
        source = options["source"].expanduser().resolve()
        destination = Path(settings.BASE_DIR).resolve()
        if source == destination:
            raise CommandError("Use a separate PrimaryKit checkout as source.")
        if not (source / "apps").is_dir() or not (destination / "apps").is_dir():
            raise CommandError("Expected apps/ in both source and destination.")
        existing = {path.name for path in (destination / "apps").iterdir() if path.is_dir()}
        if options["dry_run"]:
            try:
                plan = build_plan(
                    source=source,
                    destination=destination,
                    requested=options["module"],
                    existing=existing,
                )
            except (OSError, SyntaxError, ValueError) as exc:
                raise CommandError(f"Cannot build the installation plan: {exc}") from exc
            as_json = options.get("json")
            self.stdout.write(
                json.dumps(plan, indent=2, ensure_ascii=False) if as_json else render_plan(plan)
            )
            return
        order = install_order(source=source, existing=existing, requested=options["module"])
        if not order:
            self.stdout.write("Module and all dependencies are already present.")
            return
        if (source / "apps").is_symlink():
            raise CommandError("Refusing symlinked source path: apps")
        # Read-only preflight, shared with the --dry-run plan.
        policies = _inspect_modules(source / "apps", order)
        self.stdout.write("Will install: " + ", ".join(order))

        # Copy outside active module paths first. On failure, remove new folders.
        created = []
        try:
            with TemporaryDirectory(prefix=".primarykit-install-", dir=destination) as temp:
                stage = Path(temp)
                _stage_modules(source, stage, order, existing, policies)
                origin = destination / "primarykit-origin.json"
                updated = _updated_origin(origin, order, stage, source, policies)
                if updated is not None:
                    staged_origin = stage / "primarykit-origin.json"
                    staged_origin.write_text(updated, encoding="utf-8")
                for name in order:
                    target = destination / "apps" / name
                    if target.exists():
                        raise CommandError(f"Module already exists: {target}")
                    (stage / name).rename(target)
                    created.append(target)
                # Single atomic metadata replacement, after all folders are installed.
                # If this fails, the original JSON remains intact and folders roll back.
                if updated is not None:
                    os.replace(staged_origin, origin)
        except (OSError, ValueError, CommandError) as exc:
            for path in reversed(created):
                shutil.rmtree(path, ignore_errors=True)
            raise CommandError(f"Module installation failed: {exc}") from exc
        client = [name for name in order if policies[name] == "client"]
        bundled = [name for name in order if policies[name] == "bundled"]
        steps = ["Installed: " + ", ".join(order) + ". Restart Django."]
        if client:
            steps.append(
                f"Run makemigrations {' '.join(client)}; review and commit the generated "
                "migrations in your project."
            )
        if bundled:
            steps.append(
                f"Bundled history shipped for: {', '.join(bundled)}; "
                "do not generate or edit migrations for them."
            )
        if client or bundled:
            steps.append("Then run migrate.")
        self.stdout.write(self.style.SUCCESS(" ".join(steps)))
