"""Command and interactive terminal entry points for iface."""

import argparse
import importlib.util
import json
from pathlib import Path
import platform
import shutil
import sys

from app.version import VERSION


def doctor(_args):
    tools = {name: shutil.which(name) for name in
             ("sbatch", "squeue", "sacct", "srun", "mpirun", "vasp_std", "vasp_gam", "vasp_ncl")}
    packages = {name: importlib.util.find_spec(name) is not None
                for name in ("numpy", "pymatgen", "matplotlib")}
    return {"iface": VERSION, "host": platform.node(), "python": platform.python_version(),
            "interpreter": sys.executable, "directory": str(Path.cwd()),
            "commands_on_path": tools,
            "modules_found": packages}


def self_test(_args):
    from app.core.high_throughput_self_test import run_high_throughput_self_test
    return run_high_throughput_self_test().to_dict()


def parser_for_cli():
    from app import cluster_ai, cluster_models, cluster_prepare, cluster_slurm, cluster_summary
    from app import terminal_advisor, terminal_jobs, terminal_junction, terminal_scan, terminal_science, terminal_workflow
    from app.terminal_menu import CATALOG_ALIASES, command_catalog

    parser = argparse.ArgumentParser(prog="iface", description="Build surfaces and interfaces and run VASP on Linux.",
                                     epilog="Run iface to open the menu, or use 'iface find slab' to look up a command.")
    parser.add_argument("--json", action="store_true", help="Print the complete JSON result, including in a terminal")
    parser.add_argument("--version", action="version", version="iface " + VERSION)
    subs = parser.add_subparsers(dest="command", title="commands")
    subs.add_parser("doctor", help="Check Python, modeling dependencies, VASP and Slurm").set_defaults(handler=doctor)
    subs.add_parser("menu", help="Open the numbered terminal menu")
    subs.add_parser("self-test", help="Test queue concurrency, duplicate handling and recovery offline").set_defaults(handler=self_test)
    catalog = subs.add_parser("commands", aliases=list(CATALOG_ALIASES[1:]),
                              help="List or search numbered operations", description="List all menu operations, or find those matching every search term.")
    catalog.add_argument("words", nargs="*", help="A command, menu code or term such as surface, CPU or energy")
    catalog.set_defaults(handler=command_catalog)
    for module in (cluster_models, cluster_prepare, cluster_slurm, cluster_summary, cluster_ai,
                   terminal_scan, terminal_science, terminal_jobs, terminal_workflow, terminal_advisor, terminal_junction):
        module.register(subs)
    return parser, subs


def dispatch(args, interactive=False):
    try:
        result = args.handler(args)
    except (ValueError, OSError, RuntimeError, ImportError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 1
    from app.terminal_menu import display
    if args.json or not interactive or not display(args.command, result):
        print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))
    return 1 if result.get("ok") is False or result.get("passed") is False else 0


def main(argv=None):
    parser, subs = parser_for_cli()
    args = parser.parse_args(argv)
    if args.command == "menu" or (args.command is None and sys.stdin.isatty()):
        from app.terminal_menu import run
        return run(parser, subs, dispatch)
    if args.command is None:
        parser.print_help()
        return 0
    return dispatch(args, interactive=sys.stdout.isatty())
