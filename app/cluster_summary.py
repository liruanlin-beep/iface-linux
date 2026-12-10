"""Summarize VASP job directories from the files available on a login node."""

import argparse
import csv
import math
import os
import re
from pathlib import Path

from app.core.vasp_progress import FLOAT, IONIC_RE, TOTEN_RE, _read_recent_text, detect_vasp_errors, parse_vasp_progress
from app.summary_geometry import structure_metadata


_IGNORED_DIRS = {"__pycache__", "node_modules", "venv", "cache", "site-packages"}
_OUTPUTS = {"OUTCAR", "OSZICAR", "vasp.out"}
_TAIL_BYTES = 1024 * 1024
_DIAGNOSTIC = re.compile(r"^\s*(?:[|*]\s*)?(ERROR|WARNING)\s*:", re.I)
_MD_ION = re.compile(rf"^\s*(\d+)\s+T=\s*{FLOAT}\s+E=\s*{FLOAT}\s+F=\s*({FLOAT})\s+E0=\s*({FLOAT})", re.M)
_SIGMA0 = re.compile(rf"energy\s*\(\s*sigma\s*(?:->|→)\s*0\s*\)\s*=\s*({FLOAT})", re.I)
_ITERATION = re.compile(r"\bIteration\s+\d+\(\s*\d+\s*\)")
_COLUMNS = (
    "path", "status", "energy_ev", "energy_source", "ionic_step", "electronic_step",
    "max_force_ev_a", "timing_footer", "ionic_accuracy_reached", "errors", "warnings",
    "formula", "atom_count", "area_ab_angstrom2", "structure_source", "toten_ev", "toten_ev_per_atom",
    "sigma0_ev", "sigma0_ev_per_atom", "sigma0_source", "energy_ev_per_atom", "energy_stage",
    "electronic_ediff_reached", "composition_source",
)


def register(subparsers):
    parser = subparsers.add_parser("summary", help="Summarize VASP runs recursively from their files")
    parser.add_argument("directory", nargs="?", default=".", help="Calculation directory tree (default: current directory)")
    parser.add_argument("--csv", type=Path, metavar="PATH", help="Also create a UTF-8 CSV (new file only)")
    parser.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="Show complete machine-readable results")
    parser.set_defaults(handler=run_summary)


def _last_table_force(outcar):
    """Maximum norm from the last complete standard OUTCAR TOTAL-FORCE table."""
    lines = iter(outcar.splitlines())
    latest = None
    for line in lines:
        if "POSITION" not in line or "TOTAL-FORCE" not in line:
            continue
        if not next(lines, "").lstrip().startswith("----"):
            continue
        peak = None
        for line in lines:
            if line.lstrip().startswith("----"):
                if peak is not None:
                    latest = peak
                break
            fields = line.split()
            if len(fields) != 6:
                break
            try:
                force = math.hypot(*(float(x) for x in fields[3:]))
            except ValueError:
                break
            if not math.isfinite(force):
                break
            peak = force if peak is None else max(peak, force)
    return latest


def _summarize_directory(directory, relative, files):
    oszicar = _read_recent_text(directory / "OSZICAR", _TAIL_BYTES)
    outcar = _read_recent_text(directory / "OUTCAR", _TAIL_BYTES)
    progress = parse_vasp_progress(oszicar, outcar)
    errors = [entry["code"] for entry in progress.errors]
    warnings = []
    stdout = _read_recent_text(directory / "vasp.out", _TAIL_BYTES)
    for entry in detect_vasp_errors(stdout):
        if entry["code"] not in errors:
            errors.append(entry["code"])
    # Keep a compact diagnosis even when VASP prints the same message each step.
    for source, contents in (("OUTCAR", outcar), ("OSZICAR", oszicar), ("vasp.out", stdout)):
        for line in contents.splitlines():
            match = _DIAGNOSTIC.match(line)
            if match:
                messages = errors if match.group(1).upper() == "ERROR" else warnings
                message = f"{source}: {line.strip()[:220]}"
                if len(messages) < 12 and message not in messages:
                    messages.append(message)

    if errors:
        status = "error_detected"
    elif progress.finished:
        status = "finished"
    elif oszicar.strip() or outcar.strip() or stdout.strip():
        status = "output_present"
    elif files & _OUTPUTS:
        status = "empty_output"
    else:
        status = "inputs_only"

    # MD step records use T/E/F/E0 fields in place of the relax/static F/E0/dE format.
    md = None
    for match in _MD_ION.finditer(oszicar):
        md = match
    if md and IONIC_RE.search(oszicar, md.end()):
        md = None
    ionic_step = progress.ionic_step
    energy = progress.energy_ev
    energy_source = None
    totals = list(TOTEN_RE.finditer(outcar))
    if totals:
        energy_source = "OUTCAR TOTEN (free energy)"
    elif md:
        energy = float(md.group(3))
        energy_source = "OSZICAR E0 (energy at sigma=0)"
    elif progress.ionic_history:
        energy_source = "OSZICAR E0 (energy at sigma=0)"
    if md:
        ionic_step = int(md.group(1))
    peak = progress.max_force_ev_a
    if peak is None:
        peak = _last_table_force(outcar)
    geometry = structure_metadata(directory, files, outcar)
    n = geometry["atom_count"]
    toten = float(totals[-1][1]) if totals else None
    # VASP reports the extrapolated value separately from the electronic free energy.
    extrapolated = list(_SIGMA0.finditer(outcar, totals[-1].end() if totals else 0))
    sigma0, sigma_source = None, None
    if extrapolated:
        sigma0, sigma_source = float(extrapolated[-1][1]), "OUTCAR energy(sigma->0)"
    elif md or progress.ionic_history:
        osz_free = float(md[2]) if md else progress.ionic_history[-1]["free_energy_ev"]
        if toten is None or math.isclose(toten, osz_free, rel_tol=1e-7, abs_tol=1e-5):
            sigma0 = float(md[3]) if md else progress.ionic_history[-1]["energy_zero_ev"]
            sigma_source = "OSZICAR E0"

    def finite(value):
        return value if value is not None and math.isfinite(value) else None

    energy, toten, sigma0 = map(finite, (energy, toten, sigma0))
    stage = "unavailable" if energy is None and sigma0 is None else (
        "completed_output" if status == "finished" else "latest_partial")
    iterations = list(_ITERATION.finditer(outcar))
    last_cycle = outcar[iterations[-1].end():] if iterations else outcar
    return {
        "path": relative,
        "status": status,
        "energy_ev": energy,
        "energy_source": energy_source,
        "ionic_step": ionic_step or None,
        "electronic_step": progress.electronic_step or None,
        "max_force_ev_a": peak,
        "timing_footer": progress.finished,
        "ionic_accuracy_reached": progress.ionic_converged,
        "errors": errors,
        "warnings": warnings,
        **geometry,
        "toten_ev": toten,
        "toten_ev_per_atom": toten / n if toten is not None and n else None,
        "sigma0_ev": sigma0,
        "sigma0_ev_per_atom": sigma0 / n if sigma0 is not None and n else None,
        "sigma0_source": sigma_source if sigma0 is not None else None,
        "energy_ev_per_atom": energy / n if energy is not None and n else None,
        "energy_stage": stage,
        "electronic_ediff_reached": "aborting loop because ediff is reached" in last_cycle.lower(),
    }


