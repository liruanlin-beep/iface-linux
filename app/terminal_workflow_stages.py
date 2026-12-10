"""Prepare and verify the scientific artifacts passed between terminal workflow stages."""

import os
from pathlib import Path
import re
import shutil
import tempfile
from dataclasses import asdict
from types import SimpleNamespace

from app import cluster_prepare, cluster_slurm
from app.core.incar_presets import MAGNETIC_MOMENTS
from app.core.task_bundle import sha256_file
from app.core.vasp_progress import ELECTRONIC_RE, _read_recent_text, parse_incar_limits, parse_vasp_progress_directory


def attempt_dir(root, task):
    return root / "jobs" / task["case"] / task["stage"] / f"attempt-{task['attempt']:03d}"


def wrapped_script(site):
    """Preserve Slurm header and capture the local script's exit even if it uses exec."""
    text = Path(site).read_text(encoding="utf-8-sig") if site else "#!/bin/bash\n#SBATCH --ntasks=1\nexec srun vasp_std\n"
    lines = text.splitlines()
    split = next((i for i, line in enumerate(lines) if line.strip() and not line.lstrip().startswith("#")), len(lines))
    if not lines or not lines[0].startswith("#!") or not any(re.match(r"^#SBATCH\s", s) for s in lines[:split]) or split == len(lines):
        raise ValueError("Workflow needs a single-job Slurm shell script containing #SBATCH and a VASP command")
    return "\n".join(lines[:split] + ["iface_flags=$-", "set +e", "(", 'case "$iface_flags" in *e*) set -e;; esac'] + lines[split:] + [
        ")", "iface_rc=$?", 'iface_tmp="$SLURM_SUBMIT_DIR/.iface-workflow-exit.$$"',
        'printf "%s %s\\n" "$SLURM_JOB_ID" "$iface_rc" > "$iface_tmp" && '
        'mv -- "$iface_tmp" "$SLURM_SUBMIT_DIR/.iface-workflow-exit"',
        'exit "$iface_rc"', "",
    ])


def select_sites(source, selected):
    """Filter the final POSCAR's site lines in order, retaining lattice, mode and flags."""
    elements, counts = cluster_prepare.validate_poscar(source)
    lines = source.read_text(encoding="utf-8-sig").splitlines()
    offset = 9 if lines[7].strip().lower().startswith("s") else 8
    kept_elements, kept_counts, sites = [], [], []
    current = 0
    for el, n in zip(elements, counts):
        keep = [lines[offset + i] for i in range(current, current + n) if i + 1 in selected]
        if keep:
            kept_elements.append(el)
            kept_counts.append(str(len(keep)))
            sites.extend(keep)
        current += n
    return "\n".join(lines[:5] + [" ".join(kept_elements), " ".join(kept_counts)] + lines[7:offset] + sites) + "\n"


def _from_parent(root, state, task, stage, filename):
    parent = state["tasks"][f"{task['case']}.{stage}"]
    path = attempt_dir(root, parent) / filename
    if sha256_file(path) != parent["outputs"].get(filename):
        raise ValueError(f"Parent output changed after verification: {path}")
    return path


def _copy_verified(source, destination):
    if destination.exists():
        if sha256_file(source) != sha256_file(destination):
            raise ValueError(f"Existing restart file differs from its parent: {destination}")
        return
    with tempfile.TemporaryDirectory(dir=destination.parent) as d:
        tmp = Path(d) / "copy"
        shutil.copyfile(source, tmp)
        if sha256_file(tmp) != sha256_file(source):
            raise ValueError("Parent output changed during copy")
        os.replace(tmp, destination)


