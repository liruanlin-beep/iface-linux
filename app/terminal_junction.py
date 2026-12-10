"""Rigid-gap heterojunction screening with matched frozen-slab energy references."""
import argparse
import hashlib
import itertools
import json
import math
import os
import re
import subprocess
import tempfile
import time
from collections import defaultdict
from pathlib import Path
from types import SimpleNamespace

from app.cluster_models import _input, _output_directory, build_interfaces
from app.cluster_prepare import prepare, verify_prepared
from app.cluster_resources import parse_cores
from app.cluster_slurm import submit_slurm
from app.cluster_summary import _summarize_directory


PARTS = ("interface", "substrate", "film")
EV_A2_TO_J_M2 = 16.02176634


def register(subs):
    junction = subs.add_parser("junction", help="Build, select and evaluate heterojunction series")
    commands = junction.add_subparsers(dest="action", required=True)
    build = commands.add_parser("build", help="Build candidates from two oriented bulk structures")
    # argparse otherwise treats a leading negative Miller index as an unknown option.
    build._negative_number_matcher = re.compile(
        rf"(?:{build._negative_number_matcher.pattern})|(?:-\d+,[+-]?\d+,[+-]?\d+/[+-]?\d+,[+-]?\d+,[+-]?\d+$)")
    build.add_argument("substrate", type=Path)
    build.add_argument("film", type=Path)
    build.add_argument("--planes", nargs="+", required=True, metavar="H,K,L/H,K,L")
    build.add_argument("--layers", nargs="+", required=True, metavar="SUB:FILM")
    build.add_argument("--max-strain", type=float, default=0.05)
    build.add_argument("--max-area", type=float, default=100)
    shift = commands.add_parser("shift", help="Scan gaps of an existing ordered interface POSCAR")
    shift.add_argument("structure", type=Path)
    shift.add_argument("--substrate-sites", default="auto", metavar="auto|1-4,8", help="Use the saved site mapping or specify one-based substrate atom IDs")
    for p in (build, shift):
        p.add_argument("--gaps", nargs="+", type=float, required=True, help="Target nearest-plane spacings in angstroms")
        p.add_argument("--out", type=Path, required=True)
        p.add_argument("--mesh", type=int, nargs=3, default=[5, 5, 1])
        p.add_argument("--encut", type=float, default=520, help="Common cutoff in eV for all three calculations")
        p.set_defaults(handler=generate)
    submit = commands.add_parser("submit", help="Prepare selected candidates and their two frozen references")
    submit.add_argument("series", type=Path)
    submit.add_argument("--ids", required=True, help="Explicit model IDs, e.g. 1,4-6 or all")
    submit.add_argument("--cores", type=parse_cores, required=True)
    submit.add_argument("--execute", action="store_true", help="Submit to Slurm; default is a scheduler preflight")
    submit.set_defaults(handler=dispatch_selected)
    report = commands.add_parser("report", help="Compare sampled gaps and test thickness convergence")
    report.add_argument("series", type=Path)
    report.add_argument("--tolerance", type=float, default=0.05, help="Maximum spread of work of separation in J/m²")
    report.add_argument("--watch", action="store_true", help="Wait for this selection to leave the Slurm queue and re-read VASP files")
    report.add_argument("--out", type=Path, help="Maintain an atomic JSON report at this path")
    report.set_defaults(handler=collect)


def ids(value, maximum):
    if value == "all":
        return list(range(1, maximum + 1))
    found = set()
    for item in value.split(","):
        ends = item.split("-")
        if len(ends) > 2 or not all(e.isdecimal() for e in ends):
            raise ValueError("Enter comma-separated IDs or ranges, e.g. 1,3-5")
        low, high = int(ends[0]), int(ends[-1])
        if not 1 <= low <= high <= maximum:
            raise ValueError(f"ID range outside 1..{maximum}: {item}")
        found.update(range(low, high + 1))
    return sorted(found)


def _plane(pair):
    planes = tuple(tuple(map(int, v.split(","))) for v in pair.split("/"))
    if len(planes) != 2 or any(len(p) != 3 or not any(p) for p in planes):
        raise ValueError("Use two nonzero Miller triples such as 1,1,0/1,1,0")
    return planes


def _layers(pair):
    layers = tuple(map(int, pair.split(":")))
    if len(layers) != 2 or not all(1 <= n <= 80 for n in layers):
        raise ValueError("Use two layer counts in 1..80 such as 3:4")
    return layers


