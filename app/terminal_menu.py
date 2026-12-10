"""A numbered terminal workbench backed by the same parser as batch scripts."""
import argparse
import getpass
import json
import os
import shlex
import shutil
import sys
import unicodedata
from pathlib import Path

from app.cluster_resources import core_count, template_default
from app.version import VERSION


GROUPS = (
    ("Projects & files", (("project init", "Create a project"), ("project show", "Inspect a project"),
        ("project list", "List projects"), ("project task", "Create a task directory"),
        ("files list", "Browse local or remote files"), ("files copy", "Copy a file"),
        ("files get", "Download a remote file"), ("files put", "Upload a local file"))),
    ("Structures & models", (("view", "Inspect coordinates and project the structure"),
        ("convert", "Convert structure files"), ("edit", "Edit atoms and lattice vectors"),
        ("measure", "Measure distances, angles and dihedrals"), ("terminations", "List surface terminations"),
        ("slab", "Build a slab from Miller indices"), ("interface", "Match a film to a substrate"),
        ("scan", "Scan interface orientations, layers and gaps"), ("surface-scan", "Scan slab thicknesses and terminations"))),
    ("VASP calculations", (("prepare", "Generate VASP input files"), ("check", "Check prepared VASP inputs"),
        ("submit", "Preview or submit a Slurm job"), ("doctor", "Check the runtime and cluster tools"))),
    ("Workflows", (("workflow create", "Build a workflow from structures or models"),
        ("workflow adaptive", "Relax bulk phases before rebuilding interfaces"),
        ("workflow status", "Inspect stages and dependencies"), ("workflow run", "Advance and monitor a workflow"),
        ("workflow retry", "Retry failed workflow stages"), ("self-test", "Test the workflow queue offline"),
        ("junction build", "Scan heterojunction orientations, layers and gaps"),
        ("junction shift", "Change the gap of an existing interface"),
        ("junction submit", "Choose interface models and submit with references"),
        ("junction report", "Compare gaps and test layer convergence"))),
    ("Job monitor", (("jobs", "List Slurm jobs"), ("status", "Check the state of one job"),
        ("progress", "Track electronic and ionic steps"), ("diagnose", "Diagnose VASP errors"),
        ("retry", "Prepare a new calculation attempt"), ("cancel", "Cancel a Slurm job"))),
    ("Results & analysis", (("summary", "Summarize VASP results and export CSV"),
        ("rank", "Rank comparable interface energies"), ("surface-energy", "Calculate the surface energy"),
        ("pdos", "Plot the projected density of states"), ("charge-diff", "Calculate a charge-density difference"))),
    ("DeepSeek assistant", (("ai", "Ask a question or plan a calculation"),
        ("advice", "Review INCAR settings against job results"))),
)

# The two most frequent entries of each group are also visible on the home screen.
SHORTCUTS = (
    ((1, "New project"), (5, "Browse files")),
    ((1, "View structure"), (6, "Build slab")),
    ((1, "Prepare inputs"), (3, "Submit job")),
    ((1, "Create workflow"), (7, "Junction scan")),
    ((1, "List jobs"), (3, "Track progress")),
    ((1, "Energy summary"), (3, "Surface energy")),
    ((1, "Plan with AI"), (2, "Review INCAR")),
)

CATALOG_ALIASES = ("commands", "find", "search", "list")
_SEARCH_TERMS = {
    "project init": "new", "view": "POSCAR geometry coordinates preview",
    "slab": "surface cleave cut vacuum thickness hkl",
    "terminations": "surface cleavage hkl", "interface": "epitaxy epitaxial lattice mismatch",
    "prepare": "INCAR KPOINTS POTCAR", "submit": "queue sbatch CPU cores MPI ranks",
    "summary": "energy per atom area TOTEN OSZICAR OUTCAR EDIFF convergence",
    "progress": "iterations convergence", "pdos": "DOS projected orbital spin",
    "charge-diff": "CHGCAR charge density redistribution", "ai": "DeepSeek natural language automation",
}


def command_catalog(args):
    terms = [part.casefold() for word in args.words for part in word.split()]
    entries = []
    for i, (group, actions) in enumerate(GROUPS, 1):
        for j, (command, description) in enumerate(actions, 1):
            code, dotted = f"{i}{j:02}", f"{i}.{j}"
            labels = (command + " " + group + " " + description + " " + _SEARCH_TERMS.get(command, "")).casefold()
            if all(term in (code, dotted, str(i)) or term in labels for term in terms):
                entries.append({"group": group, "code": code, "legacy_code": dotted,
                                "command": command, "description": description})
    return {"query": args.words, "count": len(entries), "commands": entries}