def run_summary(args):
    root = Path(args.directory).expanduser().resolve()
    if not root.is_dir():
        raise NotADirectoryError(f"Calculation directory does not exist: {root}")
    rows = []
    scan_errors = []

    def record_error(exc):
        scan_errors.append({"path": os.path.relpath(exc.filename or root, root), "message": exc.strerror or str(exc)})

    for path, dirs, filenames in os.walk(root, onerror=record_error, followlinks=False):
        dirs[:] = sorted(d for d in dirs if not d.startswith(".") and d not in _IGNORED_DIRS)
        files = set(filenames)
        if not (files & _OUTPUTS or {"INCAR", "POSCAR"} <= files):
            continue
        directory = Path(path)
        try:
            rows.append(_summarize_directory(directory, directory.relative_to(root).as_posix(), files))
        except OSError as exc:
            record_error(exc)

    result = {"root": str(root), "count": len(rows), "rows": rows, "scan_errors": scan_errors}
    if args.csv is not None:
        destination = Path(args.csv).expanduser()
        with destination.open("x", encoding="utf-8", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=_COLUMNS)
            writer.writeheader()
            for row in rows:
                writer.writerow({**row, "errors": " | ".join(row["errors"]), "warnings": " | ".join(row["warnings"])})
        result["csv"] = str(destination.resolve())
    return result


def display_summary(result):
    stages = {"unavailable": "no energy yet", "latest_partial": "latest recorded energy (run incomplete)",
              "completed_output": "completed output"}
    print(f"Run directory  {result['root']}")
    print("Cell cross section = |a×b|. For slabs parallel to a and b, this is the area of one face.")
    for row in result["rows"]:
        area = row["area_ab_angstrom2"]
        area_text = f"{area:.5f} Å²" if area is not None else "–"
        print(f"\n[{row['path']}]  {row['formula'] or 'Unknown formula'}  |  "
              f"{row['atom_count'] if row['atom_count'] is not None else '–'} atoms  |  "
              f"|a×b| {area_text}  |  {row['structure_source'] or 'No structure available'}")
        ediff = "  EDIFF reached" if row["electronic_ediff_reached"] else ""
        print(f"  {row['status']}  ·  {stages[row['energy_stage']]}  |  "
              f"Ionic step {row['ionic_step'] or '–'}  Electronic step {row['electronic_step'] or '–'}{ediff}")
        if row["toten_ev"] is None and row["sigma0_ev"] is None:
            print("  TOTEN  – eV   – eV/atom    E0 (σ→0)  – eV")
        for label, value, normalized, source in (
                ("TOTEN", row["toten_ev"], row["toten_ev_per_atom"], "OUTCAR"),
                ("E0 (σ→0)", row["sigma0_ev"], row["sigma0_ev_per_atom"], row["sigma0_source"])):
            if value is not None:
                per_atom = f"   {normalized:.8f} eV/atom" if normalized is not None else ""
                print(f"  {label:<9} {value:.8f} eV{per_atom}   [{source}]")
        if row["errors"]:
            print("  Errors  " + ", ".join(row["errors"]))
    if not result["rows"]:
        print("No VASP calculation directories found.")
    for issue in result["scan_errors"]:
        print(f"{issue['path']}: {issue['message']}")
    if "csv" in result:
        print(result["csv"])
