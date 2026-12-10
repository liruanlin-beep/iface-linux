"""Headless surface and coherent-interface modelling for the cluster CLI."""

import hashlib
import json
from contextlib import contextmanager
from dataclasses import asdict
from importlib.metadata import version
from math import isfinite
from pathlib import Path
from tempfile import TemporaryDirectory

from app.version import VERSION


def register(subparsers):
    slab = subparsers.add_parser("slab", help="Cut a bulk structure along a Miller plane")
    slab.add_argument("structure", type=Path, help="Bulk CIF or POSCAR")
    slab.add_argument("--miller", type=int, nargs=3, default=(0, 0, 1), metavar=("H", "K", "L"))
    slab.add_argument("--layers", type=int, default=6, help="Number of atomic planes")
    slab.add_argument("--vacuum", type=float, default=15.0, help="Vacuum on each side in angstroms")
    slab.add_argument("--termination", type=int, default=0, help="Zero-based termination index")
    slab.set_defaults(handler=build_slab)

    iface = subparsers.add_parser("interface", help="Find coherent substrate/film geometry candidates")
    iface.add_argument("substrate", type=Path, help="Bulk substrate CIF or POSCAR")
    iface.add_argument("film", type=Path, help="Bulk film CIF or POSCAR")
    for part in ("substrate", "film"):
        iface.add_argument(f"--{part}-miller", type=int, nargs=3, default=(1, 0, 0),
                           metavar=("H", "K", "L"))
        iface.add_argument(f"--{part}-layers", type=int, default=6,
                           help=f"{part.capitalize()} thickness in oriented unit planes")
    iface.add_argument("--gap", type=float, nargs="+", default=[2.5], help="Interfacial gaps in angstroms")
    iface.add_argument("--max-strain", type=float, default=0.05, help="Fractional strain limit (0.05 = 5%%)")
    iface.add_argument("--max-area", type=float, default=500.0, help="Maximum interface area in square angstroms")
    iface.add_argument("--max-atoms", type=int, default=1000)
    iface.add_argument("--limit", type=int, default=24, help="Maximum number of candidates")
    iface.set_defaults(handler=build_interfaces)

    for parser in (slab, iface):
        parser.add_argument("--out", "--output", "-o", dest="output", type=Path, required=True,
                            help="New output directory")


def _input(path):
    from pymatgen.core import Structure

    path = path.expanduser().resolve(strict=True)
    if not path.is_file():
        raise ValueError(f"Expected a bulk structure file: {path}")
    data = path.read_bytes()
    try:
        structure = Structure.from_file(path)
    except ValueError:
        # A user-renamed POSCAR can have an arbitrary or missing filename suffix.
        if path.suffix.lower() == ".cif":
            raise
        structure = Structure.from_str(data.decode("utf-8-sig"), fmt="poscar")
    if not structure.is_ordered:
        raise ValueError(f"Resolve partial site occupancies before constructing a model: {path}")
    return structure, {"path": str(path), "sha256": hashlib.sha256(data).hexdigest()}