def materialize(root, state, task):
    stage, case = task["stage"], task["case"]
    case_spec = state["cases"][case]
    source = root / case_spec.get("snapshot", f"sources/{case}/POSCAR")
    if sha256_file(source) != case_spec["sha256"]:
        raise ValueError("Workflow source POSCAR changed")
    site = root / "site.sh"
    if sha256_file(site) != state["script_sha256"]:
        raise ValueError("Workflow site script changed since creation")
    directory = attempt_dir(root, task)
    bulk = case_spec.get("kind") == "bulk"
    if stage == "relax":
        preset = "bulk_relax" if bulk else state["relax_preset"]
    else:
        source = _from_parent(root, state, task, "relax", "CONTCAR")
        preset = "pdos" if stage == "pdos" else "static"
    settings = list(state["settings"])
    if stage in ("substrate", "film"):
        all_sites = set(range(1, case_spec["atoms"] + 1))
        selected = set(case_spec["substrate_sites"])
        subset = selected if stage == "substrate" else all_sites - selected
        path = root / "sources" / case / f"{stage}-{task['attempt']:03d}.vasp"
        path.parent.mkdir(parents=True, exist_ok=True)
        text = select_sites(source, subset)
        if path.is_file() and path.read_text(encoding="utf-8") != text:
            raise ValueError("Existing fragment differs from the relaxed parent")
        path.write_text(text, encoding="utf-8", newline="\n")
        source = path
        grid = state["tasks"][f"{case}.static"]["grid"]
        settings.extend(f"{key}={n}" for key, n in zip(("NGXF", "NGYF", "NGZF"), grid))
    elements, counts = cluster_prepare.validate_poscar(source)
    if state.get("moments"):
        values = dict(MAGNETIC_MOMENTS, **state["moments"])
        settings.append("MAGMOM=" + " ".join(f"{n}*{values.get(el, 1):g}" for el, n in zip(elements, counts)))
    if state.get("u_eV") or state.get("vdw", "none") != "none":
        from app.core.workflow_builder import _common_incar
        u = {el: val for el, val in state.get("u_eV", {}).items() if el in elements}
        material = _common_incar(SimpleNamespace(elements=elements, atoms=[]), False, u, state.get("vdw", "none"))
        for k in ("LDAU", "LDAUTYPE", "LDAUL", "LDAUU", "LDAUJ", "LMAXMIX", "IVDW", "GGA", "LUSE_VDW", "AGGAC", "PARAM1", "PARAM2"):
            if k in material:
                settings.append(f"{k}={material[k]}")
    library = state["potcar_root"] or os.environ.get("IFACE_POTCAR_ROOT")
    if not library:
        raise ValueError("Set IFACE_POTCAR_ROOT or create the workflow with --potcar-root")
    mesh = state["adaptive"]["bulk_mesh"] if bulk else state["mesh"]
    cluster_prepare.prepare(SimpleNamespace(poscar=source, out=directory, preset=preset, mesh=mesh,
        settings=settings, potcar_root=library, potentials=None, launcher="slurm", vasp_command=None, script=site))
    if stage != "relax":
        parent = state["tasks"][f"{case}.relax"]
        parent_dir = attempt_dir(root, parent)
        # Ensure each selected potential is identical across the workflow, even when the library changes.
        before = _potential_hashes(parent_dir)
        if any(digest != before.get(element) for element, digest in _potential_hashes(directory).items()):
            raise ValueError("A POTCAR dataset changed between workflow stages")
    if stage == "pdos":
        _copy_verified(_from_parent(root, state, task, "static", "CHGCAR"), directory / "CHGCAR")
    report = cluster_slurm.check_inputs(directory)
    if not report["ok"]:
        raise ValueError("; ".join(report["errors"]))
    return directory


def _potential_hashes(directory):
    # Each dataset includes its own End of Dataset line in the VASP distribution.
    import hashlib
    manifest = cluster_prepare.verify_prepared(directory)
    content = (directory / "POTCAR").read_bytes()
    chunks = re.split(rb"(?m)^.*?End of Dataset[ \t]*\r?\n?", content)
    chunks = [c.strip() for c in chunks if c.strip()]
    if len(chunks) != len(manifest["elements"]):
        raise ValueError("Cannot identify separate datasets in the POTCAR")
    return {el: hashlib.sha256(chunk).hexdigest() for el, chunk in zip(manifest["elements"], chunks)}


