"""Headless structure inspection, transformations and measurements."""

from contextlib import contextmanager
from itertools import product
import math
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

from app.cluster_models import _input
from app.core.element_color_manager import ElementColorManager
from app import terminal_postprocess


def _selection(parser):
    parser.add_argument("--indices", nargs="+", type=int, help="One-based site numbers")
    parser.add_argument("--element", help="Select this chemical element")
    for axis in "xyz":
        parser.add_argument("--" + axis, nargs=2, type=float, metavar=("LOW", "HIGH"), help="Cartesian range in angstrom")
    parser.add_argument("--layer", nargs=2, type=float, metavar=("HEIGHT", "TOL"), help="Height along the a×b normal (angstrom)")


def _output(parser):
    parser.add_argument("--out", "-o", type=Path, required=True, help="New file; .cif selects CIF, otherwise POSCAR")
    parser.add_argument("--format", choices=["poscar", "cif"])
    parser.add_argument("--cartesian", action="store_true", help="Write Cartesian coordinates to POSCAR")


def register(subs):
    view = subs.add_parser("view", help="Inspect a unit cell, its sites and a terminal projection")
    view.add_argument("input", type=Path)
    _selection(view)
    view.add_argument("--image", type=Path, help="New PNG, SVG or PDF of the structure")
    view.add_argument("--azimuth", type=float, default=-60)
    view.add_argument("--elevation", type=float, default=25)
    view.set_defaults(handler=view_structure)
    convert = subs.add_parser("convert", help="Convert structures between POSCAR, CONTCAR and CIF formats")
    convert.add_argument("input", type=Path)
    _output(convert)
    convert.set_defaults(handler=convert_structure)
    edit = subs.add_parser("edit", help="Select or edit sites, make a supercell or adjust the vacuum")
    edit.add_argument("input", type=Path)
    _output(edit)
    _selection(edit)
    operations = edit.add_mutually_exclusive_group(required=True)
    for name in ("fix", "unfix", "vacancy"):
        operations.add_argument("--" + name, action="store_true")
    operations.add_argument("--replace", metavar="ELEMENT")
    operations.add_argument("--add", nargs=4, metavar=("ELEMENT", "X", "Y", "Z"))
    operations.add_argument("--supercell", nargs=3, type=int, metavar=("NX", "NY", "NZ"))
    operations.add_argument("--fix-bottom", type=int, metavar="LAYERS")
    operations.add_argument("--vacuum", type=float, metavar="ANGSTROM_PER_SIDE")
    edit.add_argument("--all", action="store_true", help="Explicitly select every site")
    edit.add_argument("--layer-tolerance", type=float, default=.25, help="Grouping tolerance for bottom layers (angstrom)")
    edit.add_argument("--fractional", action="store_true", help="Interpret --add coordinates as fractional")
    edit.set_defaults(handler=edit_structure)
    measure = subs.add_parser("measure", help="Measure a distance, angle or signed dihedral between sites")
    measure.add_argument("input", type=Path)
    measure.add_argument("indices", nargs="+", type=int, help="2, 3 or 4 one-based site IDs, in bond order")
    measure.add_argument("--periodic", action="store_true", help="Use a shortest periodic image for each consecutive bond")
    measure.set_defaults(handler=measure_structure)
    terminal_postprocess.register(subs)


@contextmanager
def _new_file(destination):
    """Publish a complete file without replacing any existing file or symlink."""
    destination = destination.expanduser().absolute()
    if destination.exists() or destination.is_symlink():
        raise FileExistsError(f"Output already exists: {destination}")
    destination.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=destination.parent, prefix=".iface-export-", delete=False) as stream:
        temp = Path(stream.name)
    try:
        yield temp
        os.link(temp, destination)
    finally:
        temp.unlink(missing_ok=True)


def _normal(structure):
    import numpy as np
    a, b, c = structure.lattice.matrix
    vector = np.cross(a, b)
    return vector / np.linalg.norm(vector) * np.sign(c @ vector)


def _ids(values, count):
    if not values or min(values) < 1 or max(values) > count:
        raise ValueError(f"Site IDs must be between 1 and {count}")
    return [value - 1 for value in values]


def _symbol(name):
    from pymatgen.core import Element
    return Element(name).symbol


def _selected(s, args):
    import numpy as np
    keep = np.ones(len(s), dtype=bool)
    if args.indices:
        keep[:] = False
        keep[_ids(args.indices, len(s))] = True
    if args.element:
        symbol = _symbol(args.element)
        keep &= [site.specie.symbol == symbol for site in s]
    for axis, name in enumerate("xyz"):
        bounds = getattr(args, name)
        if bounds is not None:
            lo, hi = bounds
            if not all(map(math.isfinite, bounds)) or lo > hi:
                raise ValueError(f"Invalid --{name} bounds")
            keep &= (s.cart_coords[:, axis] >= lo) & (s.cart_coords[:, axis] <= hi)
    if args.layer is not None:
        h, tolerance = args.layer
        if not all(map(math.isfinite, args.layer)) or tolerance < 0:
            raise ValueError("Layer height and non-negative tolerance must be finite")
        keep &= np.abs(s.cart_coords @ _normal(s) - h) <= tolerance + 1e-9
    return np.flatnonzero(keep).tolist()


