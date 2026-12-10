"""Build one VASP input directory on the compute host without desktop dependencies."""

import json
import math
import os
import re
import shlex
import tempfile
from pathlib import Path

from app.core.incar_presets import MAGNETIC_MOMENTS, PRESET_LABELS, get_incar_preset
from app.core.input_generators import write_incar, write_kpoints
from app.core.potcar_manager import PotcarManager
from app.core.task_bundle import sha256_file
from app.core.task_preflight import parse_potcar_elements


MANIFEST = "iface-inputs.json"
BASE_FILES = {"POSCAR", "INCAR", "KPOINTS", "Svasp.sh"}
PRESET_NOTES = {
    "bader": "Run the external Bader analysis after VASP.",
    "cohp": "Check basis, band count and LOBSTER inputs for subsequent COHP analysis.",
    "neb": "Use --set IMAGES=N and supply all image directories and a compatible NEB executable.",
    "vaspsol": "This preset requires a VASPsol-enabled executable.",
}


def register(subparsers):
    parser = subparsers.add_parser("prepare", help="Prepare one VASP input directory")
    parser.add_argument("poscar", type=Path, help="VASP 5/6 POSCAR or CONTCAR with element names")
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--preset", choices=sorted(PRESET_LABELS), default="bulk_relax")
    parser.add_argument("--mesh", type=int, nargs=3, metavar=("NX", "NY", "NZ"),
                        help="Gamma mesh (default 5 5 5; surface_interface_relax uses 5 5 1)")
    parser.add_argument("--set", action="append", dest="settings", default=[], metavar="TAG=VALUE",
                        help="Override an INCAR tag; repeat for additional tags")
    parser.add_argument("--potcar-root", type=Path, help="Local licensed PAW library (default: IFACE_POTCAR_ROOT)")
    parser.add_argument("--potentials", nargs="+", metavar="DATASET",
                        help="Exact potential names in POSCAR group order, e.g. Al Fe_pv")
    parser.add_argument("--launcher", choices=("local", "slurm"), default="local")
    launch = parser.add_mutually_exclusive_group()
    launch.add_argument("--vasp-command", help="Quoted executable and arguments; e.g. 'mpirun -np 4 vasp_std'")
    launch.add_argument("--script", type=Path, help="Single-job sh/bash script (Slurm default: IFACE_SLURM_SCRIPT)")
    parser.set_defaults(handler=prepare)


def validate_poscar(path):
    """Read species/count groups without reordering sites or altering selective flags."""
    lines = Path(path).read_text(encoding="utf-8-sig").splitlines()
    if len(lines) < 8:
        raise ValueError("Incomplete POSCAR header")
    try:
        scales = [float(x) for x in lines[1].split("!", 1)[0].split()]
        if (len(scales) not in (1, 3) or any(not math.isfinite(s) or s == 0 for s in scales)
                or (len(scales) == 3 and min(scales) < 0)):
            raise ValueError
        a, b, c = [[float(x) for x in line.split()[:3]] for line in lines[2:5]]
        volume = sum(a[i] * (b[(i + 1) % 3] * c[(i + 2) % 3] -
                             b[(i + 2) % 3] * c[(i + 1) % 3]) for i in range(3))
        if not math.isfinite(volume) or volume == 0:
            raise ValueError
    except (IndexError, ValueError):
        raise ValueError("Invalid POSCAR scale or singular lattice") from None

    elements = lines[5].split("!", 1)[0].split()
    if not elements or any(not re.fullmatch(r"[A-Z][a-z]?", e) for e in elements):
        raise ValueError("POSCAR needs VASP 5/6 element symbols in the species line")
    counts = [int(x) for x in lines[6].split("!", 1)[0].split()]
    if len(counts) != len(elements) or min(counts) <= 0 or sum(counts) > 1000:
        raise ValueError("POSCAR needs positive per-species counts and at most 1000 atoms")
    selective = lines[7].strip().lower().startswith("s")
    mode = 8 if selective else 7
    if len(lines) <= mode or not lines[mode].strip().lower().startswith(("d", "c", "k")):
        raise ValueError("Missing Direct/Cartesian coordinate mode")
    sites = lines[mode + 1:mode + 1 + sum(counts)]
    if len(sites) != sum(counts):
        raise ValueError("POSCAR contains fewer sites than specified by its counts")
    for number, line in enumerate(sites, 1):
        fields = line.split()
        try:
            valid = len(fields) >= 3 and all(math.isfinite(float(x)) for x in fields[:3])
        except ValueError:
            valid = False
        if not valid:
            raise ValueError(f"Invalid coordinates at POSCAR site {number}")
        if selective and (len(fields) < 6 or any(x.upper() not in ("T", "F") for x in fields[3:6])):
            raise ValueError(f"Invalid selective-dynamics flags at POSCAR site {number}")
    return elements, counts


