# iface for Linux — terminal edition 5.4.0

iface is a terminal workbench for building crystal surfaces and interfaces, preparing VASP inputs, running Slurm jobs and reading their outputs. Start it from the calculation directory in a new shell on the configured cluster.

[Project website](https://liruanlin-beep.github.io/iface-linux/) · [Installation](INSTALL.md) · [Source](https://github.com/liruanlin-beep/iface-linux/tree/terminal-5.4) · [MIT license](LICENSE)

The `terminal-5.4` branch is the terminal release described here. The older desktop release remains on its existing branch/tags.

```bash
iface
```

From an extracted source release, run `./iface`. The numbered menu also accepts shell-style arguments. The command printed before each operation can be used in a batch script.

| Menu | Work | Examples |
| --- | --- | --- |
| 1 | Projects and files | Create a project, browse files, transfer files over SFTP |
| 2 | Structures and models | `201` inspect atoms, `206` cut a slab, `207` build an interface |
| 3 | VASP inputs and submission | `301` prepare inputs, `302` check inputs, `303` select CPU cores and submit |
| 4 | Workflows | Create a campaign, inspect dependencies, advance or retry a stage |
| 5 | Job center | Read queue state and ionic or electronic iterations |
| 6 | Results and exports | `601` read energies and convergence, compare candidates, export PDOS or charge differences |
| 7 | DeepSeek assistant | `701` ask or plan a calculation, `702` review an INCAR |

Enter `commands` to browse the catalog. Use `search slab` to find an operation. In a submenu, `0` returns home and `q` exits. The numbered shortcut `201 examples/Al/POSCAR` and the shell command `./iface view examples/Al/POSCAR` use the same structure reader. Use `iface --help` or `iface SUBCOMMAND --help` for flags.

## Install

For a fresh Linux installation, follow [INSTALL.md](INSTALL.md).

The runtime requires Linux and Python 3.10 or newer. Geometry and plots use NumPy, pymatgen and Matplotlib. The wheel declares the supported dependencies. VASP, PAW potentials and Slurm come from the host installation.

```bash
# Inside the extracted source directory
./iface --version
./iface doctor
bash install.sh --prefix "$HOME/.local"

# Alternatively, install the release wheel into a Python environment
python3 -m pip install /path/to/iface_linux-5.4.0-py3-none-any.whl
```

On the configured cluster, the user launcher loads the site profile and preserves the current working directory. At another site, set the potential library and scheduler script as described in the cluster guide. `iface --json summary DIR` produces machine-readable results.

## Guides

- [Quick start with Al(111)](QUICKSTART.md)
- [Heterojunction gap scans, frozen references and layer convergence](docs/JUNCTIONS.md)
- [VASP inputs, Slurm and CPU allocation](CLUSTER.md)
- [Geometry, surface energies, PDOS and charge density](SCIENCE.md)
- [Dependent calculations and recovery](docs/WORKFLOW.md)
- [Projects, files and job operations](OPERATIONS.md)
- [DeepSeek plans and job queries](AI.md)
- [Terminal feature reference](FEATURE_PARITY.md)
- [Verify the installation and run the test suite](VALIDATION.md)
