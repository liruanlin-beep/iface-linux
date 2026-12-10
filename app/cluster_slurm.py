"""Validate a calculation in place and interact with the node's own Slurm client."""

import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

from app.cluster_prepare import MANIFEST, validate_poscar, verify_prepared
from app.cluster_resources import core_count, mpi_script, parse_cores
from app.core.task_preflight import PreflightReport, _validate_incar, _validate_kpoints, parse_potcar_elements


def register(subparsers):
    check = subparsers.add_parser("check", help="Check VASP inputs, potential order, the job script and the input manifest")
    check.add_argument("directory", type=Path)
    check.set_defaults(handler=lambda args: check_inputs(args.directory))
    submit = subparsers.add_parser("submit", help="Check scheduling with Slurm, or submit a prepared calculation")
    submit.add_argument("directory", type=Path)
    submit.add_argument("--cores", type=parse_cores, metavar="N", help="Request N physical CPU cores and N MPI ranks, one thread per core (default: site template)")
    submit.add_argument("--execute", action="store_true", help="Submit the job and save its Slurm job ID")
    submit.set_defaults(handler=submit_slurm)


def check_inputs(directory):
    root = Path(directory).expanduser().resolve(strict=True)
    if not root.is_dir():
        raise ValueError(f"Expected a calculation directory: {root}")
    report = PreflightReport(root)
    manifest = None
    if (root / MANIFEST).exists() or (root / MANIFEST).is_symlink():
        try:
            manifest = verify_prepared(root)
            report.checks.append("Prepared-file SHA-256 checksums verified")
        except (OSError, ValueError) as exc:
            report.errors.append(str(exc))
    available = set()
    for name in ("POSCAR", "INCAR", "KPOINTS", "POTCAR", "Svasp.sh"):
        path = root / name
        if path.is_file() and path.stat().st_size:
            available.add(name)
        else:
            report.errors.append(f"Missing or empty file: {name}")
    if "POSCAR" in available:
        try:
            elements, counts = validate_poscar(root / "POSCAR")
            report.elements, report.atom_count = tuple(elements), sum(counts)
        except ValueError as exc:
            report.errors.append(str(exc))
    if "POTCAR" in available:
        actual = parse_potcar_elements(root / "POTCAR")
        if not actual:
            report.errors.append("Cannot identify POTCAR elements from VRHFIN/TITEL")
        elif report.elements and tuple(actual) != report.elements:
            report.errors.append(f"POTCAR element order {actual} differs from POSCAR {list(report.elements)}")
    tags = {}
    if "INCAR" in available:
        _validate_incar(root / "INCAR", report)
        incar = (root / "INCAR").read_text(encoding="utf-8", errors="replace")
        for line in incar.splitlines():
            for part in re.split(r"[#!]", line, maxsplit=1)[0].split(";"):
                key, sep, value = part.partition("=")
                if sep:
                    tags[key.strip().upper()] = value.strip()
        if not tags:
            report.errors.append("INCAR contains no parameter assignments")
        charge = root / "CHGCAR"
        if tags.get("ICHARG") in ("1", "11") and (not charge.is_file() or charge.stat().st_size == 0):
            report.errors.append("ICHARG requires a CHGCAR from the corresponding prior calculation")
        if tags.get("LCLIMB", "").strip(".").lower() in ("true", "t"):
            images = tags.get("IMAGES", "")
            if not images.isdecimal() or not 1 <= int(images) <= 999:
                report.errors.append("NEB requires IMAGES and endpoint/intermediate POSCAR directories")
            elif any(not (root / f"{i:02d}" / "POSCAR").is_file() for i in range(int(images) + 2)):
                report.errors.append("Missing NEB endpoint or intermediate POSCAR")
    if "KPOINTS" in available:
        _validate_kpoints(root / "KPOINTS", report)
        lines = (root / "KPOINTS").read_text(encoding="utf-8", errors="replace").splitlines()
        if len(lines) < 4 or lines[1].strip() != "0" or not lines[2].lower().strip().startswith(("g", "m")):
            report.errors.append("This preflight supports automatic Gamma / Monkhorst-Pack meshes")
        elif tags.get("ISMEAR") in ("-4", "-5", "-14", "-15"):
            mesh = lines[3].split()[:3]
            if all(n.isdecimal() for n in mesh) and math.prod(map(int, mesh)) < 4:
                report.errors.append("Tetrahedron integration requires at least four k-points")
    launcher = None
    if "Svasp.sh" in available:
        script = root / "Svasp.sh"
        raw = script.read_bytes()
        if b"\r" in raw:
            report.errors.append("Svasp.sh requires Linux LF line endings")
        launcher = "slurm" if re.search(rb"^#SBATCH\s", raw, re.MULTILINE) else "local"
        if manifest and launcher != manifest["launcher"]:
            report.errors.append("Script directives disagree with the launcher in the prepare manifest")
        if not raw.startswith(b"#!"):
            report.errors.append("Svasp.sh lacks an interpreter line")
        bash = shutil.which("bash")
        if bash and os.name == "posix":
            syntax = subprocess.run([bash, "-n", str(script)], capture_output=True, text=True)
            if syntax.returncode:
                report.errors.append(syntax.stderr.strip() or "Invalid shell syntax")
    return {**report.to_dict(), "directory": str(root), "launcher": launcher}