def _charge_grid(directory):
    import numpy as np
    from pymatgen.io.vasp.inputs import Poscar
    from pymatgen.io.vasp.outputs import Chgcar
    try:
        chg = Chgcar.from_file(directory / "CHGCAR")
        ref = Poscar.from_file(directory / "POSCAR", check_for_potcar=False).structure
        delta = chg.structure.frac_coords - ref.frac_coords
        if ([s.species_string for s in ref] != [s.species_string for s in chg.structure]
                or not np.allclose(ref.lattice.matrix, chg.structure.lattice.matrix, rtol=0, atol=1e-5)
                or not np.allclose(delta - np.rint(delta), 0, rtol=0, atol=1e-5)
                or not np.all(np.isfinite(chg.data["total"]))):
            raise ValueError("Charge density does not match the calculation structure")
        return list(map(int, chg.dim))
    except Exception as exc:
        raise ValueError(f"Invalid CHGCAR in {directory}: {exc}") from exc


def verify_outputs(root, state, task):
    stage = task["stage"]
    directory = attempt_dir(root, task)
    cluster_prepare.verify_prepared(directory)
    progress = parse_vasp_progress_directory(directory)
    tail = _read_recent_text(directory / "OUTCAR", 2 * 1024 * 1024)
    if not progress.finished or progress.errors or progress.energy_ev is None:
        raise ValueError("Missing clean VASP timing footer, final energy, or recognized error in OUTCAR/OSZICAR")
    iterations = list(re.finditer(r"Iteration\s+\d+\s*\(\s*\d+\s*\)", tail, re.I))
    last_cycle = tail[iterations[-1].end():] if iterations else tail
    electronic = list(ELECTRONIC_RE.finditer(_read_recent_text(directory / "OSZICAR", 256 * 1024)))
    threshold = parse_incar_limits((directory / "INCAR").read_text(encoding="utf-8"))["EDIFF"]
    final = electronic[-1] if electronic else None
    converged = final and final.group(5) is not None and max(abs(float(final.group(k))) for k in (4, 5)) <= threshold
    if not converged and "aborting loop because ediff is reached" not in last_cycle.lower():
        raise ValueError("No evidence that the final electronic cycle converged")
    outputs = {"OUTCAR": sha256_file(directory / "OUTCAR")}
    info = {"energy_eV": progress.energy_ev}
    if stage == "relax":
        contcar = directory / "CONTCAR"
        if not progress.ionic_converged or cluster_prepare.validate_poscar(contcar) != cluster_prepare.validate_poscar(directory / "POSCAR"):
            raise ValueError("Relaxation did not reach ionic accuracy or CONTCAR atom order/counts changed")
        outputs["CONTCAR"] = sha256_file(contcar)
    if stage in ("substrate", "film") or (stage == "static" and (state["pdos"] or state["charge"])):
        info["grid"] = _charge_grid(directory)
        outputs["CHGCAR"] = sha256_file(directory / "CHGCAR")
    if stage == "pdos":
        from pymatgen.io.vasp.outputs import Vasprun
        try:
            vr = Vasprun(directory / "vasprun.xml", parse_projected_eigen=False, parse_potcar_file=False)
            if not vr.complete_dos.pdos:
                raise ValueError("Missing atom-projected DOS")
        except Exception as exc:
            raise ValueError(f"PDOS vasprun.xml incomplete: {exc}") from exc
        outputs["vasprun.xml"] = sha256_file(directory / "vasprun.xml")
    return dict(info, outputs=outputs)


def difference(root, state, task):
    from app.core.charge_density import calculate_charge_difference
    directory = attempt_dir(root, task)
    directory.mkdir(parents=True, exist_ok=True)
    inputs = [_from_parent(root, state, task, stage, "CHGCAR") for stage in ("static", "substrate", "film")]
    with tempfile.TemporaryDirectory(dir=directory) as d:
        result = calculate_charge_difference(*inputs, Path(d) / "CHGCAR.diff")
        os.replace(result.difference_path, directory / "CHGCAR.diff")
    return {"outputs": {"CHGCAR.diff": sha256_file(directory / "CHGCAR.diff")}, "charge_report": asdict(result.report)}
