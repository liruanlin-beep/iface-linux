"""Dependency-aware terminal VASP campaigns on a shared Linux/Slurm filesystem."""

import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import tempfile
import time
from collections import Counter
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

from app import cluster_prepare, cluster_slurm
from app import terminal_adaptive
from app import terminal_workflow_stages as stages
from app.core.workflow_integrity import atomic_write_json, fingerprint_payload, utc_now


FILE = "workflow.json"
FAILED = {"FAILED", "CANCELLED", "TIMEOUT", "OUT_OF_MEMORY", "NODE_FAIL", "PREEMPTED", "DEADLINE", "BOOT_FAIL", "REVOKED"}
ACTIVE = {"submitted", "unconfirmed"}
COMMON = {"ENCUT", "EDIFF", "ISMEAR", "SIGMA", "NELM", "ALGO", "PREC", "ISPIN", "LASPH", "LREAL",
          "GGA", "IVDW", "NCORE", "KPAR", "AMIX", "BMIX"}


def register(subs):
    parser = subs.add_parser("workflow", help="Create, run and resume calculations with dependencies")
    commands = parser.add_subparsers(dest="workflow_command", required=True)
    create = commands.add_parser("create", help="Build a workflow from POSCAR files or candidate structure manifests")
    create.add_argument("--poscar", type=Path, nargs="+", default=[])
    create.add_argument("--models", type=Path, nargs="+", default=[], help="model.json manifests containing models[].poscar")
    create.add_argument("--groups", type=Path, help="JSON mapping of POSCAR paths relative to this file to lists of one-based substrate site indices")
    adaptive = commands.add_parser("adaptive", help="Relax both bulk structures, rebuild interfaces from their CONTCAR files and continue")
    terminal_adaptive.options(adaptive)
    for p in (create, adaptive):
        p.add_argument("--out", type=Path, required=True)
        p.add_argument("--pdos", action="store_true")
        p.add_argument("--charge", action="store_true")
        p.add_argument("--mesh", type=int, nargs=3, default=[5, 5, 1])
        p.add_argument("--relax-preset", choices=("bulk_relax", "surface_interface_relax"), default="surface_interface_relax")
        p.add_argument("--set", dest="settings", action="append", default=[], help="INCAR override TAG=VALUE for all VASP stages")
        p.add_argument("--u", dest="u_values", action="append", default=[], metavar="ELEMENT=EV", help="Dudarev effective U in eV for this element")
        p.add_argument("--moment", action="append", default=[], metavar="ELEMENT=MAGMOM", help="Initial magnetic moment in μB for this element")
        p.add_argument("--vdw", choices=("none", "d3", "d3bj", "optb86b"), default="none")
        p.add_argument("--potcar-root", type=Path)
        p.add_argument("--script", type=Path, help="Single-job Slurm script (default: IFACE_SLURM_SCRIPT)")
        p.add_argument("--max-active", type=int, default=10)
        p.add_argument("--auto-retries", type=int, default=1, help="Automatic retries after NODE_FAIL or PREEMPTED")
        p.set_defaults(handler=create_workflow)
    for name, handler in (("status", status_workflow), ("run", run_workflow), ("retry", retry_workflow)):
        p = commands.add_parser(name)
        p.add_argument("directory", type=Path)
        if name == "run":
            p.add_argument("--execute", action="store_true", help="Prepare inputs, poll job states and submit jobs to Slurm")
            p.add_argument("--watch", action="store_true", help="Continue until all tasks finish or a task needs attention")
            p.add_argument("--interval", type=float, default=30)
        if name == "retry":
            p.add_argument("task", help="ID of the failed task to retry, e.g. c001.relax")
        p.set_defaults(handler=handler)


