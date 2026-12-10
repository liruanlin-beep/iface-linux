"""Validate and dispatch the closed set of operations available to the cluster AI."""

import os
import re
from pathlib import Path, PurePosixPath
from types import SimpleNamespace

from app import cluster_models, cluster_prepare, cluster_slurm, cluster_summary, terminal_jobs
from app.cluster_resources import MAX_CORES
from app.core.incar_presets import MAGNETIC_MOMENTS, get_incar_preset


# Required fields, optional fields. This is also the API-facing operation vocabulary.
FIELDS = {
    "slab": ("source out", "miller layers vacuum termination"),
    "interface": ("substrate film out", "substrate_miller film_miller substrate_layers film_layers gap max_strain max_area max_atoms limit"),
    "prepare": ("source out", "preset mesh incar"),
    "check": ("directory", ""), "summary": ("directory", ""), "submit": ("directory", "cores"),
    "status": ("directory", ""), "progress": ("directory", ""), "describe": ("directory", ""),
}
PRESETS = ("bulk_relax", "surface_interface_relax", "static", "pdos", "charge_difference", "molecular_dynamics")
TAGS = {
    "ENCUT": (1, 2000, False), "ISMEAR": (-5, 2, True), "SIGMA": (0.001, 2, False),
    "EDIFF": (1e-13, 0.1, False), "EDIFFG": (-10, 1, False), "NSW": (0, 5000, True),
    "NELM": (1, 400, True), "ISIF": (0, 8, True), "IBRION": (-1, 3, True),
}


def number(value, low, high, integer=False):
    if type(value) not in ((int,) if integer else (int, float)) or not low <= value <= high:
        raise ValueError(f"Expected {'an integer' if integer else 'a number'} in [{low}, {high}], got {value!r}")
    return value


def relative(root, value, allow_root=False):
    if (not isinstance(value, str) or not value.strip() or len(value) > 1024 or not value.isprintable()
            or any(c in value for c in ("\\", ":", "\0"))):
        raise ValueError("Use a relative path inside --workspace")
    parts = PurePosixPath(value)
    if parts.is_absolute() or any(p.startswith((".", "~")) for p in parts.parts) or (not parts.parts and not allow_root):
        raise ValueError(f"Path must be inside the workspace and cannot use hidden or parent directories: {value!r}")
    current = root
    for part in parts.parts:
        current = current / part
        if current.is_symlink():
            raise ValueError(f"Workspace path contains a symbolic link: {value!r}")
    if not current.resolve().is_relative_to(root):
        raise ValueError(f"Path leaves the workspace: {value!r}")
    return current


def _miller(values):
    if not isinstance(values, list) or len(values) != 3 or not any(values):
        raise ValueError("Miller indices need three integers and cannot all be zero")
    return [number(x, -8, 8, True) for x in values]


def _mesh(values):
    if not isinstance(values, list) or len(values) != 3:
        raise ValueError("mesh needs three positive integers")
    return [number(x, 1, 64, True) for x in values]


def _settings(values):
    if not isinstance(values, dict) or set(values) - TAGS.keys():
        raise ValueError("Unsupported INCAR settings; permitted numeric tags: " + ", ".join(TAGS))
    return [f"{key}={number(value, *TAGS[key])}" for key, value in values.items()]


def _source(root, value, cif=False):
    path = relative(root, value)
    if cif and path.name.upper() not in ("POSCAR", "CONTCAR") and path.suffix.lower() not in (".vasp", ".poscar", ".contcar", ".cif"):
        raise ValueError("Modelling input must be identified as POSCAR, CONTCAR, .vasp or .cif")
    if path.exists() and (not path.is_file() or path.stat().st_size > 32 * 1024 * 1024):
        raise ValueError("Expected a regular structure input (up to 32 MiB)")
    return path


