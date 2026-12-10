"""Track the Slurm job issued for a calculation and prepare isolated retries."""

import getpass
import json
import os
from pathlib import Path
import re
import shutil
import subprocess

from app import terminal_files
from app.cluster_prepare import BASE_FILES, MANIFEST, validate_poscar, verify_prepared
from app.cluster_slurm import check_inputs
from app.core.error_recovery import RecoveryPlan, create_recovery_attempt, suggest_recovery
from app.core.task_bundle import sha256_file
from app.core.vasp_progress import (
    _read_recent_text, calculate_progress_percent, detect_vasp_errors, parse_vasp_progress_directory,
)


RECEIPT = ".iface-slurm.json"
ACTIVE = {"PENDING", "RUNNING", "CONFIGURING", "SUSPENDED", "RESIZING", "REQUEUED", "REQUEUE_HOLD"}
TERMINAL = {"COMPLETED", "CANCELLED", "FAILED", "TIMEOUT", "NODE_FAIL", "PREEMPTED",
            "OUT_OF_MEMORY", "BOOT_FAIL", "DEADLINE", "REVOKED", "SPECIAL_EXIT"}


def register(subs):
    terminal_files.register(subs)
    p = subs.add_parser("jobs", help="List this user's Slurm queue or project job receipts")
    p.add_argument("--project", type=Path, help="Inspect all calculation receipts under this project")
    p.set_defaults(handler=jobs)
    commands = {
        "status": ("Locate the Slurm job associated with one calculation", status),
        "cancel": ("Preview or cancel the verified job for a calculation", cancel),
        "progress": ("Read current VASP iteration, energy, force and recent history", progress),
        "diagnose": ("Explain detected VASP or scheduler failures", diagnose),
        "retry": ("Prepare an isolated retry using the reviewed recovery settings", retry),
    }
    for name, (help_text, handler) in commands.items():
        p = subs.add_parser(name, help=help_text)
        p.add_argument("directory", type=Path)
        if name == "cancel":
            p.add_argument("--execute", action="store_true", help="Confirm cancellation")
        elif name == "progress":
            p.add_argument("--history", type=int, default=5, help="Retain the last N records per history")
        elif name == "retry":
            p.add_argument("--out", required=True, type=Path, help="New calculation directory")
            p.add_argument("--apply", "--execute", dest="apply", action="store_true", help="Create the reviewed inputs")
            p.add_argument("--use-contcar", action="store_true", help="Restart from the validated final geometry")
            p.add_argument("--copy-only", action="store_true", help="Copy inputs without suggested INCAR changes")
        p.set_defaults(handler=handler)


def _root(path):
    root = path.expanduser().resolve(strict=True)
    if not root.is_dir():
        raise NotADirectoryError(root)
    return root


def _command(name, args):
    command = shutil.which(name)
    if command is None:
        return False, f"{name} is unavailable"
    try:
        proc = subprocess.run([command, *args], capture_output=True, text=True, errors="replace", timeout=25)
    except subprocess.TimeoutExpired:
        return False, f"{name} timed out"
    return proc.returncode == 0, (proc.stdout if proc.returncode == 0 else proc.stderr or proc.stdout).strip()


def _user():
    if os.name == "posix":
        import pwd
        return pwd.getpwuid(os.getuid()).pw_name
    return getpass.getuser()