def _load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def _candidates(args):
    groups = {}
    if args.groups:
        mapping = _load(args.groups)
        if not isinstance(mapping, dict):
            raise ValueError("--groups needs an object mapping POSCAR paths to one-based substrate site lists")
        groups = {(args.groups.parent / name).resolve(): ids for name, ids in mapping.items()}
    paths = [(p.expanduser().resolve(strict=True), None) for p in args.poscar]
    for path in args.models:
        manifest = path.expanduser().resolve(strict=True)
        entries = _load(manifest)
        if not isinstance(entries, dict) or not isinstance(entries.get("models"), list):
            raise ValueError(f"Invalid model manifest: {manifest}")
        for item in entries["models"]:
            if not isinstance(item, dict) or not isinstance(item.get("poscar"), str):
                raise ValueError(f"Missing model POSCAR path in {manifest}")
            poscar = (manifest.parent / item["poscar"]).resolve(strict=True)
            if not poscar.is_relative_to(manifest.parent):
                raise ValueError(f"Model POSCAR outside its manifest tree: {poscar}")
            paths.append((poscar, item.get("substrate_sites")))
    if not paths or len(paths) > 300:
        raise ValueError("Provide between 1 and 300 candidate POSCARs")
    if groups.keys() - {p for p, _ in paths}:
        raise ValueError("--groups contains a POSCAR not listed in this batch")
    cases, seen = {}, {}
    for path, model_sites in paths:
        elements, numbers = cluster_prepare.validate_poscar(path)
        sites = groups.get(path, model_sites)
        if args.charge and (not isinstance(sites, list) or not 0 < len(sites) < sum(numbers)
                or any(type(i) is not int or not 1 <= i <= sum(numbers) for i in sites) or len(set(sites)) != len(sites)):
            raise ValueError(f"Charge difference needs an exact one-based substrate-site partition for {path}")
        sites = sorted(sites) if args.charge else None
        digest = stages.sha256_file(path)
        identity = (digest, tuple(sites or []))
        if identity in seen:
            aliases = cases[seen[identity]]["sources"]
            if str(path) not in aliases:
                aliases.append(str(path))
            continue
        key = f"c{len(cases) + 1:03d}"
        seen[identity] = key
        cases[key] = {"sources": [str(path)], "sha256": digest, "elements": elements,
                      "atoms": sum(numbers), "substrate_sites": sites}
    return cases


def _element_values(items, positive=False):
    values = {}
    for item in items:
        el, _, raw = item.partition("=")
        if not re.fullmatch(r"[A-Z][a-z]?", el) or el in values:
            raise ValueError(f"Expected one ELEMENT=value per element: {item}")
        value = float(raw)
        if not math.isfinite(value) or (positive and value <= 0):
            raise ValueError(f"Invalid finite elemental parameter: {item}")
        values[el] = value
    return values


def _task(case, stage, parents):
    return {"case": case, "stage": stage, "depends_on": parents, "state": "waiting",
            "attempt": 1, "job_id": None, "history": []}


def _task_graph(case, spec, initial=None):
    deps = {"relax": [], "static": ["relax"]}
    if spec["pdos"]:
        deps["pdos"] = ["static"]
    if spec["charge"]:
        deps.update(substrate=["static"], film=["static"], difference=["static", "substrate", "film"])
    return {f"{case}.{stage}": _task(case, stage, (initial or []) if stage == "relax" else [f"{case}.{p}" for p in parents])
            for stage, parents in deps.items()}