def change_gap(structure, substrate, target):
    """Unwrap a possibly translated periodic stack, preserving registry and outer vacuum."""
    import numpy as np
    from pymatgen.core import Structure
    lattice = structure.lattice.matrix.copy()
    normal = np.cross(lattice[0], lattice[1])
    normal /= np.linalg.norm(normal)
    period = float(lattice[2] @ normal)
    if period < 0:
        normal, period = -normal, -period
    mask = np.array([i + 1 in substrate for i in range(len(structure))])
    if not mask.any() or mask.all():
        raise ValueError("Both substrate and film must contain atoms")
    frac = structure.frac_coords.copy()
    heights = frac[:, 2] % 1
    order = np.argsort(heights, kind="stable")
    starts = [j for j in range(len(order)) if mask[order[j]] and not mask[order[j-1]]]
    if len(starts) != 1:
        raise ValueError("The two selected blocks interleave along the a×b normal; check atom IDs")
    start = starts[0]
    outer = (heights[order[start]] - heights[order[start - 1]]) % 1 * period
    z = (heights - heights[order[start]]) % 1
    old_gap = (z[~mask].min() - z[mask].max()) * period
    if old_gap < 1e-5 or outer < 1e-5:
        raise ValueError("The selected blocks do not have distinct boundary planes")
    frac[:, 2] = z
    xyz = frac @ lattice + 0.5 * outer * normal
    delta = target - old_gap
    xyz[~mask] += delta * normal
    lattice[2] += delta * normal
    return Structure(lattice, structure.species, xyz, coords_are_cartesian=True,
                     site_properties=structure.site_properties), float(outer)


