# VASP inputs and Slurm

The source launcher uses Python 3.10 or later. Run `./iface doctor` to inspect the interpreter, dependencies and executables visible on the node. To select your own Python, set `IFACE_PYTHON`. On the configured server, `iface` loads the site profile. A source checkout can load the same environment with `source ./node-env.sh`.

## Build a surface or interface

```bash
./iface slab examples/Al/POSCAR --miller 1 1 1 --layers 6 --vacuum 15 --out models/Al111
./iface interface examples/Al/POSCAR examples/Al/POSCAR \
  --substrate-miller 0 0 1 --film-miller 0 0 1 \
  --substrate-layers 3 --film-layers 3 --gap 2.2 2.6 \
  --max-area 40 --max-atoms 100 --limit 8 --out models/Al-Al
```

A surface directory contains its POSCAR and `model.json`. Vacuum is specified per side in angstroms. Interface candidates receive separate POSCARs. The manifest records orientations, layer counts, gap and lattice-match data. Geometric scores help select candidates. Comparing their physical stability requires comparable energies.

## Prepare inputs

```bash
./iface prepare models/Al111/POSCAR --preset surface_interface_relax \
  --mesh 7 7 1 --launcher slurm --out runs/Al111
./iface check runs/Al111
```

Set `IFACE_POTCAR_ROOT` to your licensed potential library and `IFACE_SLURM_SCRIPT` to your site's batch script, or pass `--potcar-root` and `--script` to `prepare`. The command writes POSCAR, INCAR, KPOINTS, the launcher, and a SHA-256 manifest. POTCAR is assembled in POSCAR element order. Use `--potentials Al Zr_sv` to choose the potential for each species, or `--set ENCUT=550` to override a numerical setting. Use a new directory for changed inputs.

`check` validates the POSCAR, automatic Gamma or Monkhorst-Pack mesh, element sequence, INCAR, prerequisites and script against the manifest. To run on a standalone Linux computer with its own MPI installation, `prepare --launcher local --vasp-command 'mpirun -np 4 vasp_std'` writes a local launcher; run `bash Svasp.sh` in the checked calculation directory.

## Select cores and submit

```bash
./iface submit runs/Al111 --cores 12
./iface submit runs/Al111 --cores 12 --execute
```

The default operation performs `sbatch --test-only`. Adding `--execute` submits the job and writes `.iface-slurm.json`. An explicit core count requests one MPI rank per physical core for a recognized single VASP MPI launcher. Omitting `--cores` on the shell command uses the prepared site's script. The numbered menu shows the core count from the template and a configurable interactive default. The configured server sets `IFACE_DEFAULT_CORES=12`; set it to another whole number for your shell if needed.

If a submission response is interrupted, check the stored receipt and the scheduler before retrying. `iface status DIR` uses available scheduler records. A cluster may disable accounting or expire completed job records.

## Report results

```bash
./iface --json summary runs/Al111
./iface summary runs --csv energies.csv
```

The summary gives each directory's formula, atom count, a–b cross-sectional area, total and per-atom energies, ionic and electronic steps, and end-of-run markers. The area corresponds to one slab face when the first two cell vectors lie in its plane. Inspect the reported source for each energy, electronic EDIFF and the timing footer. Partially written outputs can already contain an energy, while a newly queued job can contain only inputs. Use a fresh CSV path. [Workflow guide](docs/WORKFLOW.md) · [Operations](OPERATIONS.md)