def _cell_width(char):
    if unicodedata.category(char) in ("Mn", "Me", "Cf", "Cc"):
        return 0
    return 2 if unicodedata.east_asian_width(char) in ("F", "W") else 1


def _width(value):
    return sum(_cell_width(char) for char in value)


def _fit(value, width, tail=False):
    """Fit to terminal cells, preserving a readable suffix for long directory names."""
    if _width(value) <= width:
        return value
    if width <= 3:
        return "." * max(width, 0)
    chars, used = [], 3
    for char in (reversed(value) if tail else value):
        size = _cell_width(char)
        if used + size > width:
            break
        chars.append(char)
        used += size
    return "..." + "".join(reversed(chars)) if tail else "".join(chars) + "..."


def _pad(value, width):
    return value + " " * max(0, width - _width(value))


def _panel(group=None):
    width = max(8, min(shutil.get_terminal_size().columns, 92))
    inside = width - 4
    tty = sys.stdout.isatty() and os.environ.get("TERM") != "dumb"
    color = tty and "NO_COLOR" not in os.environ
    if tty:
        print("\033[2J\033[H", end="")
    edge = "+" + "-" * (width - 2) + "+"

    def row(value="", accent=False):
        value = _pad(_fit(value, inside), inside)
        if color and accent:
            value = "\033[1;36m" + value + "\033[0m"
        print("| " + value + " |")

    cwd = Path.cwd()
    try:
        directory = str(Path("~") / cwd.relative_to(Path.home()))
    except ValueError:
        directory = str(cwd)
    directory = "".join(c if c.isprintable() else "?" for c in directory)
    print(edge)
    row(f"iface {VERSION}   /   VASP terminal workbench", True)
    row("Directory  " + _fit(directory, max(0, inside - 11), tail=True))
    print(edge)
    if group is None:
        if inside >= 68:
            row(_pad("Group", 27) + "Shortcuts   /   Enter a code to start", True)
            row()
            for n, ((label, _), quick) in enumerate(zip(GROUPS, SHORTCUTS), 1):
                shortcuts = [f"{n}{i:02}  {name}" for i, name in quick]
                row(_pad(f"[{n}]  {label}", 27) + _pad(shortcuts[0], 23) + shortcuts[1])
            row()
        else:
            row("Groups / shortcuts", True)
            for n, ((label, _), quick) in enumerate(zip(GROUPS, SHORTCUTS), 1):
                row(f"[{n}] {label}")
                entries = [f"{n}{i:02} {name}" for i, name in quick]
                if _width("   " + "  ".join(entries)) <= inside:
                    row("   " + "  ".join(entries))
                else:
                    for entry in entries:
                        row("   " + entry)
        print(edge)
        row("1-7 Open group   ? Home   q Quit" if inside >= 32 else "1-7 Groups   ? Home   q Quit")
        if inside >= 55:
            row("find <words>  Search commands   |   commands  List all commands")
            row("Try  206 --help   or   slab --help")
        else:
            row("find <words>  Search")
            row("commands  List commands")
    else:
        label, actions = GROUPS[group - 1]
        row(f"[{group}]  {label}", True)
        if inside >= 60:
            row(_pad("Code", 7) + _pad("Command", 20) + "Operation")
            row()
        for index, (cmd, description) in enumerate(actions, 1):
            number = f"{group}{index:02}"
            if inside >= 60:
                row(_pad(number, 7) + _pad(cmd, 20) + description)
            else:
                row(f"{number}  {description}")
                row("     " + cmd)
        print(edge)
        row("0 Home   q Quit   find <words> Search" if inside >= 38 else "0 Home   q Quit")
        if inside >= 53:
            row(f"Type a code ({group}01 or {group}.1), optionally followed by arguments.")
    print(edge)


def _table(headings, rows):
    text = [[str(v) if v is not None else "–" for v in line] for line in [headings, *rows]]
    widths = [max(_width(line[i]) for line in text) for i in range(len(headings))]
    for line in text:
        print("  ".join(_pad(cell, w) for cell, w in zip(line, widths)).rstrip())


