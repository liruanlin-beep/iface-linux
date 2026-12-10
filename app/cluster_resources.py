"""Translate an explicit core count to a single MPI launch without editing job inputs."""
import argparse
import re
import shlex
from pathlib import PurePosixPath


MAX_CORES = 65536


def core_count(value):
    """Validate values supplied by argparse, menu, or a JSON plan."""
    if isinstance(value, str) and re.fullmatch(r"[0-9]{1,6}", value):
        value = int(value)
    if type(value) is not int or not 1 <= value <= MAX_CORES:
        raise ValueError(f"CPU cores must be a whole number from 1 to {MAX_CORES}")
    return value


def parse_cores(value):
    try:
        return core_count(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc


_MPI = {"srun", "mpirun", "mpiexec"}
_VASP = {"vasp_std", "vasp_gam", "vasp_ncl"}
_COMMAND = re.compile(
    r'^(?P<indent>[ \t]*)(?P<exec>exec[ \t]+)?(?P<launcher>[^\s]+)[ \t]+'
    r'(?:(?P<rank>--ntasks=\S+|(?:-np|-n|--ntasks)[ \t]+\S+)[ \t]+)?'
    r'(?P<vasp>[^\s<>;&|]+)(?P<redirect>(?:[ \t]+(?:[12]?>>?[ \t]*[\w./-]+|2>&1))*)[ \t]*$'
)


def _known_binary(token, assignments):
    token = token.strip('"\'')
    if token.startswith("$"):
        token = assignments.get(token[1:].strip("{}"), "")
    return PurePosixPath(token).name


def mpi_script(text):
    """Only adapt recognized single VASP launchers; preserve the site shell environment."""
    lines = text.splitlines()
    assignments = {}
    found = []
    for index, line in enumerate(lines):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            if stripped.startswith("#SBATCH") and re.search(
                r"--(?:ntasks-per-(?:core|socket|node|gpu)|threads-per-core|hint|cpu-bind|overcommit)\b", stripped
            ):
                raise ValueError("--cores conflicts with this template's Slurm task layout. Use the site default or a single MPI launcher.")
            continue
        assignment = re.fullmatch(r'(?:export\s+)?(\w+)=["\']?([A-Za-z0-9_./-]+)["\']?', stripped)
        if assignment:
            assignments[assignment[1]] = assignment[2]
            continue
        match = _COMMAND.fullmatch(line)
        if match and _known_binary(match["launcher"], assignments) in _MPI:
            if _known_binary(match["vasp"], assignments) not in _VASP:
                raise ValueError("--cores requires an identifiable VASP executable after the MPI launcher.")
            found.append((index, match))
            continue
        # A wrapper, a direct VASP invocation, or a second unrecognised launcher
        # cannot guarantee the MPI rank count. The default path leaves it intact.
        if re.search(r'\b(?:srun|mpirun|mpiexec|vasp_std|vasp_gam|vasp_ncl)\b|\$\{?(?:MPIRUN|VASP)\b', stripped):
            raise ValueError("--cores cannot adapt this launch command. Use the site default or a simple srun/mpirun VASP command.")
    if len(found) != 1:
        raise ValueError("--cores requires exactly one srun, mpirun or mpiexec VASP launch. Omit --cores to keep the site template.")
    idx, match = found[0]
    rank_flag = "--ntasks" if _known_binary(match["launcher"], assignments) == "srun" else "-np"
    indent = match["indent"]
    lines[idx:idx + 1] = [
        indent + "export OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1",
        indent + (match["exec"] or "") + match["launcher"] + " " + rank_flag
        + ' "${SLURM_NTASKS:?}" ' + match["vasp"] + match["redirect"],
    ]
    return "\n".join(lines) + "\n"


def template_default(text):
    for line in text.splitlines():
        if line.startswith("#SBATCH"):
            try:
                words = shlex.split(line[len("#SBATCH"):], comments=True)
            except ValueError:
                continue
            for i, word in enumerate(words):
                if word.startswith("--ntasks=") or re.fullmatch(r"-n[0-9]+", word):
                    value = word.split("=")[-1] if "=" in word else word[2:]
                elif word in ("-n", "--ntasks") and i + 1 < len(words):
                    value = words[i + 1]
                else:
                    continue
                if value.isdecimal():
                    return int(value)
    return None
