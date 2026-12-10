"""Project directories, local filesystem operations and native OpenSSH SFTP."""

from contextlib import contextmanager
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import tempfile
from uuid import uuid4


@contextmanager
def new_directory(path):
    """Build out of sight and publish into a newly reserved destination."""
    path = Path(path).expanduser().absolute()
    if path.exists() or path.is_symlink():
        raise FileExistsError(f"Destination already exists: {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".iface-stage-", dir=path.parent) as tmp:
        staged = Path(tmp)
        yield staged
        path.mkdir(mode=0o700)
        moved = []
        try:
            for child in staged.iterdir():
                child.rename(path / child.name)
                moved.append(child.name)
        except BaseException:
            for name in moved:
                (path / name).rename(staged / name)
            path.rmdir()
            raise


def register(subs):
    project = subs.add_parser("project", help="Create or inspect project directories")
    ps = project.add_subparsers(dest="project_action", required=True)
    for action in ("init", "show", "list", "task"):
        p = ps.add_parser(action)
        p.add_argument("directory", type=Path)
        if action == "task":
            p.add_argument("name")
        p.set_defaults(handler=project_command)
    fs = subs.add_parser("files", help="Browse, copy or transfer files with OpenSSH SFTP")
    actions = fs.add_subparsers(dest="file_action", required=True)
    listing = actions.add_parser("list")
    listing.add_argument("source", nargs="?", default=".")
    listing.add_argument("--host", help="SSH host or config alias")
    listing.set_defaults(handler=file_command)
    for action in ("copy", "get", "put"):
        p = actions.add_parser(action)
        p.add_argument("source")
        p.add_argument("destination")
        if action != "copy":
            p.add_argument("--host", required=True, help="SSH host or config alias")
        p.set_defaults(handler=file_command)


def project_command(args):
    directory = args.directory.expanduser().absolute()
    action = args.project_action
    if action == "init":
        with new_directory(directory) as stage:
            for folder in ("structures", "tasks", "results"):
                (stage / folder).mkdir()
    if not directory.is_dir():
        raise NotADirectoryError(directory)
    if action == "list":
        return {"directory": str(directory), "projects": sorted(p.name for p in directory.iterdir()
                if p.is_dir() and (p / "tasks").is_dir())}
    tasks = directory / "tasks"
    if not tasks.is_dir():
        raise ValueError(f"Project tasks directory is missing: {tasks}")
    if action == "task":
        if (not args.name.strip() or args.name in (".", "..") or "/" in args.name
                or "\\" in args.name or not args.name.isprintable()):
            raise ValueError("Task name must be one directory name")
        dest = tasks / args.name
        dest.mkdir(mode=0o700)
        return {"project": str(directory), "task": str(dest)}
    return {"project": str(directory), "tasks": sorted(p.name for p in tasks.iterdir() if p.is_dir()),
            "structures": str(directory / "structures"), "results": str(directory / "results")}


def _quoted_path(path):
    text = str(path)
    if not text or not text.isprintable() or any(char in text for char in '*?[]"\\'):
        raise ValueError("SFTP requires a literal, printable path without glob, quote or backslash characters")
    if text.startswith("-"):
        text = "./" + text
    return '"' + text + '"'


def _sftp(host, commands):
    if not re.fullmatch(r"(?:[A-Za-z0-9_][\w.-]*@)?(?:[A-Za-z0-9_][\w.-]*|\[[0-9A-Fa-f:.]+\])", host):
        raise ValueError("Invalid SSH hostname, user@host or configured host alias")
    executable = shutil.which("sftp")
    if not executable:
        raise RuntimeError("OpenSSH sftp is missing from PATH")
    result = subprocess.run([executable, "-q", "-oBatchMode=yes", "-oClearAllForwardings=yes",
                             "-oConnectTimeout=15", "-b", "-", "--", host],
                            input="\n".join(commands) + "\n", encoding="utf-8", errors="replace", capture_output=True)
    if result.returncode:
        raise RuntimeError(result.stderr.strip() or result.stdout.strip() or "SFTP transfer failed")
    return result.stdout


def file_command(args):
    action = args.file_action
    if action == "list" and getattr(args, "host", None):
        return {"host": args.host, "path": args.source, "listing": _sftp(args.host, ["ls -lan " + _quoted_path(args.source)])}
    if action == "list":
        source = Path(args.source).expanduser().resolve(strict=True)
        return {"directory": str(source), "entries": [
            {"name": p.name, "kind": "symlink" if p.is_symlink() else "directory" if p.is_dir() else "file",
             "bytes": p.lstat().st_size}
            for p in sorted(source.iterdir(), key=lambda item: item.name)]}
    if action == "put":
        source = Path(args.source).expanduser().resolve(strict=True)
        if not source.is_file():
            raise ValueError("SFTP put requires one regular file")
        remote = PurePosixPath(args.destination)
        if not remote.name or remote.name in (".", ".."):
            raise ValueError("Supply the full remote destination filename")
        tmp = _quoted_path(remote.with_name(".iface-upload-" + uuid4().hex))
        dest = _quoted_path(args.destination)
        try:
            _sftp(args.host, [f"put {_quoted_path(source.as_posix())} {tmp}", f"ln {tmp} {dest}"])
        finally:
            _sftp(args.host, [f"-rm {tmp}"])
        return {"host": args.host, "destination": args.destination, "bytes": source.stat().st_size}
    destination = Path(args.destination).expanduser().absolute()
    if destination.exists() or destination.is_symlink():
        raise FileExistsError(f"Destination already exists: {destination}")
    if action == "copy":
        source = Path(args.source).expanduser().resolve(strict=True)
        if source.is_dir():
            if destination.resolve().is_relative_to(source):
                raise ValueError("Choose a destination outside the source directory")
            with new_directory(destination) as stage:
                shutil.copytree(source, stage, dirs_exist_ok=True, symlinks=True)
            return {"source": str(source), "destination": str(destination)}
        if not source.is_file():
            raise ValueError("Expected a regular source file")
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".iface-file-", dir=destination.parent) as temp:
        staged = Path(temp) / "incoming"
        if action == "get":
            _sftp(args.host, [f"get {_quoted_path(args.source)} {_quoted_path(staged.as_posix())}"])
        else:
            shutil.copy2(source, staged)
        os.link(staged, destination)
    return {"destination": str(destination), "bytes": destination.stat().st_size}
