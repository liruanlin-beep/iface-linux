"""File-based PDOS, charge-difference and surface-energy analyses."""

from dataclasses import asdict
from math import isfinite
from pathlib import Path
from xml.etree.ElementTree import ParseError

from app.cluster_models import _output_directory


def register(subs):
    surface = subs.add_parser("surface-energy", help="Calculate surface energy from the exposed area and number of faces")
    surface.add_argument("--slab-energy", type=float, required=True, help="Slab total energy in eV")
    surface.add_argument("--bulk-energy-per-atom", type=float, required=True, help="Bulk reference in eV per atom")
    surface.add_argument("--atoms", type=int, required=True)
    surface.add_argument("--area", type=float, required=True, help="Area of one face in square angstroms")
    surface.add_argument("--surfaces", type=int, default=2)
    surface.set_defaults(handler=surface_energy)
    pdos = subs.add_parser("pdos", help="Export density-of-states plots and an Excel workbook from vasprun.xml")
    pdos.add_argument("vasprun", type=Path)
    pdos.add_argument("--out", "-o", type=Path, required=True, help="New publication export directory")
    pdos.set_defaults(handler=export_pdos)
    charge = subs.add_parser("charge-diff", help="Compute and export a charge-density difference from three CHGCAR files")
    charge.add_argument("interface", type=Path)
    charge.add_argument("substrate", type=Path)
    charge.add_argument("film", type=Path)
    charge.add_argument("--out", "-o", type=Path, required=True, help="New publication export directory")
    charge.add_argument("--full-grid-excel", action="store_true", help="Include every grid point in XLSX as well as NPZ")
    charge.set_defaults(handler=export_charge)


def surface_energy(args):
    from app.core.result_analysis import calculate_surface_energy
    if not all(map(isfinite, [args.slab_energy, args.bulk_energy_per_atom, args.area])):
        raise ValueError("All energies and area must be finite")
    value, joules = calculate_surface_energy(args.slab_energy, args.bulk_energy_per_atom,
                                            args.atoms, args.area, args.surfaces)
    return {"energy_ev_per_angstrom2": value, "energy_j_per_m2": joules, "area_angstrom2": args.area,
            "surfaces": args.surfaces, "slab_energy_ev": args.slab_energy,
            "bulk_energy_ev_per_atom": args.bulk_energy_per_atom, "atoms": args.atoms}


def export_pdos(args):
    from app.core.science_exports import load_pdos_from_vasprun, export_pdos_publication
    try:
        from lxml.etree import XMLSyntaxError
    except ImportError:
        XMLSyntaxError = ParseError
    source = args.vasprun.expanduser().resolve(strict=True)
    dest = args.out.expanduser().absolute()
    with _output_directory(dest) as tmp:
        try:
            data = load_pdos_from_vasprun(source)
        except (ParseError, XMLSyntaxError, KeyError, IndexError, AttributeError, TypeError) as exc:
            raise ValueError(f"Could not obtain projected DOS from {source}; check the XML and LORBIT setting: {exc}") from exc
        if len(data.channels) < 2:
            raise ValueError("No projected DOS found. Supply a vasprun.xml with site/orbital projections (e.g. LORBIT=11).")
        outputs = export_pdos_publication(data, tmp)
    return {"output": str(dest), "fermi_energy_ev": data.fermi_ev, "channels": list(data.channels),
            "energy_points": len(data.energies_ev),
            "files": {name: str(dest / Path(path).name) for name, path in outputs.items()}}


def export_charge(args):
    from app.core.charge_density import calculate_charge_difference
    from app.core.science_exports import export_charge_difference_publication
    sources = [p.expanduser().resolve(strict=True) for p in (args.interface, args.substrate, args.film)]
    dest = args.out.expanduser().absolute()
    with _output_directory(dest) as tmp:
        try:
            result = calculate_charge_difference(*sources, tmp / "CHGCAR_diff")
        except (KeyError, IndexError, StopIteration, TypeError) as exc:
            raise ValueError(f"Cannot parse the supplied CHGCAR grid: {exc}") from exc
        outputs = export_charge_difference_publication(result, tmp, include_full_grid_excel=args.full_grid_excel)
    return {"output": str(dest), "report": asdict(result.report), "full_grid_excel": args.full_grid_excel,
            "files": {name: str(dest / Path(path).name) for name, path in outputs.items()}}
