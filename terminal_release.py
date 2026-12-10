"""Select the terminal import graph and build or install a portable source tree."""

import argparse
import ast
import gzip
from hashlib import sha256
import importlib.util
import io
from pathlib import Path
import os
import shlex
import sys
import tarfile
import tempfile


ROOT = Path(__file__).resolve().parent
VERSION = "5.4.0"
LEGACY_TESTS = set("""charge_density error_recovery high_throughput_self_test incar_presets input_generators_lattice
interface_builder interface_scan potcar_manager science_exports structure_model task_bundle
task_database task_preflight vasp_progress xlsx_writer""".split())
DOCS = {"README.md", "INSTALL.md", "QUICKSTART.md", "FEATURE_PARITY.md", "AI.md", "CLUSTER.md", "SCIENCE.md",
        "OPERATIONS.md", "docs/WORKFLOW.md", "docs/JUNCTIONS.md", "VALIDATION.md", "NOTICE.md", "CHANGELOG.md", "CITATION.cff", "LICENSE"}


def imports(path):
    """Collect ordinary and deferred imports without importing scientific libraries."""
    result = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8-sig"))):
        if isinstance(node, ast.Import):
            result.update(alias.name for alias in node.names)
        if isinstance(node, ast.ImportFrom):
            module = node.module or ""
            if node.level:
                package = ".".join(path.relative_to(ROOT).parent.parts)
                module = importlib.util.resolve_name("." * node.level + module, package)
            result.add(module)
            if module in {"app", "app.core"}:
                result.update(module + "." + alias.name for alias in node.names)
    return result


def runtime_files():
    pending = set((ROOT / "app").glob("terminal_*.py")) | set((ROOT / "app").glob("cluster_*.py"))
    pending.update(ROOT / p for p in ("app/main.py", "app/version.py", "app/__init__.py", "app/core/__init__.py"))
    included = set()
    while pending:
        path = pending.pop()
        if path in included:
            continue
        included.add(path)
        for name in imports(path):
            if name.split(".")[0] in {"tkinter", "_tkinter", "tkinterdnd2"} or name.startswith(
                    ("app.ui", "app.core.release_self_test", "matplotlib.backends.backend_tk")):
                raise ValueError(f"Terminal module imports a desktop component: {path.name} -> {name}")
            if name.startswith("app."):
                dependency = ROOT.joinpath(*name.split(".")).with_suffix(".py")
                if dependency.is_file():
                    pending.add(dependency)
    return {p.relative_to(ROOT).as_posix() for p in included}


def docs():
    return set(DOCS)


def tests(runtime):
    chosen = set()
    for path in (ROOT / "tests").glob("test_*.py"):
        name = path.stem[5:]
        if name.startswith(("terminal_", "cluster_")):
            chosen.add(path)
        elif name in LEGACY_TESTS and all(
            not module.startswith("app.") or module in ("app.core",)
            or module.replace(".", "/") + ".py" in runtime for module in imports(path)
        ):
            chosen.add(path)
    return {p.relative_to(ROOT).as_posix() for p in chosen}


def source_files():
    runtime = runtime_files()
    return runtime | tests(runtime) | docs() | {
        "iface", "install.sh", "pyproject.toml", "MANIFEST.in", "setup.py", "terminal_release.py",
        "examples/Al/POSCAR", "tools/verify_terminal.py",
    }


def normalized_bytes(path):
    return path.read_bytes().replace(b"\r\n", b"\n")


def archive(output):
    files = source_files()
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=output.parent, delete=False) as target:
        scratch = Path(target.name)
    try:
        with scratch.open("wb") as stream, gzip.GzipFile(filename="", fileobj=stream, mode="wb", mtime=0) as gz:
            with tarfile.open(fileobj=gz, mode="w|") as bundle:
                for name in sorted(files):
                    data = normalized_bytes(ROOT / name)
                    info = tarfile.TarInfo(f"iface-linux-{VERSION}/{name}")
                    info.mode = 0o755 if name in ("iface", "install.sh") else 0o644
                    info.size = len(data)
                    bundle.addfile(info, io.BytesIO(data))
        os.replace(scratch, output)
    finally:
        scratch.unlink(missing_ok=True)
    print(f"{len(files)} files, SHA-256 {sha256(output.read_bytes()).hexdigest()}")


def install(prefix):
    if sys.version_info < (3, 10):
        raise SystemExit("iface needs Python 3.10 or later")
    prefix = prefix.expanduser().resolve()
    location = prefix / "lib" / "iface" / VERSION
    bin_dir = prefix / "bin"
    launcher = bin_dir / "iface"
    module_files = runtime_files() | docs() | {"examples/Al/POSCAR"}
    location.parent.mkdir(parents=True, exist_ok=True)
    bin_dir.mkdir(parents=True, exist_ok=True)
    marker = "# managed by iface terminal installer"
    if launcher.is_symlink() or (launcher.exists() and marker not in launcher.read_text(errors="replace")[:150]):
        raise ValueError(f"Existing launcher belongs to another installation: {launcher}")
    if location.exists():
        if any(not (location / n).is_file() or (location / n).read_bytes() != normalized_bytes(ROOT / n)
               for n in module_files):
            raise ValueError(f"Existing version directory differs: {location}")
    else:
        with tempfile.TemporaryDirectory(dir=location.parent) as tmp:
            stage = Path(tmp) / "version"
            for name in module_files:
                dest = stage / name
                dest.parent.mkdir(exist_ok=True, parents=True)
                dest.write_bytes(normalized_bytes(ROOT / name))
            stage.rename(location)
    body = ("#!/bin/sh\n" + marker + "\nexec " + shlex.quote(sys.executable) + " "
            + shlex.quote(str(location / "app/main.py")) + ' "$@"\n')
    with tempfile.NamedTemporaryFile(dir=bin_dir, delete=False) as f:
        script = Path(f.name)
        f.write(body.encode("utf-8"))
    try:
        script.chmod(0o755)
        script.replace(launcher)
    finally:
        script.unlink(missing_ok=True)
    print(f"Installed {launcher}\nExamples and guides: {location}\nRun: {launcher} doctor")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("archive").add_argument("output", type=Path)
    commands.add_parser("install").add_argument("--prefix", type=Path, required=True)
    args = parser.parse_args()
    if args.action == "archive":
        archive(args.output)
    else:
        install(args.prefix)
