"""Joint materials/layer/gap scans and like-for-like static-energy comparisons."""
import argparse
import csv
import itertools
import json
import math
import shutil
from collections import defaultdict
from pathlib import Path

from app.cluster_models import _output_directory, build_interfaces
from app.core.interface_scan import MAX_SCAN_MODELS, estimate_scan_models


def register(subs):
    terms = subs.add_parser("terminations", help="List slab terminations for a given Miller plane")
    terms.add_argument("source", type=Path)
    terms.add_argument("--miller", type=int, nargs=3, default=[0, 0, 1])
    terms.set_defaults(handler=terminations)
    surfaces = subs.add_parser("surface-scan", help="Generate slabs for multiple bulk structures, layer counts and terminations")
    surfaces.add_argument("sources", nargs="+", type=Path)
    surfaces.add_argument("--miller", type=int, nargs=3, default=[0, 0, 1])
    surfaces.add_argument("--layers", nargs="+", type=int, default=[4, 6])
    surfaces.add_argument("--vacuum", type=float, default=15)
    surfaces.add_argument("--out", required=True, type=Path)
    surfaces.set_defaults(handler=surface_scan)
    scan = subs.add_parser("scan", help="Scan material pairs, layer counts and interface gaps")
    scan.add_argument("--substrates", type=Path, nargs="+", required=True)
    scan.add_argument("--films", type=Path, nargs="+", required=True)
    for item in ("substrate", "film"):
        scan.add_argument(f"--{item}-layers", type=int, nargs="+", default=[3])
        scan.add_argument(f"--{item}-miller", type=int, nargs=3, default=[0, 0, 1])
    scan.add_argument("--gap", type=float, nargs="+", default=[2.5])
    scan.add_argument("--per-case", type=int, default=1)
    scan.add_argument("--max-atoms", type=int, default=1000)
    scan.add_argument("--max-area", type=float, default=100.0)
    scan.add_argument("--max-strain", type=float, default=0.05)
    scan.add_argument("--out", required=True, type=Path)
    scan.add_argument("--estimate", action="store_true", help="Show the estimated candidate count")
    scan.set_defaults(handler=run_scan)
    rank = subs.add_parser("rank", help="Rank comparable interfaces by total free energy from completed static calculations")
    rank.add_argument("models", type=Path, help="model.json written by scan or interface")
    rank.add_argument("workflow", type=Path, help="Workflow directory containing workflow.json")
    rank.add_argument("--csv", type=Path, help="Also write a new CSV file")
    rank.add_argument("--out", type=Path, help="Export the rankings and lowest-energy structure in each group to a new directory")
    rank.set_defaults(handler=rank_models)


def terminations(args):
    from dataclasses import asdict
    from app.cluster_models import _check_plane, _input
    from app.core.slab_builder import list_slab_terminations
    _check_plane(args.miller, 1)
    bulk, _ = _input(args.source)
    return {"miller": args.miller, "terminations": [asdict(t) for t in list_slab_terminations(bulk, args.miller)]}


def surface_scan(args):
    from app.cluster_models import build_slab
    layers = list(dict.fromkeys(args.layers))
    if min(layers) < 1 or not 0 < args.vacuum or not math.isfinite(args.vacuum):
        raise ValueError("A positive finite vacuum and positive layer counts are required")
    records = []
    with _output_directory(args.out) as stage:
        for bulk in dict.fromkeys(args.sources):
            terms = terminations(argparse.Namespace(source=bulk, miller=args.miller))["terminations"]
            if len(records) + len(terms) * len(layers) > MAX_SCAN_MODELS:
                raise ValueError(f"Scan exceeds {MAX_SCAN_MODELS} candidates")
            for layers_i, term in itertools.product(layers, terms):
                dest = stage / f"model-{len(records)+1:03d}"
                build_slab(argparse.Namespace(structure=bulk, output=dest, miller=args.miller, layers=layers_i,
                                              vacuum=args.vacuum, termination=term["index"]))
                data = json.loads((dest / "model.json").read_text(encoding="utf-8"))
                records.append({**data["models"][0], "poscar": f"{dest.name}/POSCAR",
                                "input": data["input"], "parameters": data["parameters"]})
        (stage / "model.json").write_text(json.dumps({"kind": "surface_scan", "models": records},
                                                    ensure_ascii=False, indent=2)+"\n", encoding="utf-8")
    return {"manifest": str(args.out.resolve() / "model.json"), "candidates": len(records)}