def _receipt(root):
    file = root / RECEIPT
    if file.is_symlink():
        raise ValueError("Submission receipt cannot be a symbolic link")
    if not file.is_file():
        return {}
    data = json.loads(file.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or Path(data.get("directory") or ".").resolve() != root:
        raise ValueError("Receipt belongs to a different calculation directory")
    return data


def _job_id(receipt):
    raw = receipt.get("job_id")
    if not raw:
        return None, []
    match = re.fullmatch(r"([1-9]\d*)(?:;([A-Za-z0-9][A-Za-z0-9_.-]*))?", str(raw))
    if not match:
        raise ValueError("Invalid Slurm job ID in receipt")
    return match[1], (["--clusters=" + match[2]] if match[2] else [])


def _job_state(root):
    receipt = _receipt(root)
    job_id, cluster = _job_id(receipt)
    base = {"directory": str(root), "receipt_state": receipt.get("state"), "job_id": job_id,
            "cluster": cluster[0].partition("=")[2] if cluster else None, "verified": False}
    if job_id is None:
        return {**base, "state": "UNKNOWN" if receipt else "NO_RECEIPT"}
    sources = []
    live, info = _command("scontrol", [*cluster, "-o", "show", "job", job_id])
    if live:
        fields = dict(re.findall(r"(?:^|\s)([\w/:]+)=(.*?)(?=\s+[\w/:]+=|$)", info))
        if fields.get("JobId") == job_id:
            owner = fields.get("UserId", "").split("(", 1)[0]
            work = fields.get("WorkDir", "")
            resources = {key: int(fields[field]) for key, field in
                         (("requested_cpus", "NumCPUs"), ("mpi_tasks", "NumTasks"), ("cpus_per_task", "CPUs/Task"))
                         if re.fullmatch(r"[0-9]{1,9}", fields.get(field, ""))}
            return {**base, "source": "scontrol", "state": fields.get("JobState", "UNKNOWN"),
                    **resources,
                    "reason": fields.get("Reason"), "elapsed": fields.get("RunTime"),
                    "owner": owner, "working_directory": work, "exit_code": fields.get("ExitCode"),
                    "verified": Path(work).is_absolute() and Path(work).resolve() == root and owner == _user()}
    sources.append("scontrol: " + (info[:220] if not live else "job not listed"))
    for name, args in (
        ("squeue", ["-h", "-j", job_id, "-o", "%i|%T|%u|%Z"]),
        ("sacct", ["-X", "-n", "-P", "-j", job_id, "-o", "JobIDRaw,State,User,WorkDir"]),
    ):
        available, text = _command(name, [*cluster, *args])
        if available:
            for row in text.splitlines():
                values = row.split("|", 3)
                if len(values) == 4 and values[0].strip() == job_id:
                    _, state, owner, work = map(str.strip, values)
                    return {**base, "source": name, "state": state.split()[0].rstrip("+"),
                            "owner": owner, "working_directory": work,
                            "verified": Path(work).is_absolute() and Path(work).resolve() == root and owner == _user()}
        sources.append(name + ": " + (text[:220] if not available else "job not listed"))
    return {**base, "state": "UNKNOWN", "diagnostics": sources}


def jobs(args):
    if args.project:
        root = _root(args.project)
        rows = []
        for receipt in sorted(root.rglob(RECEIPT)):
            try:
                rows.append(_job_state(receipt.parent))
            except (OSError, ValueError) as exc:
                rows.append({"directory": str(receipt.parent), "state": "INVALID_RECEIPT", "error": str(exc)})
        return {"project": str(root), "jobs": rows}
    owner = _user()
    ok, text = _command("squeue", ["-h", "-u", owner, "-o", "%i|%T|%C|%M|%R|%Z"])
    if not ok:
        raise RuntimeError(text)
    columns = ("job_id", "state", "cpus", "elapsed", "nodes_or_reason", "working_directory")
    return {"user": owner, "jobs": [dict(zip(columns, row.split("|", 5))) for row in text.splitlines() if row.strip()]}


def status(args):
    return _job_state(_root(args.directory))


def cancel(args):
    root = _root(args.directory)
    state = _job_state(root)
    if state["state"] in TERMINAL and state["verified"]:
        return {**state, "action": "already-finished"}
    if not state["verified"] or state["state"] not in ACTIVE:
        raise ValueError(f"Cannot uniquely verify an active job for {root} (state {state['state']})")
    if not args.execute:
        return {**state, "action": "preview"}
    job, cluster = _job_id(_receipt(root))
    if job != state["job_id"] or (cluster[0].partition("=")[2] if cluster else None) != state["cluster"]:
        raise ValueError("Receipt changed during verification")
    ok, message = _command("scancel", [*cluster, "--user=" + _user(), job])
    if not ok:
        raise RuntimeError(message)
    return {**state, "action": "cancellation-requested"}


def progress(args):
    from app.cluster_summary import _summarize_directory

    root = _root(args.directory)
    if not 0 <= args.history <= 2000:
        raise ValueError("--history must be between 0 and 2000")
    parsed = parse_vasp_progress_directory(root)
    data = parsed.to_dict()
    for key in ("electronic_history", "ionic_history"):
        data[key] = data[key][-args.history:] if args.history else []
    summary = _summarize_directory(root, ".", {p.name for p in root.iterdir() if p.is_file()})
    data.update({key: summary[key] for key in ("ionic_step", "energy_ev", "energy_source", "max_force_ev_a", "status")})
    return {"directory": str(root), "iteration_budget_percent": calculate_progress_percent(parsed), **data}


def _recovery(root):
    parsed = parse_vasp_progress_directory(root)
    scheduler = _job_state(root)
    job = scheduler["job_id"]
    logs = [root / "vasp.out"]
    if job:
        logs += [root / f"slurm-{job}.out", root / f"{job}.err"]
    extra = "\n".join(_read_recent_text(p, 262144) for p in logs)
    existing = {error["code"] for error in parsed.errors}
    parsed.errors.extend(error for error in detect_vasp_errors(extra) if error["code"] not in existing)
    code = {"TIMEOUT": "TIME_LIMIT", "OUT_OF_MEMORY": "OUT_OF_MEMORY"}.get(scheduler["state"])
    if scheduler["verified"] and code and not any(e["code"] == code for e in parsed.errors):
        parsed.errors.append({"code": code, "message": "Reported by Slurm"})
    incar = _read_recent_text(root / "INCAR", 262144)
    tags = _incar_values(incar)
    return parsed, suggest_recovery(parsed, "\n".join(f"{k}={v}" for k, v in tags.items())), scheduler


def diagnose(args):
    root = _root(args.directory)
    result, plan, scheduler = _recovery(root)
    return {"directory": str(root), "observed_errors": result.errors, "finished": result.finished,
            "slurm": scheduler, "recovery": plan.to_dict() if plan else None}


def _incar_values(text):
    values = {}
    for line in text.splitlines():
        for setting in re.split(r"[#!]", line, maxsplit=1)[0].split(";"):
            key, sep, value = setting.partition("=")
            if sep:
                values[key.strip().upper()] = value.strip()
    return values


def _patch_incar(path, patch):
    text = path.read_text(encoding="utf-8")
    before = _incar_values(text)
    lines = []
    for line in text.splitlines():
        pieces = re.split(r"([#!].*)", line, maxsplit=1)
        settings = pieces[0].split(";")
        for index, setting in enumerate(settings):
            key, sep, _ = setting.partition("=")
            name = key.strip().upper()
            if sep and name in patch:
                settings[index] = key + "= " + patch[name] + " "
        lines.append(";".join(settings) + "".join(pieces[1:]))
    lines.extend(f"{k} = {v}" for k, v in patch.items() if k not in before)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    return {k: {"before": before.get(k), "after": v} for k, v in patch.items()}


def retry(args):
    source = _root(args.directory)
    dest = args.out.expanduser().absolute()
    if dest.resolve().is_relative_to(source):
        raise ValueError("Choose a separate retry directory outside the original calculation")
    manifest = verify_prepared(source) if (source / MANIFEST).exists() else None
    _, plan, scheduler = _recovery(source)
    if args.apply and scheduler["verified"] and scheduler["state"] in ACTIVE:
        raise ValueError("The source job is active; wait until its restart files are stable")
    if args.copy_only:
        plan = RecoveryPlan((), "Copy inputs for a fresh attempt", "Reuse the original input settings.",
                            restart_from_contcar=args.use_contcar)
    elif not plan or plan.risk == "manual":
        raise ValueError("Automatic INCAR changes are unavailable; inspect diagnose or explicitly request --copy-only")
    files = set(BASE_FILES) | {"POTCAR"}
    tags = _incar_values((source / "INCAR").read_text(encoding="utf-8"))
    if tags.get("ICHARG") in {"1", "11"}:
        files.add("CHGCAR")
    if tags.get("ISTART", "0") in {"1", "2", "3"}:
        files.add("WAVECAR")
    if tags.get("ISTART") == "3":
        files.add("TMPCAR")
    if "IMAGES" in tags:
        files.update(f"{i:02d}/POSCAR" for i in range(int(tags["IMAGES"]) + 2))
    for name in files:
        path = source / name
        if path.is_symlink() or not path.is_file() or not path.stat().st_size:
            raise ValueError(f"Missing regular restart input: {name}")
    contcar = source / "CONTCAR" if args.use_contcar else None
    if contcar and (not plan.restart_from_contcar or contcar.is_symlink()
                    or validate_poscar(contcar) != validate_poscar(source / "POSCAR")):
        raise ValueError("CONTCAR must match the original species and counts and the recovery plan")
    preview = {"source": str(source), "destination": str(dest), "inputs": sorted(files),
               "use_contcar": bool(contcar), "recovery": plan.to_dict()}
    if not args.apply:
        return {**preview, "mode": "preview"}
    with terminal_files.new_directory(dest) as stage:
        for name in files:
            (stage / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source / name, stage / name)
        attempt, changes = create_recovery_attempt(stage, plan, 1, contcar, apply_patch=False)
        if plan.incar_patch:
            changes.update(_patch_incar(stage / "INCAR", plan.incar_patch))
            audit_path = attempt / "recovery.json"
            audit = json.loads(audit_path.read_text(encoding="utf-8"))
            audit["changes"] = changes
            audit_path.write_text(json.dumps(audit, indent=2) + "\n", encoding="utf-8")
        if manifest:
            manifest["files"] = {name: sha256_file(stage / name) for name in set(manifest["files"]) | {"POTCAR"}}
            manifest["incar_overrides"] = {**manifest.get("incar_overrides", {}), **plan.incar_patch}
            (stage / MANIFEST).write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        report = check_inputs(stage)
        if not report["ok"]:
            raise ValueError("Retry input preflight failed: " + " | ".join(report["errors"]))
        (attempt / "source.json").write_text(json.dumps(preview, indent=2) + "\n", encoding="utf-8")
    return {**preview, "mode": "prepared", "changes": changes, "backup": str(dest / "attempts/attempt_01/before")}
