"""Bulk-relaxation inputs and interface reconstruction for terminal campaigns."""

import hashlib
from pathlib import Path
from types import SimpleNamespace

from app import cluster_models, cluster_prepare
from app import terminal_workflow_stages as stages


def options(parser):
    parser.add_argument("--substrate", type=Path, required=True)
    parser.add_argument("--film", type=Path, required=True)
    parser.add_argument("--bulk-mesh", type=int, nargs=3, default=[5, 5, 5])
    for name in ("substrate", "film"):
        parser.add_argument(f"--{name}-miller", type=int, nargs=3, default=[1, 0, 0])
        parser.add_argument(f"--{name}-layers", type=int, default=6)
    parser.add_argument("--gap", type=float, nargs="+", default=[2.5])
    parser.add_argument("--max-strain", type=float, default=0.05)
    parser.add_argument("--max-area", type=float, default=500)
    parser.add_argument("--max-atoms", type=int, default=1000)
    parser.add_argument("--limit", type=int, default=3)


def bulk_inputs(args):
    if (min(args.bulk_mesh) < 1 or not 1 <= args.limit <= 300 or not 1 <= args.max_atoms <= 1000
            or not 0 < args.max_area < float("inf") or not 0 < args.max_strain <= 0.25
            or not all(0.5 <= gap <= 10 for gap in args.gap)):
        raise ValueError("Invalid bulk mesh, geometry limits or interface spacing")
    for label in ("substrate", "film"):
        cluster_models._check_plane(getattr(args, label + "_miller"), getattr(args, label + "_layers"))
    keys = ("bulk_mesh", "substrate_miller", "film_miller", "substrate_layers", "film_layers",
            "gap", "max_area", "max_atoms", "max_strain", "limit")
    config = {key: getattr(args, key) for key in keys}
    cases, snapshots, seen = {}, {}, {}
    for label, name in (("bulkA", "substrate"), ("bulkB", "film")):
        path = getattr(args, name).expanduser().resolve(strict=True)
        if path.suffix.lower() == ".cif":
            from pymatgen.io.vasp.inputs import Poscar
            struct, _ = cluster_models._input(path)
            pos = Poscar(struct, sort_structure=True)
            data = pos.get_str().encode("utf-8")
            elements, counts = list(pos.site_symbols), list(pos.natoms)
        else:
            elements, counts = cluster_prepare.validate_poscar(path)
            data = path.read_bytes()
        if not 1 <= sum(counts) <= 1000:
            raise ValueError("Bulk input must contain 1..1000 sites")
        digest = hashlib.sha256(data).hexdigest()
        original = stages.sha256_file(path)
        if digest in seen:
            config[name + "_case"] = seen[digest]
            if str(path) not in cases[seen[digest]]["sources"]:
                cases[seen[digest]]["sources"].append(str(path))
            continue
        config[name + "_case"] = label
        seen[digest] = label
        cases[label] = {"sources": [str(path)], "sha256": digest, "original_sha256": original,
                        "elements": elements, "atoms": sum(counts), "substrate_sites": None, "kind": "bulk"}
        snapshots[label] = data
    return cases, config, snapshots


def rebuild(root, state, task):
    # Geometry is published atomically by build_interfaces. A crash after modelling can reuse it.
    from app.terminal_workflow import _candidates, _load, _task_graph
    cfg = state["adaptive"]
    parents = {}
    for name in ("substrate", "film"):
        parents[name] = stages._from_parent(root, state, {"case": cfg[name + "_case"]}, "relax", "CONTCAR")
    output = stages.attempt_dir(root, task) / "models"
    manifest = output / "model.json"
    if not manifest.is_file():
        options = {k: cfg[k] for k in ("substrate_miller", "film_miller", "substrate_layers", "film_layers",
                                       "gap", "max_area", "max_atoms", "max_strain", "limit")}
        cluster_models.build_interfaces(SimpleNamespace(**parents, **options, output=output))
    geometry = _load(manifest)
    if any(geometry["inputs"][name]["sha256"] != stages.sha256_file(path) for name, path in parents.items()):
        raise ValueError("Reconstructed candidates belong to different relaxed bulk inputs")
    cases = _candidates(SimpleNamespace(poscar=[], models=[manifest], groups=None, charge=state["charge"]))
    tasks = {}
    for case, record in cases.items():
        record["snapshot"] = str(Path(record["sources"][0]).relative_to(root))
        tasks.update(_task_graph(case, state, initial=["adaptive.rebuild"]))
    state["cases"].update(cases)
    state["tasks"].update(tasks)
    return {"models": list(cases), "outputs": {"models/model.json": stages.sha256_file(manifest)}}
