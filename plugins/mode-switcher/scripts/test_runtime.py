"""Run contract tests with explicit Hermes and pytest environments.

Probe Hermes through its bootstrap, then use a clean child without site startup
so editable-package finders cannot silently redirect the selected source tree.
"""

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile


PLUGIN_DIR = Path(__file__).resolve().parents[1]


def probe(python, code, *args):
    with tempfile.TemporaryDirectory(prefix="mode-probe-") as home:
        env = os.environ.copy()
        env["HERMES_HOME"] = home
        result = subprocess.run(
            [str(python), "-I", "-c", code, *map(str, args)],
            capture_output=True, text=True, check=False, env=env,
        )
    if result.returncode:
        raise RuntimeError(f"Environment probe failed:\n{result.stderr}")
    for line in reversed(result.stdout.splitlines()):
        if line.startswith("MODE_RUNTIME_INFO="):
            return json.loads(line.removeprefix("MODE_RUNTIME_INFO="))
    raise RuntimeError(f"Environment probe returned no metadata:\n{result.stdout}")


def run_child(info):
    source = Path(info["source"])
    # -S disables .pth execution and editable import finders. Add only the
    # explicitly probed dependency directories, with selected Hermes first.
    sys.path.insert(0, str(source))
    sys.path.extend(info["dependencies"])
    sys.path.extend(info["pytest_paths"])
    os.environ["MODE_SWITCHER_HERMES_INTEGRATION"] = "1"
    os.environ["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] = "1"
    import hermes_cli.plugins
    import pytest
    from hermes_cli.plugins_manifest import running_hermes_version, version_satisfies

    actual = Path(hermes_cli.plugins.__file__).resolve()
    if not actual.is_relative_to(source):
        raise RuntimeError(f"Wrong Hermes source imported: {actual}")
    version = running_hermes_version()
    if version == "unknown":
        print("Hermes has no version metadata; loader policy permits this source checkout.", flush=True)
    if not version_satisfies(">=0.22.6", version):
        raise RuntimeError(f"Selected Hermes reports {version}; Mode Switcher requires >=0.22.6")
    print(f"Hermes source: {source}", flush=True)
    print(f"Hermes version: {version}", flush=True)
    print(f"Python: {sys.version.split()[0]} ({sys.executable})", flush=True)
    print(f"pytest: {pytest.__version__}", flush=True)
    return pytest.main([
        str(PLUGIN_DIR / "tests"), "-q", "-c", str(PLUGIN_DIR / "pytest.ini"),
        f"--basetemp={info['basetemp']}",
    ])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--hermes-source", type=Path, required=True,
                        help="Hermes checkout to test (>=0.22.6)")
    parser.add_argument("--hermes-python", type=Path, required=True,
                        help="Python executable in that Hermes installation")
    parser.add_argument("--pytest-python", type=Path, default=Path(sys.executable),
                        help="Python with pytest installed (default: this interpreter)")
    parser.add_argument("--scratch", type=Path,
                        help="Parent directory for isolated test files")
    args = parser.parse_args()
    source = args.hermes_source.expanduser().resolve()
    if not (source / "hermes_cli" / "plugins.py").is_file():
        parser.error("--hermes-source must contain hermes_cli/plugins.py")
    runtime = probe(args.hermes_python.expanduser(), '''
import json, pathlib, sys
sys.path.insert(0, sys.argv[1])
import hermes_bootstrap
paths = [p for p in sys.path if p and pathlib.Path(p).is_dir()
         and pathlib.Path(p).name in ("site-packages", "dist-packages")]
print("MODE_RUNTIME_INFO=" + json.dumps({"python": sys.executable, "dependencies": paths}))
''', source)
    test_env = probe(args.pytest_python.expanduser(), '''
import json, pathlib, sys, pytest
paths = [p for p in sys.path if p and pathlib.Path(p).is_dir()
         and pathlib.Path(p).name in ("site-packages", "dist-packages")]
print("MODE_RUNTIME_INFO=" + json.dumps({"paths": paths}))
''')
    scratch = args.scratch
    if scratch is None:
        home = os.environ.get("HERMES_HOME")
        scratch = Path(home) / "cache" / "scratch" if home else Path.home() / ".cache" / "hermes-mode-switcher"
    scratch = scratch.expanduser().resolve()
    scratch.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="runtime-", dir=scratch) as work:
        info = {**runtime, "source": str(source), "pytest_paths": test_env["paths"],
                "basetemp": str(Path(work) / "pytest")}
        env = os.environ.copy()
        env.pop("PYTHONPATH", None)
        env.pop("PYTHONHOME", None)
        env["TMPDIR"] = work
        env["HERMES_HOME"] = str(Path(work) / "home")
        env["PYTEST_ADDOPTS"] = ""
        result = subprocess.run(
            [runtime["python"], "-I", "-S", str(Path(__file__).resolve()),
             "--child", json.dumps(info)], env=env, check=False,
        )
        return result.returncode


if __name__ == "__main__":
    try:
        if len(sys.argv) == 3 and sys.argv[1] == "--child":
            raise SystemExit(run_child(json.loads(sys.argv[2])))
        raise SystemExit(main())
    except (OSError, RuntimeError) as exc:
        print(f"Runtime test setup failed: {exc}", file=sys.stderr)
        raise SystemExit(2)