def display(command, result):
    if command == "junction" and result.get("ok", True):
        if "series" in result:
            print("Candidate files:", result["series"])
            _table(("ID", "Model directory", "Sub/film layers", "Gap (A)", "Cell formula"),
                   [(r["id"],r["directory"],r["layers"],r["gap_A"],r["formula"]) for r in result["models"]])
            print("Choose model IDs with 409 (junction submit).")
            for entry in result.get("skipped", []):
                print("No geometry match:", entry["planes"], entry["layers"])
        elif "jobs" in result:
            _table(("Model", "Part", "State", "Job ID", "CPUs"),
                   [(r["id"],r["part"],r["state"],r["job_id"],r["cores"]) for r in result["jobs"]])
        else:
            _table(("Model", "Layers", "Gap (A)", "Wsep (J/m2)"),
                   [(r["id"],r["layers"],r["gap_A"],r["Wsep_J_m2"]) for r in result["models"]])
            for g in result["gap_comparisons"]:
                print(f"Models {g['model_ids']} | best sampled gap (A): {g['best_sampled_gap_A']}"
                      + (" (grid boundary)" if g["boundary"] else ""))
            for g in result["thickness_convergence"]:
                print(f"Gap {g['gap_A']} A | {g['axis']} | {g['status']} | layer pair: {g['recommended_layer_pair']}")
        return True
    if command in CATALOG_ALIASES:
        if not result["commands"]:
            print("No commands matched. Try a command name, a topic, or a numbered code.")
            return True
        group = None
        for entry in result["commands"]:
            if entry["group"] != group:
                group = entry["group"]
                print(f"\n[{entry['code'][0]}] {group}")
            print(f"  {entry['code']}  {entry['command']:<20} {entry['description']}")
        return True
    if command == "view":
        print(f"{result['formula']}   {result['selected_count']}/{result['atom_count']} sites   "
              f"V = {result['volume_angstrom3']:.4f} Å³")
        print("Cell (Å)")
        for v in result["cell_angstrom"]:
            print("  " + " ".join(f"{x:10.5f}" for x in v))
        print(result["preview"]["plane"])
        print("\n".join(result["preview"]["lines"]))
        print(json.dumps(result["preview"]["legend"], ensure_ascii=False))
        rows = [(s["id"], s["element"], *[f"{x:.5f}" for x in s["fractional"]]) for s in result["sites"][:30]]
        _table(("ID","Atom","a","b","c"), rows)
        if result["selected_count"] > len(rows):
            print("Use --indices to select atoms, or ./iface --json view to export all coordinates.")
        if result.get("image"):
            print(result["image"])
        return True
    if command == "summary":
        from app.cluster_summary import display_summary
        display_summary(result)
        return True
    return False


def _lookup(subs, command):
    sub = subs
    for token in command.split():
        parser = sub.choices[token]
        sub = next((a for a in parser._actions if isinstance(a, argparse._SubParsersAction)), None)
    return parser


def _junction_guide(command):
    args = command.split()

    def ask(label, default=None):
        value = input(f"  {label}" + (f" [{default}]" if default is not None else "") + " > ").strip()
        if not value and default is None:
            raise ValueError("A value is required.")
        return value or default

    if command == "junction build":
        args += [ask("Substrate bulk POSCAR/CIF"), ask("Film bulk POSCAR/CIF")]
        args += ["--planes", *ask("Substrate/film Miller triples, space-separated", "1,1,0/1,1,0").split()]
        args += ["--layers", *ask("Substrate:film layer pairs, space-separated", "2:2 3:3 4:4").split()]
    elif command == "junction shift":
        args += [ask("Existing interface POSCAR"), "--substrate-sites", ask("Substrate atom IDs, e.g. 1-8,12; auto for a saved series", "auto")]
    else:
        args += [ask("Series directory containing junction.json")]
        if command == "junction submit":
            args += ["--ids", ask("Model IDs (e.g. 1,3-5 or all)"), "--cores", ask("CPU cores per calculation", os.getenv("IFACE_DEFAULT_CORES","12"))]
            print("  Each selected model uses three static calculations: joined interface and two frozen slabs.")
            if ask("Type submit to queue these calculations, or press Enter for preflight", "preview").lower() == "submit":
                args.append("--execute")
        else:
            args += ["--tolerance", ask("Thickness tolerance for Wsep (J/m²)", "0.05")]
        return args
    args += ["--gaps", *ask("Target gaps in angstroms, space-separated", "2.0 2.4 2.8").split()]
    args += ["--out", ask("New output directory"), "--mesh", *ask("Gamma k mesh", "5 5 1").split()]
    return args


