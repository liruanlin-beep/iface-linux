# Build and inspect an Al(111) calculation

The source distribution includes an fcc Al unit cell in `examples/Al/POSCAR`. Start in the extracted release directory. Choose new output paths for a new study.

## Cut the slab and prepare inputs

```bash
./iface slab examples/Al/POSCAR --miller 1 1 1 --layers 3 --vacuum 12 --out models/Al111
./iface view models/Al111/POSCAR
./iface prepare models/Al111/POSCAR --preset static --mesh 3 3 1 \
  --set ISMEAR=0 --set SIGMA=0.1 --set EDIFF=1e-6 --launcher slurm --out runs/Al111
./iface check runs/Al111
```

The generated slab has 12 Al atoms and 12 Å of vacuum on each side. The static preset keeps the ions fixed. The example mesh demonstrates the workflow. Validate k points, slab thickness, vacuum, smearing and cutoff for the quantity you want to publish.

## Request 12 cores

```bash
./iface submit runs/Al111 --cores 12
./iface submit runs/Al111 --cores 12 --execute
```

The first command checks the inputs and asks Slurm to validate the resource request. The second places a single job in the queue and saves its JobID in `runs/Al111/.iface-slurm.json`. From the menu, enter `303 runs/Al111` and choose the CPU count and submission mode. Pressing Enter at the CPU prompt accepts the displayed value, which is 12 on the configured server. A fresh run directory receives its own receipt.

## Find the result

```bash
./iface status runs/Al111
./iface progress runs/Al111 --history 3
./iface --json summary runs/Al111
```

In the menu, enter `601 runs/Al111` to see the formula, number of atoms, in-plane cell area, total and per-atom energies. While the job waits for resources, the structure is available and energy fields stay empty. After VASP exits, inspect its electronic convergence, final timing block and the energy source alongside the Slurm state. A static slab energy alone does not determine a surface energy. A reference bulk energy and a consistent surface count are also required.

Use the assistant to produce a reviewable plan, or consult the full guide to automate multiple calculations. [DeepSeek](AI.md) · [Workflows](docs/WORKFLOW.md)
