# Dependent calculations

Run from a shared filesystem accessible to the scheduler and compute nodes. Configure the local Slurm script and licensed PAW library before starting.

```bash
iface workflow create --out campaigns/Al-interface --models models/model.json \
  --pdos --charge --mesh 5 5 1 --max-active 4 --auto-retries 1
iface workflow status campaigns/Al-interface
iface workflow run campaigns/Al-interface --execute --watch --interval 30
```

Supply POSCARs with `--poscar A/POSCAR B/POSCAR`, candidate manifests with `--models`, or both. A campaign accepts up to 300 inputs. Equivalent structures with identical group assignments share a task chain. Creating the same workflow with identical parameters reuses it. The campaign retains source structures and its Slurm template.

The default relaxation preset targets surfaces and interfaces with a Gamma-centered 5×5×1 mesh. For a bulk calculation, select `--relax-preset bulk_relax --mesh 5 5 5`. Use `--set ENCUT=520` or other shared overrides to keep settings consistent. The potential path and batch script come from `IFACE_POTCAR_ROOT` and `IFACE_SLURM_SCRIPT`, or explicit arguments.

| Dependency | Data handed to the next stage |
| --- | --- |
| Relaxation → static | A checked CONTCAR after successful termination and electronic and ionic convergence |
| Static → PDOS | A validated CHGCAR for `ICHARG=11`; final checks inspect the projected DOS in vasprun.xml |
| Static → substrate and film | Separate fragments of the relaxed structure, with the full interface cell and FFT mesh |
| Static and both fragments → difference | Three compatible CHGCAR files, yielding the interface-minus-fragments density and integration metadata |

Substrate membership uses one-based indices in the final POSCAR. The remaining sites form the film. Candidate manifests store `substrate_sites`. For manual structures or older manifests, `--groups groups.json` accepts a mapping such as `{"A/POSCAR":[1,2,5]}`, with paths relative to the group file. This representation distinguishes fragments even when they share elements.

## Adaptive interfaces

```bash
iface workflow adaptive --substrate bulk/Al.cif --film bulk/Al3Zr.vasp \
  --out campaigns/adaptive --bulk-mesh 7 7 7 --mesh 5 5 1 \
  --substrate-miller 1 1 1 --film-miller 1 0 0 \
  --substrate-layers 4 --film-layers 4 --gap 2.2 2.5 2.8 \
  --max-strain 0.05 --max-area 300 --limit 3 --pdos --charge
iface workflow run campaigns/adaptive --execute --watch
```

Both bulk parents are relaxed with `ISIF=3`. Identical bulk inputs can share a parent job. After validating the parent CONTCARs, the workflow rebuilds interfaces and records the parent hashes with the new candidate manifest. The bulk mesh applies to the parents; the other mesh applies to interfaces and fragments.

Collinear spin uses `ISPIN=2` by default. Set `--set ISPIN=1` for a non-spin-polarized model, or give initial moments with `--moment Fe=4`. `--u Fe=3.5` selects a Dudarev effective U in eV. `--vdw d3`, `d3bj` and `optb86b` select dispersion options. Element-specific magnetic and U arrays are regenerated for each actual subsystem.

## Monitoring and recovery

`workflow run DIR` reports the graph. `--execute` advances one scheduling cycle and `--watch` continues in the foreground. Rerun the command to resume. Each attempt has its own directory; validated output hashes identify data passed between stages. Concurrency accounts for other jobs already queued under the same user.

Automatic retries use the configured budget for confirmed node failure or preemption. Inspect scientific failures, timeouts or memory failures and use `iface workflow retry DIR c001.relax` before advancing again. If a submission is interrupted, receipt reconciliation uses the JobID, working directory and available scheduler or exit records. Unconfirmed attempts remain available for investigation.