def _launch_script(args, script_path, incar):
    if script_path:
        lines = script_path.expanduser().read_text(encoding="utf-8-sig").splitlines()
        if not lines or not re.match(r"^#!.*(?:/|\s)(?:bash|sh)(?:\s|$)", lines[0]):
            raise ValueError("--script needs a single-job sh/bash script with a shebang")
        header = 1
        while header < len(lines) and (not lines[header].strip() or lines[header].lstrip().startswith("#")):
            header += 1
        slurm = any(line.startswith("#SBATCH") for line in lines[:header])
        if slurm != (args.launcher == "slurm"):
            raise ValueError("Choose --launcher slurm for a #SBATCH script, local for a direct shell script")
        if header == len(lines):
            raise ValueError("--script contains no launch commands")
        prefix, body = lines[:header], lines[header:]
    else:
        prefix = ["#!/bin/bash"]
        if args.launcher == "slurm":
            prefix += ["#SBATCH --job-name=iface", "#SBATCH --ntasks=1", "#SBATCH --output=slurm-%j.out"]
        command = args.vasp_command
        if command is None:
            command = "srun vasp_std" if args.launcher == "slurm" else "vasp_std"
        argv = shlex.split(command)
        if not argv or not argv[0] or any(c in command for c in ("\n", "\r", "\0")):
            raise ValueError("--vasp-command needs one executable and its arguments")
        body = ["exec " + shlex.join(argv)]
    cwd = ('cd -- "${SLURM_SUBMIT_DIR:?submit from the prepared directory}" || exit 2'
           if args.launcher == "slurm" else 'cd -- "$(dirname -- "$0")" || exit 2')
    required = "POSCAR INCAR KPOINTS POTCAR" + (" CHGCAR" if incar.get("ICHARG") in ("1", "11") else "")
    checks = [cwd, f"for file in {required}; do",
              '  [ -s "$file" ] || { echo "Missing input: $file" >&2; exit 2; }', "done"]
    if args.preset == "neb":
        if "IMAGES" in incar:
            checks += ["i=0", f'while [ "$i" -le {int(incar["IMAGES"]) + 1} ]; do',
                       '  image=$(printf "%02d/POSCAR" "$i")',
                       '  [ -s "$image" ] || { echo "Missing image: $image" >&2; exit 2; }',
                       '  i=$((i + 1))', "done"]
        else:
            checks += ['echo "Generate the NEB inputs with --set IMAGES=N" >&2', "exit 2"]
    return "\n".join(prefix + checks + body) + "\n"


def verify_prepared(directory):
    root = Path(directory)
    manifest_path = root / MANIFEST
    if manifest_path.is_symlink() or not manifest_path.is_file():
        raise ValueError(f"Missing regular input manifest in {root}")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if not isinstance(manifest, dict) or manifest.get("schema") != 1:
        raise ValueError("Unsupported iface input manifest")
    files = manifest.get("files")
    if not isinstance(files, dict) or set(files) not in (BASE_FILES, BASE_FILES | {"POTCAR"}):
        raise ValueError("Invalid file list in iface input manifest")
    if manifest.get("launcher") not in ("local", "slurm") or manifest.get("preset") not in PRESET_LABELS:
        raise ValueError("Invalid launcher or preset in iface input manifest")
    for name, digest in files.items():
        path = root / name
        if path.is_symlink() or not path.is_file() or sha256_file(path) != digest:
            raise ValueError(f"Prepared input missing or modified: {name}")
    return manifest


def _assemble_potcar(destination, library, elements, variants):
    manager = PotcarManager(library)
    if not manager.root or not manager.root.is_dir():
        raise ValueError(f"POTCAR library directory does not exist: {library}")
    if variants and len(variants) != len(elements):
        raise ValueError("--potentials needs one dataset per POSCAR species group")
    datasets = []
    with destination.open("wb") as target:
        for index, element in enumerate(elements):
            if variants:
                variant = variants[index]
                if not re.fullmatch(re.escape(element) + r"(?:_[A-Za-z0-9_+.-]+)?", variant):
                    raise ValueError(f"Invalid potential name {variant!r} for {element}")
                candidates = (manager.root / variant / "POTCAR", manager.root / f"POTCAR_{variant}",
                              manager.root / f"{variant}.POTCAR")
                path = next((p for p in candidates if p.is_file()), None)
            else:
                path = manager.find_for_element(element)
            if path is None:
                raise ValueError(f"Missing POTCAR dataset for {variants[index] if variants else element}")
            if parse_potcar_elements(path) != [element]:
                raise ValueError(f"POTCAR element does not match POSCAR group {index + 1} ({element}): {path.name}")
            raw = path.read_bytes()
            target.write(raw)
            if not raw.endswith(b"\n"):
                target.write(b"\n")
            datasets.append(path.relative_to(manager.root).as_posix())
    return datasets


