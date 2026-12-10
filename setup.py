"""Apply the terminal source selection to both standard Python distributions."""

from pathlib import Path
import sys

from setuptools import setup
from setuptools.command.build_py import build_py
from setuptools.command.sdist import sdist

sys.path.insert(0, str(Path(__file__).resolve().parent))
from terminal_release import docs, runtime_files, source_files


class TerminalModules(build_py):
    def find_package_modules(self, package, package_dir):
        allowed = runtime_files()
        return [item for item in super().find_package_modules(package, package_dir)
                if package.replace(".", "/") + "/" + item[1] + ".py" in allowed]


class TerminalSdist(sdist):
    def make_release_tree(self, base_dir, files):
        allowed = source_files()
        selected = [f for f in files if Path(f).as_posix() in allowed or ".egg-info/" in Path(f).as_posix()]
        super().make_release_tree(base_dir, selected)


assets = {}
for filename in sorted(docs() | {"examples/Al/POSCAR"}):
    directory = str(Path("share/iface") / Path(filename).parent)
    assets.setdefault(directory, []).append(filename)
setup(cmdclass={"build_py": TerminalModules, "sdist": TerminalSdist}, data_files=list(assets.items()))