def _preview(s, ids):
    """Small fractional a/b projection; plus signs flag overlapping projected sites."""
    width, height = 32, 10
    canvas = [[" "] * width for _ in range(height)]
    legend = {}
    for i in ids:
        symbol = s[i].specie.symbol
        letter = legend.setdefault(symbol, "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789"[len(legend) % 62])
        a, b = s[i].frac_coords[:2] % 1
        row, col = height - 1 - min(int(b * height), height-1), min(int(a * width), width-1)
        canvas[row][col] = letter if canvas[row][col] == " " else "+"
    return {"plane": "fractional a/b; + = overlap", "legend": legend, "lines": ["".join(row) for row in canvas]}


def _image(s, ids, args):
    import numpy as np
    from matplotlib.figure import Figure
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    fmt = args.image.suffix.lower().lstrip(".")
    if fmt not in ("png", "pdf", "svg") or not all(map(math.isfinite, (args.azimuth, args.elevation))):
        raise ValueError("Use a PNG, PDF or SVG output and finite viewing angles")
    fig = Figure(figsize=(5.8, 4.8), layout="constrained")
    FigureCanvasAgg(fig)
    ax = fig.add_subplot(projection="3d")
    matrix = s.lattice.matrix
    corners = np.array(list(product((0,1), repeat=3)))
    for corner in corners:
        for dim in range(3):
            if corner[dim] == 0:
                end = corner.copy()
                end[dim] = 1
                ax.plot(*(np.array([corner, end]) @ matrix).T, color="#66717b", lw=.65)
    colors = ElementColorManager()
    for symbol in sorted({s[i].specie.symbol for i in ids}):
        points = s.cart_coords[[i for i in ids if s[i].specie.symbol == symbol]]
        ax.scatter(*points.T, color=colors.color(symbol), edgecolors="#41464b", linewidths=.35, s=32, label=symbol)
    extents = np.vstack((corners @ matrix, s.cart_coords[ids] if ids else np.empty((0,3))))
    ax.set_box_aspect(np.maximum(np.ptp(extents,axis=0), 1e-6))
    ax.set(xlabel="x (Å)", ylabel="y (Å)", zlabel="z (Å)")
    ax.view_init(elev=args.elevation, azim=args.azimuth)
    if ids:
        ax.legend()
    with _new_file(args.image) as tmp:
        fig.savefig(tmp, format=fmt, dpi=225)


def view_structure(args):
    s, source = _input(args.input)
    ids = _selected(s, args)
    sites = []
    for i in ids:
        site = s[i]
        flags = site.properties.get("selective_dynamics", [True]*3)
        sites.append({"id": i+1, "element": site.specie.symbol, "fractional": site.frac_coords.tolist(),
                      "cartesian_angstrom": site.coords.tolist(), "movable_axes": [bool(v) for v in flags]})
    result = {"source": source, "formula": s.composition.formula, "atom_count": len(s), "selected_count": len(ids),
              "cell_angstrom": s.lattice.matrix.tolist(), "volume_angstrom3": float(s.volume),
              "preview": _preview(s, ids), "sites": sites}
    if args.image:
        _image(s, ids, args)
        result["image"] = str(args.image.expanduser().absolute())
    return result


def _export(s, args):
    from pymatgen.io.cif import CifWriter
    from pymatgen.io.vasp import Poscar
    fmt = args.format or ("cif" if args.out.suffix.lower() == ".cif" else "poscar")
    warnings = []
    if fmt == "cif":
        if args.cartesian:
            raise ValueError("--cartesian is a POSCAR output option")
        if "selective_dynamics" in s.site_properties:
            warnings.append("CIF does not encode VASP selective-dynamics flags.")
        data = str(CifWriter(s))
    else:
        flags = s.site_properties.get("selective_dynamics")
        data = Poscar(s, selective_dynamics=flags).get_str(direct=not args.cartesian)
    with _new_file(args.out) as tmp:
        tmp.write_text(data, encoding="utf-8", newline="\n")
    return {"output": str(args.out.expanduser().absolute()), "format": fmt, "atom_count": len(s), "warnings": warnings}


def convert_structure(args):
    s, _ = _input(args.input)
    return _export(s, args)


def _fix(s, ids, movable):
    flags = s.site_properties.get("selective_dynamics", [[True]*3 for _ in s])
    for i in ids:
        flags[i] = [movable]*3
    s.add_site_property("selective_dynamics", flags)