def arguments(root, step):
    if not isinstance(step, dict) or not isinstance(step.get("op"), str) or step["op"] not in FIELDS:
        raise ValueError("Unknown AI operation")
    op = step["op"]
    required, optional = (set(s.split()) for s in FIELDS[op])
    if required - step.keys() or step.keys() - (required | optional | {"op"}):
        raise ValueError(f"Missing or unrecognized fields for {op}")
    if "directory" in required:
        cores = number(step["cores"], 1, MAX_CORES, True) if "cores" in step else None
        directory = relative(root, step["directory"], op in ("summary", "status", "progress", "describe"))
        return SimpleNamespace(directory=directory, csv=None, execute=True, cores=cores, history=5)
    output = relative(root, step["out"])
    if op == "slab":
        return SimpleNamespace(structure=_source(root, step["source"], True), output=output,
                               miller=_miller(step.get("miller", [0, 0, 1])), layers=number(step.get("layers", 6), 1, 80, True),
                               vacuum=number(step.get("vacuum", 15), 0.1, 150), termination=number(step.get("termination", 0), 0, 100, True))
    if op == "interface":
        gap = step.get("gap", [2.5])
        if not isinstance(gap, list) or not 1 <= len(gap) <= 12:
            raise ValueError("gap needs 1–12 numeric distances")
        return SimpleNamespace(substrate=_source(root, step["substrate"], True), film=_source(root, step["film"], True), output=output,
                               substrate_miller=_miller(step.get("substrate_miller", [1, 0, 0])),
                               film_miller=_miller(step.get("film_miller", [1, 0, 0])),
                               substrate_layers=number(step.get("substrate_layers", 6), 1, 80, True),
                               film_layers=number(step.get("film_layers", 6), 1, 80, True),
                               gap=[number(x, 0.5, 10) for x in gap], max_strain=number(step.get("max_strain", 0.05), 0, 0.2),
                               max_area=number(step.get("max_area", 500), 1, 1000), max_atoms=number(step.get("max_atoms", 1000), 1, 1000, True),
                               limit=number(step.get("limit", 24), 1, 100, True))
    preset = step.get("preset", "bulk_relax")
    if preset not in PRESETS:
        raise ValueError("Unsupported AI prepare preset")
    return SimpleNamespace(poscar=_source(root, step["source"]), out=output, preset=preset,
                           mesh=_mesh(step["mesh"]) if "mesh" in step else None, settings=_settings(step.get("incar", {})),
                           launcher="slurm", script=None, vasp_command=None, potcar_root=None, potentials=None)


def validate_plan(root, plan):
    if (not isinstance(plan, dict) or set(plan) != {"version", "advice", "steps"}
            or type(plan["version"]) is not int or plan["version"] != 1):
        raise ValueError("Expected a version 1 plan with exactly version, advice, and steps")
    if not isinstance(plan["advice"], str) or len(plan["advice"]) > 16000:
        raise ValueError("Invalid advice text")
    if not isinstance(plan["steps"], list) or len(plan["steps"]) > 12:
        raise ValueError("An AI plan may contain up to 12 operations")
    if not plan["advice"].strip() and not plan["steps"]:
        raise ValueError("Empty AI response; retry with a more specific question")
    for step in plan["steps"]:
        arguments(root, step)


def _inspect_directory(root, directory, recursive):
    if not directory.is_dir():
        raise ValueError(f"Calculation directory not found: {directory}")

    def regular_inputs(folder, names):
        for name in names:
            item = folder / name
            if item.is_symlink() or (item.exists() and (not item.is_file() or not item.resolve().is_relative_to(root))):
                raise ValueError(f"Calculation input is a link or special file: {item.name}")

    if recursive:
        for path, dirs, files in os.walk(directory, followlinks=False):
            dirs[:] = [d for d in dirs if not d.startswith(".") and d not in cluster_summary._IGNORED_DIRS]
            regular_inputs(Path(path), set(files) & {"POSCAR", "CONTCAR", "OSZICAR", "OUTCAR", "vasp.out"})
        return
    regular_inputs(directory, cluster_prepare.BASE_FILES | {cluster_prepare.MANIFEST, "POTCAR", "CHGCAR"})
    for image in directory.iterdir():
        if image.name.isdecimal():
            if image.is_symlink():
                raise ValueError(f"NEB image directory is a symbolic link: {image.name}")
            if image.is_dir():
                regular_inputs(image, ("POSCAR",))