def run_scan(args):
    axes = [list(dict.fromkeys(v)) for v in (
        args.substrates, args.films, args.substrate_layers, args.film_layers, args.gap)]
    upper = estimate_scan_models(len(axes[0]), len(axes[1]), *axes[2:], args.per_case)
    if not 1 <= args.per_case or upper > MAX_SCAN_MODELS:
        raise ValueError(f"Estimated {upper} models; per-case must be positive and total at most {MAX_SCAN_MODELS}")
    if min(axes[2] + axes[3]) < 1 or any(not 0.5 <= x <= 10 for x in axes[4]):
        raise ValueError("Layer counts must be positive and gaps within 0.5–10 Å")
    if args.estimate:
        return {"maximum_candidates": upper, "combinations": upper // args.per_case}
    records, skipped = [], []
    with _output_directory(args.out) as stage:
        for index, (a, b, la, lb, gap) in enumerate(itertools.product(*axes), 1):
            dest = stage / f"set-{index:03d}"
            spec = argparse.Namespace(substrate=a, film=b, substrate_layers=la, film_layers=lb,
                                      substrate_miller=args.substrate_miller, film_miller=args.film_miller,
                                      gap=[gap], limit=args.per_case, max_strain=args.max_strain,
                                      max_area=args.max_area, max_atoms=args.max_atoms, output=dest)
            try:
                build_interfaces(spec)
            except ValueError as exc:
                if str(exc) != "No interfaces passed the requested geometry limits.":
                    raise
                skipped.append({"substrate": str(a), "film": str(b), "layers": [la, lb],
                                "gap_angstrom": gap, "reason": str(exc)})
                continue
            group = json.loads((dest / "model.json").read_text(encoding="utf-8"))
            for m in group["models"]:
                records.append({**m, "poscar": f"{dest.name}/{m['poscar']}", "inputs": group["inputs"],
                                "parameters": group["parameters"]})
        if not records:
            raise ValueError("No candidate passed the matching limits in this scan")
        manifest = {"kind": "interface_scan", "maximum_candidates": upper, "models": records, "skipped": skipped}
        (stage / "model.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2)+"\n", encoding="utf-8")
    return {"manifest": str(args.out.resolve() / "model.json"), "candidates": len(records), "skipped": skipped}


def rank_models(args):
    from app.cluster_summary import run_summary
    from app.cluster_prepare import validate_poscar
    from app.core.task_bundle import sha256_file

    path = args.models.resolve()
    models = json.loads(path.read_text(encoding="utf-8"))
    if models.get("kind") not in ("interface", "interface_scan"):
        raise ValueError("rank requires an interface collection from interface or scan")
    flow = json.loads((args.workflow / "workflow.json").read_text(encoding="utf-8"))
    groups, rows = defaultdict(list), []
    for case, meta in flow["cases"].items():
        groups[meta["sha256"]].append(case)
    for model in models["models"]:
        source = (path.parent / model["poscar"]).resolve(strict=True)
        if not source.is_relative_to(path.parent):
            raise ValueError("Model path leaves its collection")
        candidates = groups.get(sha256_file(source), [])
        tasks = [t for t in flow["tasks"].values() if t["case"] in candidates and t["stage"] == "static"]
        value, status, geometry = None, "not calculated", source
        if len(tasks) > 1:
            raise ValueError(f"Multiple static tasks reference the same model: {source}")
        if tasks:
            t = tasks[0]
            status = t["state"]
            if status == "done":
                job = args.workflow / "jobs" / t["case"] / "static" / f"attempt-{t['attempt']:03d}"
                summary = run_summary(argparse.Namespace(directory=job, csv=None))
                record = next((r for r in summary["rows"] if r["path"] == "."), {})
                if record.get("status") == "finished" and (record.get("energy_source") or "").startswith("OUTCAR TOTEN"):
                    value = record["energy_ev"]
                    for name in ("CONTCAR", "POSCAR"):
                        candidate = job / name
                        if candidate.is_file() and candidate.stat().st_size:
                            geometry = candidate
                            break
                else:
                    status = "missing completed TOTEN"
        params = model.get("parameters", models.get("parameters", {}))
        inputs = model.get("inputs", models.get("inputs", {}))
        elements, counts = validate_poscar(source)
        composition = defaultdict(int)
        for element, count in zip(elements, counts):
            composition[element] += count
        group = (inputs["substrate"]["sha256"], inputs["film"]["sha256"],
                 tuple(params["substrate_miller"]), tuple(params["film_miller"]),
                 params["substrate_layers"], params["film_layers"], tuple(sorted(composition.items())),
                 round(model["area_angstrom2"], 6))
        rows.append((group, {"model": model["poscar"], "substrate":inputs["substrate"]["path"],
                             "film":inputs["film"]["path"], "layers_A":params["substrate_layers"],
                             "layers_B":params["film_layers"], "gap_angstrom": model["gap_angstrom"],
                             "atoms": model["atoms"], "status":status, "toten_eV":value, "delta_eV":None,
                             "eV_per_atom": value/model["atoms"] if value is not None else None,
                             "best_in_group":False,"layer_screen_best":False,"geometry":str(geometry)}))
    minima, layer_minima = {}, {}
    def layer_group(g):
        counts = g[-2]
        divisor = math.gcd(*(n for _, n in counts))
        return (*g[:4], tuple((e,n//divisor) for e,n in counts),g[-1])
    for g, row in rows:
        if row["toten_eV"] is not None:
            minima[g] = min(minima.get(g, math.inf), row["toten_eV"])
            k = layer_group(g)
            layer_minima[k] = min(layer_minima.get(k,math.inf),row["eV_per_atom"])
    for g, row in rows:
        if row["toten_eV"] is not None:
            row["delta_eV"] = row["toten_eV"] - minima[g]
            row["best_in_group"] = math.isclose(row["delta_eV"],0,abs_tol=1e-9)
            row["layer_screen_best"] = math.isclose(row["eV_per_atom"],layer_minima[layer_group(g)],rel_tol=0,abs_tol=1e-9)
    result = [row for _, row in rows]
    if args.csv and result:
        with args.csv.open("x", encoding="utf-8", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=list(result[0]))
            writer.writeheader()
            writer.writerows(result)
    report = {"groups_with_energy": len(minima), "rows": result,
              "layer_comparison": "Energy per atom screens layer choices; interface stability requires suitable reference energies."}
    if getattr(args,"out",None):
        with _output_directory(args.out) as stage:
            for i, row in enumerate(result, 1):
                if row["best_in_group"]:
                    shutil.copyfile(row["geometry"],stage/f"best-{i:03d}.vasp")
            (stage/"ranking.json").write_text(json.dumps(report,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    return report