@contextmanager
def _output_directory(path):
    """Stage all files and reserve the destination exclusively before publishing."""
    path = path.expanduser().absolute()
    if path.exists() or path.is_symlink():
        raise FileExistsError(f"Output directory already exists: {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".iface-model-", dir=path.parent) as directory:
        staged = Path(directory) / "model"
        staged.mkdir()
        yield staged
        if path.exists() or path.is_symlink():
            raise FileExistsError(f"Output directory already exists: {path}")
        staged.rename(path)


def _save_manifest(staged, output, manifest):
    manifest.update(iface_version=VERSION, pymatgen_version=version("pymatgen"))
    filename = "model.json"
    (staged / filename).write_text(
        json.dumps(manifest, indent=2, ensure_ascii=False, allow_nan=False) + "\n", encoding="utf-8"
    )
    return {"output": str(output.expanduser().absolute()), "manifest": str(output.expanduser().absolute() / filename),
            "count": len(manifest["models"]), "models": [model["poscar"] for model in manifest["models"]]}


def _check_plane(miller, layers):
    if not any(miller):
        raise ValueError("Miller indices cannot all be zero.")
    if layers < 1:
        raise ValueError("Layer count must be at least 1.")


def build_slab(args):
    from app.core.input_generators import write_poscar
    from app.core.slab_builder import generate_slab

    _check_plane(args.miller, args.layers)
    if not isfinite(args.vacuum) or args.vacuum <= 0 or args.termination < 0:
        raise ValueError("Vacuum must be finite and positive and the termination index must be nonnegative.")
    with _output_directory(args.output) as staged:
        structure, source = _input(args.structure)
        slab = generate_slab(structure, args.miller, args.layers, args.vacuum, args.termination)
        if slab.termination.index != args.termination:
            raise ValueError(f"Termination {args.termination} is unavailable; last index is {slab.termination.index}.")
        write_poscar(staged / "POSCAR", slab.lightweight, selective_dynamics=False)
        return _save_manifest(staged, args.output, {
            "kind": "slab", "input": source,
            "parameters": {"miller": args.miller, "layers": args.layers,
                           "vacuum_each_side_angstrom": args.vacuum, "termination_index": args.termination},
            "models": [{"poscar": "POSCAR", "termination": asdict(slab.termination), "summary": slab.summary}],
        })


def build_interfaces(args):
    from app.core.input_generators import write_poscar
    from app.core.interface_builder import search_interface_candidates

    _check_plane(args.substrate_miller, args.substrate_layers)
    _check_plane(args.film_miller, args.film_layers)
    if any(not 0.5 <= gap <= 10.0 for gap in args.gap):
        raise ValueError("Each gap must be between 0.5 and 10 angstroms.")
    if args.limit < 1 or not isfinite(args.max_area):
        raise ValueError("Candidate limit must be positive and maximum area must be finite.")
    offsets = ((0., 0.), (0.5, 0.), (0., 0.5), (0.5, 0.5))
    params = {
        "substrate_miller": args.substrate_miller, "film_miller": args.film_miller,
        "substrate_layers": args.substrate_layers, "film_layers": args.film_layers,
        "gap_values": args.gap, "lateral_offsets": offsets, "max_area": args.max_area,
        "max_strain": args.max_strain, "max_atoms": args.max_atoms, "limit": args.limit,
    }
    with _output_directory(args.output) as staged:
        substrate, substrate_source = _input(args.substrate)
        film, film_source = _input(args.film)
        candidates = search_interface_candidates(substrate, film, **params)
        if not candidates:
            raise ValueError("No interfaces passed the requested geometry limits.")
        records = []
        for number, candidate in enumerate(candidates, 1):
            directory = staged / f"candidate_{number:03d}"
            directory.mkdir()
            write_poscar(directory / "POSCAR", candidate.lightweight, selective_dynamics=False)
            # write_poscar stably groups by first-seen species. Preserve material
            # membership in that exported order even for homochemical interfaces.
            ordered = {e: i for i, e in enumerate(candidate.lightweight.elements)}
            atoms = candidate.lightweight.atoms
            exported = sorted(range(len(atoms)), key=lambda i: ordered[atoms[i].element])
            substrate_ids = set(candidate.structure.substrate_indices)
            records.append({
                "poscar": f"{directory.name}/POSCAR", "geometry_rank": number,
                "substrate_sites": [j for j, i in enumerate(exported, 1) if i in substrate_ids],
                "geometry_penalty": candidate.score, "termination": candidate.termination,
                "gap_angstrom": candidate.gap, "lateral_offset_fractional": candidate.offset,
                "atoms": candidate.atoms, "area_angstrom2": candidate.area,
                "strain_fraction": candidate.strain, "mismatch_a_fraction": candidate.mismatch_a,
                "mismatch_b_fraction": candidate.mismatch_b, "angle_mismatch_deg": candidate.angle_mismatch_deg,
            })
        return _save_manifest(staged, args.output, {
            "kind": "interface", "inputs": {"substrate": substrate_source, "film": film_source},
            "parameters": {**params, "vacuum_over_film_angstrom": 15.0},
            "ranking": "Ascending geometry penalty among sampled candidates, prior to DFT.",
            "models": records,
        })