def _trusted_script(directory):
    manifest = cluster_prepare.verify_prepared(directory)
    if (manifest["launcher"] != "slurm" or manifest["preset"] not in PRESETS or "POTCAR" not in manifest["files"]):
        raise ValueError("AI submission needs an iface-prepared Slurm calculation with checksummed POTCAR")
    allowed = set(manifest["files"]) | {cluster_prepare.MANIFEST, "CHGCAR", ".iface-slurm.json"}
    for item in directory.iterdir():
        if item.name not in allowed or item.is_symlink() or not item.is_file() or item.stat().st_nlink != 1:
            raise ValueError(f"AI submission requires a clean prepared job; unexpected or shared file: {item.name}")
    elements, counts = cluster_prepare.validate_poscar(directory / "POSCAR")
    params = get_incar_preset(manifest["preset"])
    params["MAGMOM"] = " ".join(f"{n}*{MAGNETIC_MOMENTS.get(e, 1):g}" for e, n in zip(elements, counts))
    overrides = manifest.get("incar_overrides", {})
    if not isinstance(overrides, dict) or set(overrides) - TAGS.keys():
        raise ValueError("Prepared INCAR contains tags outside the AI execution schema")
    for key, raw in overrides.items():
        if not isinstance(raw, str) or not re.fullmatch(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[Ee][+-]?\d+)?", raw):
            raise ValueError(f"Invalid numeric INCAR value for {key}")
        typed = int(raw) if TAGS[key][2] else float(raw)
        number(typed, *TAGS[key])
        params[key] = raw
    incar = "".join(f"{key} = {value}\n" for key, value in params.items())
    if (directory / "INCAR").read_bytes() != incar.encode():
        raise ValueError("The INCAR does not match the approved preset and numeric settings")
    mesh = _mesh(manifest.get("mesh"))
    kpoints = f"Automatic mesh\n0\nGamma\n{' '.join(map(str, mesh))}\n0 0 0\n"
    if (directory / "KPOINTS").read_bytes() != kpoints.encode():
        raise ValueError("The KPOINTS file does not match the approved mesh")
    site = os.environ.get("IFACE_SLURM_SCRIPT", "").strip()
    args = SimpleNamespace(launcher="slurm", preset=manifest["preset"], vasp_command=None)
    trusted = cluster_prepare._launch_script(args, Path(site) if site else None, params)
    if (directory / "Svasp.sh").read_bytes() != trusted.encode("utf-8"):
        raise ValueError("Prepared script differs from the current trusted site/default Slurm script")
    return trusted


def _observation_directory(root, path):
    directory = relative(root, path, allow_root=True)
    if not directory.is_dir():
        raise ValueError(f"Calculation directory not found: {path}")
    for name in ("POSCAR", "CONTCAR", "INCAR", "OUTCAR", "OSZICAR", "vasp.out", terminal_jobs.RECEIPT):
        item = directory / name
        if item.is_symlink() or (item.exists() and not item.is_file()):
            raise ValueError(f"Expected a regular calculation file: {name}")
    receipt = directory / terminal_jobs.RECEIPT
    if receipt.is_file() and receipt.stat().st_size > 65536:
        raise ValueError("Submission receipt exceeds 64 KiB")
    return directory


def job_observations(root, path):
    """Share selected measurements for one job, without raw files, paths or account information."""
    directory = _observation_directory(root, path)
    names = {p.name for p in directory.iterdir()}
    if not ({"POSCAR", "CONTCAR", "OUTCAR", "OSZICAR", "vasp.out", terminal_jobs.RECEIPT} & names):
        raise ValueError("The selected directory has no structure, VASP output or Slurm receipt")
    row = cluster_summary._summarize_directory(directory, ".", names)
    fields = ("formula", "atom_count", "area_ab_angstrom2", "structure_source", "status", "energy_stage",
              "toten_ev", "toten_ev_per_atom", "sigma0_ev", "sigma0_ev_per_atom", "sigma0_source",
              "ionic_step", "electronic_step", "electronic_ediff_reached", "timing_footer", "max_force_ev_a")
    state = terminal_jobs.status(SimpleNamespace(directory=directory))
    scheduler = {"job_id": state["job_id"], "verified": state["verified"],
                 "state": state["state"] if state["verified"] or not state["job_id"] else "UNKNOWN"}
    if state["verified"]:
        for field in ("requested_cpus", "mpi_tasks", "cpus_per_task"):
            if field in state:
                scheduler[field] = state[field]
        reason = (state.get("reason") or "").split(",")[0]
        if reason != "None" and re.fullmatch(r"[A-Za-z0-9_]+", reason):
            scheduler["reason"] = reason
    return {"vasp": {key: row[key] for key in fields}, "slurm": scheduler}


def run_step(root, step):
    args = arguments(root, step)  # Recheck after any earlier writes.
    op = step["op"]
    if op in ("summary", "check", "submit"):
        _inspect_directory(root, args.directory, op == "summary")
    if op == "submit":
        return cluster_slurm.submit_slurm(args, script_text=_trusted_script(args.directory))
    if op == "describe":
        return job_observations(root, step["directory"])
    if op in ("status", "progress"):
        _observation_directory(root, step["directory"])
        return terminal_jobs.status(args) if op == "status" else terminal_jobs.progress(args)
    handlers = {"prepare": cluster_prepare.prepare, "slab": cluster_models.build_slab,
                "interface": cluster_models.build_interfaces, "check": cluster_slurm.check_inputs,
                "summary": cluster_summary.run_summary}
    return handlers[op](args.directory if op == "check" else args)