def _adjust_vacuum(s, padding):
    from pymatgen.core import Structure
    import numpy as np
    if not math.isfinite(padding) or padding < 0:
        raise ValueError("Vacuum per side must be finite and non-negative")
    normal = _normal(s)
    z = s.cart_coords @ normal
    h = np.ptp(z) + 2*padding
    if h < 1e-6:
        raise ValueError("New cell has zero height; choose positive vacuum")
    lattice = s.lattice.matrix.copy()
    lattice[2] += (h - lattice[2] @ normal) * normal
    return Structure(lattice, s.species, s.cart_coords + (padding - min(z)) * normal,
                     coords_are_cartesian=True, site_properties=s.site_properties)


def edit_structure(args):
    import numpy as np
    s, _ = _input(args.input)
    selected_operation = bool(args.fix or args.unfix or args.replace or args.vacancy)
    filters = any(getattr(args,key) is not None for key in ("indices","element","x","y","z","layer"))
    if selected_operation and not (filters or args.all):
        raise ValueError("Select sites using --indices, --element, coordinate bounds, --layer or --all")
    if (args.all and filters) or (not selected_operation and (args.all or filters)):
        raise ValueError("Use site filters only for fix, unfix, replace or vacancy; --all is exclusive")
    if args.fractional and not args.add:
        raise ValueError("--fractional applies only to --add")
    if selected_operation:
        ids = _selected(s, args)
        if not ids:
            raise ValueError("Selection contains no sites")
        if args.vacancy:
            if len(ids) == len(s):
                raise ValueError("Cannot delete all atoms")
            s.remove_sites(ids)
        elif args.replace:
            symbol = _symbol(args.replace)
            for i in ids:
                s.replace(i, symbol, properties=dict(s[i].properties))
        else:
            _fix(s, ids, args.unfix)
    elif args.supercell:
        if min(args.supercell) < 1 or len(s)*math.prod(args.supercell) > 1000:
            raise ValueError("Use positive multipliers and at most 1000 atoms")
        s.make_supercell(args.supercell)
    elif args.fix_bottom is not None:
        if args.fix_bottom < 1 or not math.isfinite(args.layer_tolerance) or args.layer_tolerance < 0:
            raise ValueError("Bottom layer count must be positive and tolerance finite and non-negative")
        z = s.cart_coords @ _normal(s)
        levels = []
        for h in sorted(z):
            if not levels or h - levels[-1] > args.layer_tolerance + 1e-9:
                levels.append(h)
        if args.fix_bottom > len(levels):
            raise ValueError(f"Only {len(levels)} layers found")
        ids = np.flatnonzero(z <= levels[args.fix_bottom-1] + args.layer_tolerance + 1e-9)
        _fix(s, ids, False)
    elif args.vacuum is not None:
        s = _adjust_vacuum(s, args.vacuum)
    elif args.add:
        symbol, *values = args.add
        coords = [float(x) for x in values]
        if not all(map(math.isfinite,coords)):
            raise ValueError("Atom coordinates must be finite")
        props = {"selective_dynamics":[True]*3} if "selective_dynamics" in s.site_properties else {}
        s.append(_symbol(symbol), coords, coords_are_cartesian=not args.fractional,
                 validate_proximity=True, properties=props)
    if (args.fix or args.unfix or args.fix_bottom is not None) and (
            args.format == "cif" or not args.format and args.out.suffix.lower() == ".cif"):
        raise ValueError("Use POSCAR output to preserve selective-dynamics edits")
    return _export(s, args)


def measure_structure(args):
    import numpy as np
    s, _ = _input(args.input)
    ids = _ids(args.indices, len(s))
    if len(ids) not in (2,3,4) or len(set(ids)) != len(ids):
        raise ValueError("Give 2, 3 or 4 distinct site IDs in bond order")
    vectors = []
    for a,b in zip(ids, ids[1:]):
        image = s.lattice.get_distance_and_image(s[a].frac_coords,s[b].frac_coords)[1] if args.periodic else 0
        vector = s.lattice.get_cartesian_coords(s[b].frac_coords + image - s[a].frac_coords)
        if np.linalg.norm(vector) < 1e-10:
            raise ValueError("Coincident sites make this measurement undefined")
        vectors.append(vector)
    if len(vectors) == 1:
        name, unit, value = "distance", "angstrom", np.linalg.norm(vectors[0])
    elif len(vectors) == 2:
        a,b = vectors
        value = np.degrees(np.arctan2(np.linalg.norm(np.cross(a,b)), -np.dot(a,b)))
        name, unit = "angle", "degree"
    else:
        a,b,c = vectors
        n1,n2 = np.cross(a,b), np.cross(b,c)
        if min(np.linalg.norm(n1), np.linalg.norm(n2)) < 1e-12:
            raise ValueError("Collinear sites make the dihedral undefined")
        value = np.degrees(np.arctan2(np.dot(np.cross(n1,n2), b/np.linalg.norm(b)), np.dot(n1,n2)))
        name, unit = "dihedral", "degree"
    return {"measurement":name, "sites":args.indices, "periodic":args.periodic, "unit":unit, "value":float(value)}
