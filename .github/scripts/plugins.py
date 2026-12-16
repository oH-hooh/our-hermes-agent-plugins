"""Plugin discovery, consistency checks and release metadata for CI.

Every directory ``plugins/<name>/`` holding a ``plugin.yaml`` is a plugin.
Run through uv so the YAML and version parsers are available:

    uv run --no-project --python 3.14 --with 'pyyaml>=6,<7' --with 'packaging>=24' \
        python .github/scripts/plugins.py <command> ...

Commands:
    discover   Build the CI job matrices (GitHub outputs: plugins, tests, hermes).
    check      Validate each named plugin's metadata (all plugins when none given).
    release    Validate a ``<plugin>-v<version>`` tag and write release notes and
               a draft catalog entry.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tomllib
from pathlib import Path

import yaml
from packaging.specifiers import SpecifierSet

ROOT = Path(__file__).resolve().parents[2]
PLUGINS = ROOT / "plugins"
HERMES_REPO = "https://github.com/NousResearch/hermes-agent.git"
PYTHONS = ["3.11", "3.12", "3.13", "3.14"]
# Files outside plugins/ whose change re-runs every plugin.
SHARED = ("pyproject.toml", "uv.lock", ".github/")
SEMVER_TAG = re.compile(r"^v(\d+)\.(\d+)\.(\d+)$")
FLOOR = re.compile(r">=\s*(\d+)\.(\d+)(?:\.(\d+))?")
TAG = re.compile(r"^(?P<plugin>[a-z0-9][a-z0-9-]*)-v(?P<version>\d+\.\d+\.\d+(?:[-.+][0-9A-Za-z.-]+)?)$")


class Plugin:
    def __init__(self, name: str):
        self.name = name
        self.dir = PLUGINS / name
        self.manifest = yaml.safe_load((self.dir / "plugin.yaml").read_text(encoding="utf-8")) or {}
        self.pyproject = tomllib.loads((self.dir / "pyproject.toml").read_text(encoding="utf-8"))

    @property
    def project(self) -> dict:
        return self.pyproject.get("project", {})

    @property
    def version(self) -> str:
        return str(self.manifest.get("version", ""))

    def pythons(self) -> list[str]:
        """Oldest and newest supported Python, from ``requires-python``."""
        spec = SpecifierSet(self.project.get("requires-python", ""))
        ok = [v for v in PYTHONS if spec.contains(f"{v}.0") or spec.contains(f"{v}.99")]
        return sorted({ok[0], ok[-1]}, key=PYTHONS.index) if ok else []

    def hermes_floor(self) -> str | None:
        """``vX.Y.Z`` tag for the ``requires_hermes`` floor, if one is declared."""
        m = FLOOR.search(str(self.manifest.get("requires_hermes", "")))
        return f"v{m[1]}.{m[2]}.{m[3] or 0}" if m else None

    def has_runtime_runner(self) -> bool:
        return (self.dir / "scripts" / "test_runtime.py").is_file()

    def changelog_section(self, version: str) -> str | None:
        """Body of the ``## [version]`` (or ``## version``) section of CHANGELOG.md."""
        path = self.dir / "CHANGELOG.md"
        if not path.is_file():
            return None
        heading = re.compile(rf"^##\s+\[?v?{re.escape(version)}\]?(\s|$)")
        body: list[str] | None = None
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.startswith("## "):
                if body is not None:
                    break
                if heading.match(line):
                    body = []
                    continue
            if body is not None:
                body.append(line)
        return "\n".join(body).strip() if body is not None else None


def all_plugins() -> list[str]:
    return sorted(p.parent.name for p in PLUGINS.glob("*/plugin.yaml"))


def git(*args: str) -> str:
    return subprocess.run(["git", *args], cwd=ROOT, check=True, capture_output=True, text=True).stdout


def hermes_tags() -> list[str]:
    """Stable SemVer release tags of Hermes, oldest first (CalVer ``v2026.*`` excluded)."""
    out = git("ls-remote", "--tags", "--refs", HERMES_REPO)
    tags = [line.rsplit("/", 1)[-1] for line in out.splitlines()]
    stable = [(tuple(map(int, m.groups())), t) for t in tags if (m := SEMVER_TAG.match(t)) and int(m[1]) < 2000]
    return [t for _, t in sorted(stable)]


def output(**values: object) -> None:
    """Write GitHub step outputs (or print them when run locally)."""
    lines = [f"{k}={v if isinstance(v, str) else json.dumps(v, separators=(',', ':'))}" for k, v in values.items()]
    target = os.environ.get("GITHUB_OUTPUT")
    if target:
        with open(target, "a", encoding="utf-8") as fh:
            fh.write("\n".join(lines) + "\n")
    print("\n".join(lines))


def cmd_discover(args: argparse.Namespace) -> int:
    known = all_plugins()
    if args.plugins:
        names = json.loads(args.plugins)
        unknown = sorted(set(names) - set(known))
        if unknown:
            sys.exit(f"Unknown plugin(s): {', '.join(unknown)}")
    elif args.base:
        changed = git("diff", "--name-only", f"{args.base}...HEAD").splitlines()
        if any(f.startswith(SHARED) for f in changed):
            names = known
        else:
            names = sorted({f.split("/")[1] for f in changed if f.startswith("plugins/") and f.count("/") >= 2} & set(known))
    else:
        names = known

    tags = hermes_tags() if names else []
    latest = tags[-1] if tags else None
    tests, hermes = [], []
    for name in names:
        plugin = Plugin(name)
        tests += [{"plugin": name, "python": py} for py in plugin.pythons()]
        floor = plugin.hermes_floor()
        if floor and floor not in tags:
            sys.exit(f"{name}: requires_hermes floor {floor} is not a Hermes release tag")
        for tag in dict.fromkeys(t for t in (floor, latest) if t):
            hermes.append({"plugin": name, "hermes": tag, "runtime": plugin.has_runtime_runner()})
    output(plugins=names, tests=tests, hermes=hermes)
    return 0


