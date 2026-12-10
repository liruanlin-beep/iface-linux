# Install iface 5.4.0 on Linux

iface is an English terminal application for Linux. It does not require a graphical desktop. Python 3.10 or newer is required. NumPy, pymatgen, and Matplotlib are installed as Python dependencies. VASP, Slurm, and licensed PAW data are supplied by your institution.

## Recommended: a Python virtual environment

```bash
python3 -m venv ~/.venvs/iface
source ~/.venvs/iface/bin/activate
python -m pip install --upgrade pip
git clone --branch terminal-5.4 --single-branch https://github.com/liruanlin-beep/iface-linux.git
cd iface-linux
python -m pip install .
iface --version
iface doctor
```

On a system without `venv`, ask the administrator to install the distribution's Python venv package. Run package installation as a normal user inside the environment. The source installer can alternatively be used with `bash install.sh --prefix "$HOME/.local"` after dependencies are installed in the selected interpreter.

## Cluster configuration

Configure your institution's VASP executable/module, MPI launcher, Slurm partition, and PAW data location according to [CLUSTER.md](CLUSTER.md). Do not copy another cluster's queue or account settings. Run `iface doctor` and inspect the generated input files before submitting a real calculation.

VASP and POTCAR/PAW datasets are not redistributed. The MIT license applies to iface code and its documentation.

## Verify

```bash
python tools/verify_terminal.py --release-tree --report terminal-validation.json
iface --help
```

## Optional AI

Read [AI.md](AI.md). Supply your own DeepSeek API key using the private prompt or `DEEPSEEK_API_KEY`; never put it in a repository, job script, screenshot, or issue. Model/API availability and any API charges are controlled by the provider.

## Updating and removing

Inside the environment, update the checkout and rerun `python -m pip install .`. Remove the package with `python -m pip uninstall iface-linux`. Calculation directories are separate from the Python environment.