_RECEIPT = ".iface-slurm.json"


def _save_receipt(path, record):
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as temp:
        try:
            json.dump(record, temp, indent=2)
            temp.write("\n")
            temp.flush()
            os.fsync(temp.fileno())
        except BaseException:
            os.unlink(temp.name)
            raise
    os.replace(temp.name, path)


def submit_slurm(args, *, script_text=None):
    report = check_inputs(args.directory)
    if not report["ok"]:
        return report
    if report["launcher"] != "slurm":
        raise ValueError("Slurm submission needs a script prepared with --launcher slurm")
    root = Path(report["directory"])
    sbatch = shutil.which("sbatch")
    if not sbatch:
        raise ValueError("Slurm client sbatch is missing from PATH")
    cores = getattr(args, "cores", None)
    allocation, resource_args = {}, []
    if cores is not None:
        cores = core_count(cores)
        source = (root / "Svasp.sh").read_text(encoding="utf-8") if script_text is None else script_text
        script_text = mpi_script(source)
        allocation = {"cores": cores, "mpi_ranks": cores, "cpus_per_task": 1, "threads_per_core": 1}
        resource_args = [f"--ntasks={cores}", "--cpus-per-task=1", "--hint=nomultithread"]
    script_file = ["Svasp.sh"] if script_text is None else []
    if not args.execute:
        result = subprocess.run([sbatch, "--test-only", *resource_args, *script_file], input=script_text,
                                cwd=root, capture_output=True, encoding="utf-8", errors="replace")
        return {"ok": result.returncode == 0, "mode": "test-only", "directory": str(root),
                "slurm": (result.stdout + result.stderr).strip(), **allocation}
    receipt = root / _RECEIPT
    # O_EXCL reserves this calculation before sbatch. If delivery is uncertain,
    # a later caller sees the receipt and cannot silently create a second job.
    try:
        with receipt.open("x", encoding="utf-8") as stream:
            json.dump({"state": "pending", "directory": str(root), **allocation}, stream)
            stream.flush()
            os.fsync(stream.fileno())
    except FileExistsError:
        raise ValueError(f"Submission already recorded. Check {receipt} and squeue/sacct before retrying.")
    command = [sbatch, "--parsable", *resource_args, *script_file]
    result = subprocess.run(command, input=script_text, cwd=root, capture_output=True,
                            encoding="utf-8", errors="replace")
    job = result.stdout.strip()
    accepted = result.returncode == 0 and re.fullmatch(r"\d+(?:;[^\s;]+)?", job) is not None
    record = {"ok": accepted, "state": "submitted" if accepted else "unconfirmed", "job_id": job if accepted else None,
              "directory": str(root), "message": result.stderr.strip() or ("" if accepted else job), **allocation}
    _save_receipt(receipt, record)
    return record