def _guide(subs, command):
    if command.startswith("junction "):
        return _junction_guide(command)
    parser = _lookup(subs, command)
    print(parser.format_help())
    args = command.split()
    if command == "ai":
        question = input("  Enter your question or task in English or Chinese.\n"
                         "  Press Enter for a saved plan or a local job-context preview.\n  > ").strip()
        if question:
            args.append(question)
    for action in parser._actions:
        if action.dest == "help" or (action.option_strings and not action.required):
            continue
        if not action.option_strings and action.nargs in ("?", "*"):
            continue
        name = action.option_strings[0] if action.option_strings else action.dest
        raw = input(f"  {name} > ").strip()
        if not raw:
            raise ValueError(f"A value is required for {name}.")
        if action.option_strings:
            args.append(name)
        if action.nargs in ("+", "*") or isinstance(action.nargs, int):
            args.extend(shlex.split(raw))
        elif raw[:1] in ("'", '"'):
            args.extend(shlex.split(raw))
        else:
            args.append(raw)
    if command not in ("doctor", "self-test"):
        raw = input("  Additional command-line options [Enter for defaults] > ").strip()
        args.extend(shlex.split(raw))
    return args


def _submit_guide(subs, options):
    if "-h" in options or "--help" in options:
        return ["submit", *options]
    if not options:
        directory = input("  Calculation directory > ").strip()
        if not directory:
            raise ValueError("Enter the path to a calculation directory.")
        options = [directory]
    words = ["submit", *options]
    args = _lookup(subs, "submit").parse_args(options)
    if args.cores is None:
        site = None
        script = args.directory.expanduser() / "Svasp.sh"
        if script.is_file():
            site = template_default(script.read_text(encoding="utf-8", errors="replace"))
        template = f"site template: {site} MPI ranks" if site else "site template: automatic"
        configured = os.environ.get("IFACE_DEFAULT_CORES")
        try:
            default_cores = core_count(configured) if configured else None
        except ValueError as exc:
            raise ValueError(f"IFACE_DEFAULT_CORES: {exc}") from exc
        default = f"{default_cores} cores; {template}" if default_cores else f"site default; {template}"
        raw = input(f"  Choose the number of CPU cores for this calculation\n"
                    f"  [Enter = {default}] > ").strip()
        if raw or default_cores:
            words.extend(["--cores", str(core_count(raw) if raw else default_cores)])
    if not args.execute:
        action = input("  [1] Preview with Slurm (default)   [2] Submit to the queue > ").strip().lower()
        if action in ("2", "submit"):
            words.append("--execute")
        elif action not in ("", "1", "preview"):
            raise ValueError("Choose 1 to preview the job or 2 to submit it.")
    return words


def run(parser, subs, dispatch):
    commands = {code: name for i, (_, items) in enumerate(GROUPS, 1)
                for j, (name, _) in enumerate(items, 1) for code in (f"{i}.{j}", f"{i}{j:02}")}
    group = None
    session_key = None
    _panel()
    while True:
        try:
            line = input("iface> ").strip()
            if line in ("q", "quit", "exit") or (line == "0" and group is None):
                return 0
            if line in ("?", "menu", "help", "back", "b", "0"):
                group = None
                _panel()
                continue
            if not line or line in {str(i) for i in range(1, len(GROUPS) + 1)}:
                if line:
                    group = int(line)
                _panel(group)
                continue
            first, *options = shlex.split(line)
            if first in commands:
                name = commands[first]
                if name == "submit" and (not options or sys.stdin.isatty()):
                    words = _submit_guide(subs, options)
                else:
                    words = name.split() + options if options else _guide(subs, name)
            else:
                words = ([first] + options) if first not in ("./iface","iface") else options
            if not words or words == ["menu"]:
                group = None
                _panel()
                continue
            print("$ ./iface " + shlex.join(words))
            args = parser.parse_args(words)
            if getattr(args, "handler", None):
                online = ((args.command == "ai" and not args.apply_plan and not getattr(args, "show_context", False))
                          or (args.command == "advice" and not args.from_report))
                needs_key = online and sys.stdin.isatty() and not os.environ.get("DEEPSEEK_API_KEY")
                if needs_key:
                    if not session_key:
                        session_key = getpass.getpass("DeepSeek API key (hidden, for this menu session only): ").strip()
                    if not session_key:
                        print("No API key entered. The online request was skipped.")
                        continue
                    os.environ["DEEPSEEK_API_KEY"] = session_key
                try:
                    dispatch(args, interactive=True)
                finally:
                    if needs_key:
                        os.environ.pop("DEEPSEEK_API_KEY", None)
        except EOFError:
            return 0
        except KeyboardInterrupt:
            print("\nBack at the menu.")
        except (ValueError, OSError) as exc:
            print(str(exc))
        except SystemExit:
            # argparse has already printed the requested help or a usage error.
            pass