def _incar_overrides(settings):
    overrides = {}
    for setting in settings:
        key, sep, raw_value = setting.partition("=")
        key, value = key.strip().upper(), raw_value.strip()
        if (not sep or not re.fullmatch(r"[A-Z][A-Z0-9_]*", key) or not value
                or any(c in setting for c in "\r\n\0;#!") or "=" in value or not value.isprintable()):
            raise ValueError("--set needs one TAG=VALUE with no embedded assignment, new line or comment")
        if key in overrides:
            raise ValueError(f"--set specifies {key} more than once")
        overrides[key] = value
    return overrides


def prepare(args):
    source = args.poscar.expanduser()
    out = args.out.expanduser().absolute()
    mesh = args.mesh or ([5, 5, 1] if args.preset == "surface_interface_relax" else [5, 5, 5])
    if min(mesh) < 1:
        raise ValueError("All --mesh dimensions must be positive")
    potcar_root = args.potcar_root or os.environ.get("IFACE_POTCAR_ROOT", "").strip()
    if args.potentials and not potcar_root:
        raise ValueError("--potentials requires --potcar-root")
    script_path = args.script
    site_script = os.environ.get("IFACE_SLURM_SCRIPT", "").strip()
    if args.launcher == "slurm" and not script_path and args.vasp_command is None and site_script:
        script_path = Path(site_script)
    overrides = _incar_overrides(args.settings)
    if out.is_symlink() or (out.exists() and not out.is_dir()):
        raise ValueError(f"Choose a new output directory: {out}")
    reused = out.is_dir() and any(out.iterdir())
    if reused and not (out / MANIFEST).is_file():
        raise ValueError(f"Refusing to write into an existing calculation or unrelated directory: {out}")
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".iface-prepare-", dir=out.parent) as tmp:
        stage = Path(tmp) / "inputs"
        stage.mkdir(mode=0o700)
        (stage / "POSCAR").write_text(source.read_text(encoding="utf-8-sig"), encoding="utf-8", newline="\n")
        elements, counts = validate_poscar(stage / "POSCAR")
        incar = get_incar_preset(args.preset)
        incar["MAGMOM"] = " ".join(f"{n}*{MAGNETIC_MOMENTS.get(e, 1):g}" for e, n in zip(elements, counts))
        incar.update(overrides)
        if incar.get("ISPIN") == "1" and "MAGMOM" not in overrides:
            incar.pop("MAGMOM", None)
        if int(incar["ISMEAR"]) in (-4, -5, -14, -15) and math.prod(mesh) < 4:
            raise ValueError("Tetrahedron integration needs at least four k-points; check --mesh and ISMEAR")
        if args.preset == "neb" and "IMAGES" in incar and int(incar["IMAGES"]) < 1:
            raise ValueError("NEB needs a positive integer for IMAGES")
        write_incar(stage / "INCAR", incar)
        write_kpoints(stage / "KPOINTS", mesh)
        # Desktop writers use native line endings on Windows; every published input is Linux-ready.
        for name in ("INCAR", "KPOINTS"):
            path = stage / name
            path.write_bytes(path.read_bytes().replace(b"\r\n", b"\n"))
        names = set(BASE_FILES)
        datasets = []
        if potcar_root:
            datasets = _assemble_potcar(stage / "POTCAR", potcar_root, elements, args.potentials)
            names.add("POTCAR")
        (stage / "Svasp.sh").write_text(_launch_script(args, script_path, incar), encoding="utf-8", newline="\n")
        (stage / "Svasp.sh").chmod(0o700)
        manifest = {"schema": 1, "preset": args.preset, "launcher": args.launcher, "mesh": list(mesh),
                    "elements": elements, "counts": counts, "potentials": datasets, "incar_overrides": overrides,
                    "files": {n: sha256_file(stage / n) for n in sorted(names)}}
        (stage / MANIFEST).write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8", newline="\n")
        if not reused:
            try:
                os.rename(stage, out)
            except OSError:
                if not out.is_dir() or out.is_symlink() or not (out / MANIFEST).is_file():
                    raise
                reused = True  # A concurrent prepare may already have published identical inputs.
        if reused and (out.is_symlink() or verify_prepared(out) != manifest):
            raise ValueError(f"Output has different inputs or settings. Choose another --out: {out}")
    warnings = [PRESET_NOTES[args.preset]] if args.preset in PRESET_NOTES else []
    if incar.get("ICHARG") in ("1", "11"):
        warnings.append("Supply a compatible converged CHGCAR before running this ICHARG setting.")
    if "POTCAR" not in names:
        warnings.append("Supply a local licensed POTCAR in POSCAR element order before running VASP.")
    return {"directory": str(out), "reused": reused, "preset": args.preset, "launcher": args.launcher,
            "atom_count": sum(counts), "elements": elements, "mesh": list(mesh),
            "potcar_included": "POTCAR" in names, "warnings": warnings}