def create_workflow(args):
    root = args.out.expanduser().resolve()
    if not 1 <= args.max_active <= 10 or not 0 <= args.auto_retries <= 5 or min(args.mesh) < 1:
        raise ValueError("Use 1..10 active jobs, 0..5 automatic retries, and a positive mesh")
    overrides = cluster_prepare._incar_overrides(args.settings)
    if set(overrides) - COMMON:
        raise ValueError("Supported common INCAR parameters: " + ", ".join(sorted(COMMON)))
    script = stages.wrapped_script(args.script or os.environ.get("IFACE_SLURM_SCRIPT"))
    library = args.potcar_root or os.environ.get("IFACE_POTCAR_ROOT", "")
    if args.workflow_command == "adaptive":
        cases, adaptive, snapshots = terminal_adaptive.bulk_inputs(args)
    else:
        cases, adaptive, snapshots = _candidates(args), None, {}
    u, moments = _element_values(args.u_values, positive=True), _element_values(args.moment)
    if (set(u) | set(moments)) - {el for case in cases.values() for el in case["elements"]}:
        raise ValueError("An element specified in --u/--moment does not occur in any input")
    if args.vdw != "none" and {"GGA", "IVDW"} & overrides.keys():
        raise ValueError("Choose --vdw or manual GGA/IVDW settings")
    if "ISPIN" in overrides and overrides["ISPIN"] not in ("1","2"):
        raise ValueError("ISPIN must be 1 or 2")
    if moments and overrides.get("ISPIN") == "1":
        raise ValueError("--moment needs ISPIN=2")
    spec = {"schema": 1, "cases": cases, "adaptive": adaptive, "u_eV": u, "moments": moments,
            "vdw": args.vdw, "pdos": args.pdos, "charge": args.charge,
            "mesh": args.mesh, "settings": [f"{k}={v}" for k, v in sorted(overrides.items())],
            "relax_preset": args.relax_preset, "potcar_root": str(Path(library).expanduser().resolve()) if library else "",
            "script_sha256": hashlib.sha256(script.encode()).hexdigest(), "max_active": args.max_active,
            "auto_retries": args.auto_retries}
    fingerprint = fingerprint_payload(spec)
    if root.exists():
        if (root / FILE).is_file() and _load(root / FILE).get("fingerprint") == fingerprint:
            return dict(_report(root, _load(root / FILE)), reused=True)
        raise ValueError(f"Choose a new --out; existing workflow differs or this directory contains other data: {root}")
    root.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=root.parent, prefix=".iface-workflow-") as tmp:
        staged = Path(tmp) / "workflow"
        staged.mkdir(mode=0o700)
        (staged / "site.sh").write_text(script, encoding="utf-8", newline="\n")
        tasks = {}
        for case, record in spec["cases"].items():
            dest = staged / "sources" / case / "POSCAR"
            dest.parent.mkdir(parents=True)
            if case in snapshots:
                dest.write_bytes(snapshots[case])
            else:
                shutil.copyfile(record["sources"][0], dest)
            if stages.sha256_file(dest) != record["sha256"]:
                raise ValueError("Source POSCAR changed during workflow creation")
            if adaptive:
                tasks[f"{case}.relax"] = _task(case, "relax", [])
            else:
                tasks.update(_task_graph(case, spec))
        if adaptive:
            tasks["adaptive.rebuild"] = _task("adaptive", "rebuild", list(tasks))
        manifest = dict(spec, fingerprint=fingerprint, created_at=utc_now(), tasks=tasks)
        atomic_write_json(staged / FILE, manifest)
        try:
            staged.rename(root)
        except OSError:
            if not (root / FILE).is_file() or _load(root / FILE).get("fingerprint") != fingerprint:
                raise
    return _report(root, _load(root / FILE))