def check(plugin: Plugin) -> list[str]:
    errors = []
    m = plugin.manifest
    if m.get("name") != plugin.name:
        errors.append(f"plugin.yaml name {m.get('name')!r} does not match directory {plugin.name!r}")
    if not plugin.version:
        errors.append("plugin.yaml has no version")
    elif plugin.project.get("version") != plugin.version:
        errors.append(f"pyproject version {plugin.project.get('version')!r} != plugin.yaml version {plugin.version!r}")
    if "requires_hermes" in m and not plugin.hermes_floor():
        errors.append(f"requires_hermes {m['requires_hermes']!r} has no '>=X.Y.Z' floor")
    if not plugin.pythons():
        errors.append("requires-python matches none of " + ", ".join(PYTHONS))
    manifest_deps = sorted(m.get("python_dependencies") or [])
    project_deps = sorted(plugin.project.get("dependencies") or [])
    if manifest_deps != project_deps:
        errors.append(f"plugin.yaml python_dependencies {manifest_deps} != pyproject dependencies {project_deps}")
    if "dev" not in plugin.pyproject.get("dependency-groups", {}):
        errors.append("pyproject.toml has no [dependency-groups] dev (test dependencies)")
    if not (plugin.dir / "tests").is_dir():
        errors.append("no tests/ directory")
    return errors


def cmd_check(args: argparse.Namespace) -> int:
    failed = False
    for name in args.plugins or all_plugins():
        plugin = Plugin(name)
        for error in check(plugin):
            failed = True
            print(f"::error file=plugins/{name}/plugin.yaml::{name}: {error}")
        if plugin.changelog_section(plugin.version) is None:
            print(f"::warning file=plugins/{name}/CHANGELOG.md::{name}: no CHANGELOG.md entry for "
                  f"{plugin.version}; releasing this version will fail until one is added")
        if not failed:
            print(f"{name} {plugin.version}: ok")
    return 1 if failed else 0


def catalog_entry(plugin: Plugin, repo_url: str, sha: str) -> str:
    m = plugin.manifest
    entry = {
        "name": plugin.name,
        "repo": repo_url,
        "sha": sha,
        "subdir": f"plugins/{plugin.name}",
        "version": plugin.version,
        "description": m.get("description", ""),
        "maintainer": "TODO",
        "tier": "community",
        "category": "general",
        "requires_hermes": m.get("requires_hermes"),
        "readme": True,
        "platforms": [],
        "capabilities": {
            "provides_tools": m.get("provides_tools") or [],
            "provides_hooks": m.get("provides_hooks") or [],
            "provides_middleware": m.get("provides_middleware") or [],
            "requires_env": m.get("requires_env") or [],
        },
    }
    entry = {k: v for k, v in entry.items() if v is not None}
    header = (
        f"# Draft plugin-catalog/{plugin.name}.yaml for NousResearch/hermes-agent.\n"
        "# Before opening the catalog PR: set maintainer and category, and extend the\n"
        "# description with the disclosures admission rule 13 asks for.\n"
    )
    body = yaml.safe_dump(entry, sort_keys=False, allow_unicode=True, width=1000)
    # The catalog asks for a quoted version string.
    body = re.sub(r"^version: .*$", f"version: {json.dumps(plugin.version)}", body, count=1, flags=re.M)
    return header + body


def cmd_release(args: argparse.Namespace) -> int:
    m = TAG.match(args.tag)
    if not m:
        sys.exit(f"Tag {args.tag!r} is not <plugin>-v<version>")
    name, version = m["plugin"], m["version"]
    if name not in all_plugins():
        sys.exit(f"Tag {args.tag!r} names no plugin under plugins/")
    plugin = Plugin(name)
    errors = check(plugin)
    if plugin.version != version:
        errors.append(f"tag version {version} != plugin.yaml version {plugin.version}")
    notes = plugin.changelog_section(version)
    if not notes:
        errors.append(f"plugins/{name}/CHANGELOG.md has no non-empty '## [{version}]' section")
    if errors:
        for error in errors:
            print(f"::error::{name}: {error}")
        return 1
    Path(args.notes_out).write_text(notes + "\n", encoding="utf-8")
    Path(args.catalog_out).write_text(catalog_entry(plugin, args.repo_url, args.sha), encoding="utf-8")
    output(plugin=name, version=version)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("discover")
    group = p.add_mutually_exclusive_group()
    group.add_argument("--plugins", help="JSON list of plugin names to run")
    group.add_argument("--base", help="Run only plugins changed since this ref (all on shared changes)")
    p.set_defaults(func=cmd_discover)

    p = sub.add_parser("check")
    p.add_argument("plugins", nargs="*")
    p.set_defaults(func=cmd_check)

    p = sub.add_parser("release")
    p.add_argument("tag")
    p.add_argument("--sha", required=True, help="Commit the tag points at")
    p.add_argument("--repo-url", required=True)
    p.add_argument("--notes-out", required=True)
    p.add_argument("--catalog-out", required=True)
    p.set_defaults(func=cmd_release)

    args = parser.parse_args()
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