def _hash(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _membership(path, selection, size):
    if selection != "auto":
        return set(ids(selection, size))
    source = path.resolve()
    manifest = source.parents[1] / "junction.json"
    if manifest.is_file() and source.name == "interface.vasp":
        for record in _load(manifest.parent)["models"]:
            if source.parent.name == record["directory"] and _hash(source) == record["hashes"]["interface"]:
                return set(record["substrate_sites"])
    raise ValueError("No verified substrate map for this structure. Supply --substrate-sites, e.g. 1-8,12.")


def generate(args):
    from pymatgen.io.vasp.inputs import Poscar
    gaps = sorted(set(args.gaps))
    if not gaps or not all(0.5 <= g <= 10 for g in gaps):
        raise ValueError("Each target gap must be in 0.5..10 angstroms")
    if min(args.mesh) < 1 or not 0 < args.encut <= 2000:
        raise ValueError("Enter a positive k mesh and a finite cutoff up to 2000 eV")
    build = args.action == "build"
    pairs = list(dict.fromkeys(map(_plane, args.planes))) if build else [None]
    layers = sorted(set(map(_layers, args.layers))) if build else [None]
    if len(gaps) * len(pairs) * len(layers) > 300:
        raise ValueError("A series supports at most 300 candidates")
    records, skipped = [], []
    with _output_directory(args.out) as stage:
        for j, (plane, counts) in enumerate(itertools.product(pairs, layers), 1):
            if build:
                base = stage / "seeds" / f"{j:03}"
                try:
                    build_interfaces(SimpleNamespace(substrate=args.substrate, film=args.film, substrate_miller=plane[0],
                        film_miller=plane[1], substrate_layers=counts[0], film_layers=counts[1], gap=[gaps[0]],
                        limit=1, max_area=args.max_area, max_strain=args.max_strain, max_atoms=1000, output=base))
                except ValueError as exc:
                    if str(exc) != "No interfaces passed the requested geometry limits.":
                        raise
                    skipped.append({"planes":plane,"layers":counts,"reason":str(exc)})
                    continue
                seed = json.loads((base / "model.json").read_text())
                candidate = seed["models"][0]
                structure, _ = _input(base / candidate["poscar"])
                sub = set(candidate["substrate_sites"])
                termination = candidate["termination"]
            else:
                structure, source = _input(args.structure)
                sub = _membership(args.structure, args.substrate_sites, len(structure))
                termination = "imported"
            for gap in gaps:
                n = len(records) + 1
                shifted, vacuum = change_gap(structure, sub, gap)
                directory = stage / f"model-{n:03}"
                directory.mkdir()
                hashes = {}
                for part in PARTS:
                    model = shifted.copy()
                    if part != "interface":
                        model.remove_sites([i for i in range(len(model)) if ((i + 1 in sub) != (part == "substrate"))])
                    path = directory / (part + ".vasp")
                    Poscar(model, sort_structure=False).write_file(path)
                    hashes[part] = _hash(path)
                metric = [round(float(v), 5) for v in (shifted.lattice.a, shifted.lattice.b, shifted.lattice.gamma)]
                records.append(dict(id=n, directory=directory.name, planes=plane, layers=counts,
                    termination=termination, gap_A=gap, outer_vacuum_A=round(vacuum, 6), metric=metric,
                    area_A2=shifted.lattice.a * shifted.lattice.b * math.sin(math.radians(shifted.lattice.gamma)),
                    substrate_atoms=len(sub), film_atoms=len(shifted)-len(sub), substrate_sites=sorted(sub),
                    formula=shifted.composition.formula, hashes=hashes))
        if not records:
            raise ValueError("No requested orientation/layer combination passed the matching limits")
        inputs = seed["inputs"] if build else source
        (stage / "junction.json").write_text(json.dumps(dict(version=1, inputs=inputs, models=records,
            skipped=skipped, mesh=args.mesh, encut=args.encut), ensure_ascii=False, indent=2)+"\n", encoding="utf8")
    return {"series":str(args.out.resolve()), "count": len(records), "skipped":skipped, "models": [
        {key:r[key] for key in ("id","directory","planes","layers","gap_A","formula")} for r in records]}


def _load(directory):
    data = json.loads((directory / "junction.json").read_text(encoding="utf8"))
    if data.get("version") != 1 or not data.get("models"):
        raise ValueError("This directory does not contain a supported junction series")
    for n, model in enumerate(data["models"], 1):
        name = f"model-{n:03}"
        model_dir = directory / name
        if model.get("id") != n or model.get("directory") != name or model_dir.is_symlink():
            raise ValueError("Invalid or redirected junction candidate directory")
        if (model_dir / "runs").is_symlink() or any((model_dir/"runs"/p).is_symlink() for p in PARTS):
            raise ValueError("Calculation directories must belong to their candidate")
    return data


def _job(series, model, part):
    return series / model["directory"] / "runs" / part


def dispatch_selected(args):
    data = _load(args.series)
    selection = ids(args.ids, len(data["models"]))
    tasks = []
    # Check and preview every requested job before sending the first one.
    for number in selection:
        model = data["models"][number-1]
        for part in PARTS:
            job = _job(args.series, model, part)
            source = job.parents[1] / (part+".vasp")
            if _hash(source) != model["hashes"][part]:
                raise ValueError(f"Candidate {number}: source structure changed")
            if not job.exists():
                prepare(SimpleNamespace(poscar=source, out=job, preset="static", launcher="slurm", mesh=data["mesh"],
                    settings=[f"ENCUT={data['encut']}", "EDIFF=1e-6", "ISMEAR=0", "SIGMA=0.05"],
                    potentials=None, potcar_root=None, script=None, vasp_command=None))
            manifest = verify_prepared(job)
            if (manifest["preset"] != "static" or manifest["mesh"] != data["mesh"]
                    or float(manifest["incar_overrides"]["ENCUT"]) != data["encut"]):
                raise ValueError(f"Calculation settings differ from this series: {job}")
            if _hash(job/"POSCAR") != model["hashes"][part]:
                raise ValueError(f"Prepared geometry differs from candidate {number}: {part}")
            receipt = job / ".iface-slurm.json"
            record = json.loads(receipt.read_text()) if receipt.exists() else None
            if record is not None and (record.get("state") != "submitted" or not record.get("job_id")):
                raise ValueError(f"Unconfirmed prior submission: {receipt}. Reconcile with Slurm before retrying.")
            if record is None:
                preview = submit_slurm(SimpleNamespace(directory=job, execute=False, cores=args.cores))
                if not preview.get("ok"):
                    return {"ok":False, "model":number, "part":part, "preflight":preview}
            tasks.append((number, part, job, record))
    rows = []
    for n, part, job, record in tasks:
        if record is None and args.execute:
            record = submit_slurm(SimpleNamespace(directory=job, execute=True, cores=args.cores))
        rows.append(dict(id=n, part=part, state=record["state"] if record and "state" in record else "preflight",
                         job_id=record.get("job_id") if record else None, cores=record.get("cores") if record else args.cores))
        if record is not None and not record.get("ok"):
            return {"ok":False,"jobs":rows,"error":record}
    return {"ok":True, "jobs":rows}


def _completed_energy(series, model, part):
    job = _job(series, model, part)
    if not (job / "OUTCAR").is_file():
        return None
    verify_prepared(job)
    if _hash(job / "POSCAR") != model["hashes"][part]:
        raise ValueError(f"Geometry has changed: {job}")
    row = _summarize_directory(job, ".", {p.name for p in job.iterdir()})
    if row["status"] == "finished" and row["electronic_ediff_reached"] and not row["errors"]:
        return row["toten_ev"]
    return None


def convergence(points, tolerance):
    """Smallest tested thickness consistent with every thicker sample and two thicker checks."""
    points = sorted(points)
    if len(points) < 3:
        return "need_at_least_three_thicknesses", None
    if any(value is None for _, value in points):
        return "waiting_for_complete_series", None
    for i in range(len(points)-2):
        values = [v for _, v in points[i:]]
        if max(values) - min(values) <= tolerance:
            return "converged_on_sampled_grid", points[i][0]
    return "extend_thickness_grid", None


def report_series(args):
    if not math.isfinite(args.tolerance) or args.tolerance <= 0:
        raise ValueError("The convergence tolerance must be positive and finite")
    data = _load(args.series)
    rows, gap_groups, thickness_groups = [], defaultdict(list), defaultdict(list)
    for m in data["models"]:
        energies = [_completed_energy(args.series, m, p) for p in PARTS]
        work = None if None in energies else (energies[1]+energies[2]-energies[0])*EV_A2_TO_J_M2/m["area_A2"]
        row = dict(id=m["id"], layers=m["layers"], planes=m["planes"], gap_A=m["gap_A"],
                   area_A2=m["area_A2"], energies_eV=dict(zip(PARTS, energies)), Wsep_J_m2=work)
        rows.append(row)
        registry = json.dumps([m["planes"], m["termination"], m["metric"]])
        gap_groups[(registry,tuple(m["layers"] or []))].append(row)
        if m["layers"]:
            a,b = m["layers"]
            for axis, fixed, varied in (("substrate",b,a),("film",a,b),("both, fixed film-minus-substrate",b-a,a)):
                thickness_groups[(registry,m["gap_A"],axis,fixed)].append((varied,work))
    gaps = []
    for (reg, levels), group in gap_groups.items():
        complete = all(r["Wsep_J_m2"] is not None for r in group)
        best = max(group,key=lambda r:r["Wsep_J_m2"]) if complete and len(group) > 1 else None
        gaps.append(dict(registry=json.loads(reg), layers=levels, model_ids=[r["id"] for r in group],
                         best_sampled_gap_A=best["gap_A"] if best else None,
                         boundary=best["gap_A"] in (min(r["gap_A"] for r in group),max(r["gap_A"] for r in group)) if best else None))
    layers = []
    for (reg,gap,axis,fixed), points in thickness_groups.items():
        if len(points) < 2:
            continue
        state, value = convergence(points,args.tolerance)
        if any(s["planes"] == json.loads(reg)[0] for s in data.get("skipped", [])):
            state, value = "incomplete_orientation_grid", None
        pair = None if value is None else ([fixed,value] if axis=="film" else [value,fixed] if axis=="substrate" else [value,value+fixed])
        layers.append(dict(registry=json.loads(reg),gap_A=gap,axis=axis,fixed=fixed,status=state,
                           tested=sorted(p[0] for p in points),recommended_layer_pair=pair))
    return {"models":rows,"gap_comparisons":gaps,"thickness_convergence":layers,"tolerance_J_m2":args.tolerance}


def collect(args):
    targets = defaultdict(set)
    if args.watch:
        for m in _load(args.series)["models"]:
            for part in PARTS:
                receipt = _job(args.series, m, part) / ".iface-slurm.json"
                if receipt.exists():
                    rec = json.loads(receipt.read_text())
                    if rec.get("state") != "submitted":
                        raise ValueError(f"Reconcile unconfirmed submission: {receipt}")
                    number, _, cluster = str(rec["job_id"]).partition(";")
                    if not number.isdigit():
                        raise ValueError(f"Invalid job number in {receipt}")
                    targets[cluster].add(number)
        if not targets:
            raise ValueError("Submit a selection before using --watch")
    if args.out and args.out.exists():
        existing = json.loads(args.out.read_text(encoding="utf8"))
        if not isinstance(existing,dict) or existing.get("junction_series") != str(args.series.resolve()):
            raise ValueError("Choose a new report file or a previous report for this series")
    while True:
        active = []
        for cluster, numbers in targets.items():
            cmd = ["squeue","--me","--noheader","--format=%A"]
            if cluster:
                cmd.append("--clusters="+cluster)
            proc = subprocess.run(cmd,capture_output=True,text=True)
            if proc.returncode:
                raise RuntimeError(proc.stderr.strip() or "Could not read the Slurm queue")
            active.extend(sorted(numbers.intersection(proc.stdout.split())))
        result = report_series(args)
        result["junction_series"] = str(args.series.resolve())
        if targets:
            result["active_selected_job_ids"] = active
        if args.out:
            with tempfile.NamedTemporaryFile("w",dir=args.out.parent,delete=False,encoding="utf8") as f:
                json.dump(result,f,indent=2,ensure_ascii=False,allow_nan=False)
                f.write("\n")
            os.replace(f.name,args.out)
        if not active:
            return result
        time.sleep(60)