@contextmanager
def _locked(root):
    if not (root / FILE).is_file():
        raise ValueError("No workflow manifest in this directory")
    with (root / ".workflow.lock").open("a+b") as stream:
        if os.name == "nt":
            import msvcrt
            if not stream.tell():
                stream.write(b"0")
                stream.flush()
            stream.seek(0)
            msvcrt.locking(stream.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl
            fcntl.flock(stream, fcntl.LOCK_EX)
        yield


def _ready(state, task):
    return task["state"] == "waiting" and all(state["tasks"][p]["state"] == "done" for p in task["depends_on"])


def _report(root, state):
    rows = []
    for key, task in state["tasks"].items():
        phase = ("ready" if _ready(state, task) else "blocked") if task["state"] == "waiting" else task["state"]
        rows.append({"id": key, "state": phase, "depends_on": task["depends_on"], "attempt": task["attempt"],
            "job_id": task["job_id"], "directory": str(stages.attempt_dir(root, task)), "message": task.get("message", ""),
            "scheduler_state": task.get("scheduler_state"), "energy_eV": task.get("energy_eV")})
    return {"directory": str(root), "fingerprint": state["fingerprint"], "max_active": state["max_active"],
            "counts": dict(Counter(row["state"] for row in rows)), "tasks": rows, "complete": all(row["state"] == "done" for row in rows)}


def status_workflow(args):
    root = args.directory.expanduser().resolve()
    return _report(root, _load(root / FILE))


def _retry(task, reason):
    task["history"].append({k: task.get(k) for k in ("attempt", "job_id", "scheduler_state", "message")})
    task.update(state="waiting", attempt=task["attempt"] + 1, job_id=None, scheduler_state=None, message=reason)


def retry_workflow(args):
    root = args.directory.expanduser().resolve()
    with _locked(root):
        state = _load(root / FILE)
        task = state["tasks"].get(args.task)
        if not task or task["state"] != "failed":
            raise ValueError("Only a confirmed failed stage may start a new attempt")
        _retry(task, "Explicit retry in a new directory")
        atomic_write_json(root / FILE, state)
    return _report(root, state)


def _query(command):
    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return None, str(exc)
    return (result.stdout if not result.returncode else None), result.stderr.strip()


def _queue():
    raw, err = _query(["squeue", "--me", "--array", "--noheader", "--format=%i|%Z"])
    if raw is None:
        raise RuntimeError(f"Cannot read current Slurm queue, no new work dispatched: {err}")
    return dict(line.strip().split("|", 1) for line in raw.splitlines() if "|" in line)


def _scheduler(job):
    raw, _ = _query(["scontrol", "show", "job", "-o", job])
    if raw:
        values = dict(re.findall(r"(?:^|\s)(JobId|JobState|ExitCode)=(\S+)", raw))
        if values.get("JobId") == job and values.get("JobState"):
            return values["JobState"], values.get("ExitCode", "")
    raw, _ = _query(["sacct", "-nP", "-j", job, "-o", "JobIDRaw,State,ExitCode"])
    for line in (raw or "").splitlines():
        fields = line.strip().split("|")
        if len(fields) >= 3 and fields[0] == job and fields[1].split():
            return fields[1].split()[0].rstrip("+"), fields[2]
    return None, None


def _finish(root, state, task, system_state, exit_code):
    task["scheduler_state"] = system_state
    if system_state == "COMPLETED" and exit_code == "0:0":
        try:
            info = stages.verify_outputs(root, state, task)
            task.update(info, state="done", message="Verified parent outputs", finished_at=utc_now())
        except (OSError, ValueError, RuntimeError, ImportError) as exc:
            task.update(state="failed", message=f"Output verification: {exc}")
        return
    task.update(state="failed", message=f"Slurm {system_state}, exit {exit_code}")
    if system_state in ("NODE_FAIL", "PREEMPTED") and task["attempt"] <= state["auto_retries"]:
        _retry(task, f"Automatic infrastructure retry after {system_state}")


def _refresh(root, state, task, queue):
    path = stages.attempt_dir(root, task)
    receipt = path / ".iface-slurm.json"
    if not receipt.exists() and task["state"] not in ACTIVE:
        return
    try:
        entry = _load(receipt)
    except (ValueError, OSError):
        entry = {}  # Interrupted write: never dispatch again from a possibly submitted attempt.
    if not isinstance(entry, dict) or (entry.get("directory") and Path(entry["directory"]) != path):
        task.update(state="unconfirmed", message="Invalid receipt or receipt from a different calculation directory")
        return
    job = str(task.get("job_id") or entry.get("job_id") or "").split(";")[0]
    marker = path / ".iface-workflow-exit"
    matched = re.fullmatch(r"(\d+) (\d+)\s*", marker.read_text(encoding="ascii")) if marker.is_file() else None
    if not job:
        hits = [j for j, wd in queue.items() if wd == str(path) and j.isdecimal()]
        if matched:
            hits.append(matched.group(1))
        if len(set(hits)) == 1:
            job = hits[0]
    if not job.isdecimal():
        task.update(state="unconfirmed", message="Submission receipt exists; waiting for an unambiguous Slurm job ID")
        return
    task.update(state="submitted", job_id=job)
    phase, exit_code = _scheduler(job)
    if phase in FAILED and job in queue:
        # Accounting may still report a failed older allocation while Slurm requeues the same ID.
        task.update(scheduler_state=phase, message="Still in squeue; waiting for final allocation status")
    elif phase in FAILED or phase == "COMPLETED":
        _finish(root, state, task, phase, exit_code)
    elif phase or job in queue:
        task.update(scheduler_state=phase or "IN_QUEUE", message="Waiting for Slurm")
    elif matched and matched.group(1) == job:
        code = int(matched.group(2))
        _finish(root, state, task, "COMPLETED" if code == 0 else "FAILED", f"{code}:0")
    else:
        task.update(state="unconfirmed", message="Slurm no longer reports this job; no exit marker. Do not resubmit.")


def _tick(root):
    with _locked(root):
        state = _load(root / FILE)
        if all(t["state"] == "done" for t in state["tasks"].values()):
            return _report(root, state)
        queue = _queue()
        for task in state["tasks"].values():
            if task["state"] in ("waiting", *ACTIVE):
                _refresh(root, state, task, queue)
        atomic_write_json(root / FILE, state)
        active = [t for t in state["tasks"].values() if t["state"] in ACTIVE]
        outside = set(queue) - {t["job_id"] for t in active}
        slots = max(0, state["max_active"] - len(active) - len(outside))
        for task in list(state["tasks"].values()):
            if not _ready(state, task):
                continue
            local = task["stage"] in ("difference", "rebuild")
            if not local and slots < 1:
                continue
            directory = stages.attempt_dir(root, task)
            try:
                if task["stage"] == "rebuild":
                    task.update(terminal_adaptive.rebuild(root, state, task), state="done", finished_at=utc_now(),
                                message="Rebuilt candidates from the verified bulk CONTCARs")
                elif local:
                    task.update(stages.difference(root, state, task), state="done", finished_at=utc_now(), message="Charge difference verified")
                else:
                    stages.materialize(root, state, task)
                    result = cluster_slurm.submit_slurm(SimpleNamespace(directory=directory, execute=True))
                    if not result.get("ok"):
                        raise ValueError(str(result.get("message") or result.get("errors") or "Unconfirmed Slurm submission"))
                    task.update(state="submitted", job_id=result["job_id"].split(";")[0], scheduler_state="SUBMITTED", message="")
                    slots -= 1
            except (OSError, ValueError, RuntimeError, ImportError) as exc:
                uncertain = (directory / ".iface-slurm.json").exists()
                task.update(state="unconfirmed" if uncertain else "failed", message=str(exc))
                if uncertain:
                    slots -= 1
            atomic_write_json(root / FILE, state)
        return _report(root, state)


def run_workflow(args):
    if not args.execute:
        if args.watch:
            raise ValueError("--watch requires --execute")
        return dict(status_workflow(args), mode="preview")
    if not 1 <= args.interval <= 3600:
        raise ValueError("Use a polling interval between 1 and 3600 seconds")
    root = args.directory.expanduser().resolve()
    while True:
        report = _tick(root)
        counts = report["counts"]
        needs_reconciliation = counts.get("unconfirmed") and not counts.get("submitted")
        if not args.watch or report["complete"] or needs_reconciliation or not (counts.get("ready") or counts.get("submitted")):
            return dict(report, ok=not counts.get("failed") and not counts.get("unconfirmed"), mode="execute")
        time.sleep(args.interval)
