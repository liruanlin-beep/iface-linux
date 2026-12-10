# Heterojunction series

Run `iface` and open **4 Workflows**. Choose **407** to scan two bulk structures, **408** to change the gap of an existing interface, **409** to select models and CPU cores, or **410** to read the energies and assess layer convergence. Each model ID identifies a directory containing `interface.vasp`, `substrate.vasp` and `film.vasp`. They are VASP POSCAR-format structures.

## Scan two materials

```bash
iface junction build Si.vasp Ge.vasp --planes 1,1,0/1,1,0 0,0,1/0,0,1 \
  --layers 2:2 3:3 4:4 --gaps 2.0 2.4 2.8 --out Si-Ge --mesh 5 5 1
```

Each orientation entry is substrate Miller indices / film Miller indices **in the supplied bulk cells**. Each layer entry is substrate:film, in the layer units of pymatgen's coherent-interface builder. A layer count is an oriented-plane repeat and can include more than one atomic plane. Both sides can be varied together or independently (e.g. `2:4 3:4 4:4`). The program generates every requested combination of orientation pair, layer pair and gap. It retains the first coherent match within the limits for each seed. Change `--max-area` (Å²) or `--max-strain` (fraction) if necessary. The manifest preserves skipped combinations and layer membership. Other terminations and lateral registries can have different energies.

## Adjust an existing junction

```bash
iface junction shift Si-Ge/model-001/interface.vasp --gaps 1.9 2.1 2.3 2.5 --out gaps
iface junction shift POSCAR --substrate-sites 1-8,12 --gaps 2.0 2.4 2.8 --out imported
```

The first form reads the verified atom mapping from the original series. For another POSCAR, specify its one-based substrate atom IDs once; all other atoms belong to the film. Inspect the IDs with `iface view POSCAR`. The two blocks must be separable along the a×b normal, including across the periodic boundary. The program moves the film rigidly along this normal and adjusts the cell height to keep the outside spacing constant. A target is the **normal distance between the two closest facing atomic planes** in Å, not a bond length or the distance between slab centers.

## Choose which models to run

```bash
iface junction submit Si-Ge --ids 2,4-6,8 --cores 12
iface junction submit Si-Ge --ids 2,4-6,8 --cores 12 --execute
iface junction report Si-Ge --tolerance 0.05
iface junction report Si-Ge --watch --out Si-Ge-results.json
```

Preflight prepares the inputs and checks Slurm. Formal submission requires `--execute`. Each selected ID requests three jobs at the chosen core count: the joined interface and two isolated frozen slabs with unchanged positions, in-plane strain, lattice, k mesh and numerical settings. Receipts are stored in the individual calculation directories. Resubmission skips confirmed jobs. An uncertain receipt requires inspecting Slurm before retrying.

The optional watcher monitors the jobs already selected at startup, updates the JSON report once a minute, and reads the final files again when those jobs leave the queue. Unsubmitted, failed and unconverged calculations supply no energy for a recommendation.

## Interpret the report

For one interface with a converged outer vacuum, the ideal **rigid work of separation** is

```text
Wsep [J/m²] = 16.02176634 × (E_substrate + E_film − E_interface) [eV] / |a×b| [Å²].
```

All three calculations must have finished with a final electronic EDIFF record and usable OUTCAR free energy (TOTEN). At fixed layer counts the program reports the largest Wsep on the **complete sampled gap grid**. A best point at the grid boundary calls for an extended scan. For layer convergence it compares Wsep at fixed gap, orientation, termination and in-plane metric while holding either slab thickness or their layer-count difference constant. The reported pair is the thinnest sampled pair for which the spread over that point and **all thicker samples** is within the tolerance and at least two thicker samples are available. Missing energies leave the recommendation empty. Use `iface --json junction report SERIES` for individual energies, grouping keys and boundary flags.

The default 0.05 J/m² is an adjustable screening tolerance. Relaxation, registry, polarity, k mesh, cutoff and vacuum require separate convergence checks for a research result. An imported periodic stack with two bonded interfaces needs a reference model appropriate to that geometry.
