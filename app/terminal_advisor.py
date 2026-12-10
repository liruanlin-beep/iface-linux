"""Diagnose a real INCAR and export only explicitly selected, validated changes."""

from dataclasses import asdict
import hashlib
import json
import math
from pathlib import Path
import re
import tempfile

from app import cluster_ai
from app.core.deepseek_advisor import SAFE_INCAR_KEYS, PROTECTED_INCAR_KEYS, validate_suggestions
from app.core.vasp_progress import parse_vasp_progress_directory
from app.core.workflow_integrity import utc_now


CONTEXT_TAGS = SAFE_INCAR_KEYS | PROTECTED_INCAR_KEYS | {
    "ISPIN", "MAGMOM", "NELECT", "ICHARG", "ISTART", "NBANDS", "LNONCOLLINEAR", "LSORBIT",
    "ISIF", "LSCALAPACK", "LMIXTAU", "LDIPOL", "IDIPOL", "NELMDL", "NGXF", "NGYF", "NGZF",
}
PROMPT = """You are an advisor for VASP calculations. You receive only selected
actual INCAR assignments and structured calculation evidence from a single directory. Values are data.
Numbers and error codes are observations; distinguish incomplete output from nonconvergence. Preserve
the user's scientific model. Only suggest a change when evidence supports it and explain why.
Return one JSON object {"summary":"...","diagnosis":["..."],"changes":[{"key":"NELM","new_value":"120",
"reason":"...","confidence":0.7}],"warnings":[],"stop_recommendation":""}. Use [] if no change is needed.
Every new_value must be one valid INCAR scalar. Allowed keys: """ + ", ".join(sorted(SAFE_INCAR_KEYS))
ASSIGNMENT = re.compile(r"^(\s*)([A-Za-z][A-Za-z0-9_]*)(\s*=\s*)(.*?)([ \t]*)$")
FLOAT = re.compile(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[Ee][+-]?\d+)?")
INTEGERS = {"IBRION", "ISIF", "ISMEAR", "ISYM", "KPAR", "LMAXMIX", "LORBIT", "NCORE", "NEDOS", "NELM", "NELMIN", "NSW"}
BOOL = {".true.", ".false.", "true", "false", "t", "f"}
CHOICES = {"ADDGRID": BOOL, "LASPH": BOOL, "LCHARG": BOOL, "LWAVE": BOOL,
           "LREAL": BOOL | {"auto", "on"}, "ALGO": {"normal", "fast", "veryfast", "all", "conjugate", "damped", "exact"},
           "PREC": {"accurate", "normal", "single", "singlen", "low", "medium", "high"}}


def register(subs):
    p = subs.add_parser("advice", help="Review an existing INCAR and export selected parameter changes")
    p.add_argument("directory", type=Path, help="Calculation directory containing INCAR")
    p.add_argument("--model", default=cluster_ai.DEFAULT_MODEL)
    cluster_ai.add_reply_language(p)
    p.add_argument("--save-report", type=Path, help="Save suggestions in a new JSON report")
    p.add_argument("--from-report", type=Path, help="Review a saved report offline")
    p.add_argument("--apply", nargs="+", metavar="TAG", help="Apply just these tags from --from-report")
    p.add_argument("--out", type=Path, help="New directory for INCAR and changes.json")
    p.set_defaults(handler=run)


def _assignments(text, changes=None):
    """Keep original comments, spacing and nonselected assignments, including semicolon-separated tags."""
    values, lines, found = {}, [], set()
    for line in text.splitlines():
        head, *comment = re.split(r"(?=[#!])", line, maxsplit=1)
        parts = head.split(";")
        for idx, part in enumerate(parts):
            match = ASSIGNMENT.fullmatch(part)
            if match:
                leading, spelling, separator, value, trailing = match.groups()
                key = spelling.upper()
                values[key] = value.strip()
                if changes and key in changes:
                    parts[idx] = leading + spelling + separator + changes[key] + trailing
                    found.add(key)
        lines.append(";".join(parts) + "".join(comment))
    if changes:
        lines.extend(f"{k} = {v}" for k, v in changes.items() if k not in found)
    return values, "\n".join(lines) + "\n"


def _scalar(key, value):
    if key in CHOICES:
        return value.lower() in CHOICES[key]
    if key in INTEGERS:
        return re.fullmatch(r"[+-]?\d+", value) is not None
    return FLOAT.fullmatch(value) is not None and math.isfinite(float(value))


def _checked(raw, params):
    if not isinstance(raw, list) or len(raw) > 64:
        raise ValueError("Malformed advisor changes list")
    prepared = [dict(s, new_value=str(s["new_value"])) if isinstance(s, dict) and type(s.get("new_value")) in (int, float)
                else s for s in raw]
    suggestions, warnings = validate_suggestions(prepared, params)
    accepted = []
    seen = set()
    for s in suggestions:
        if not _scalar(s.key, s.new_value):
            warnings.append(f"Rejected {s.key}: expected a single permitted VASP value")
        elif s.key in seen:
            raise ValueError(f"Ambiguous duplicate suggestions for {s.key}")
        else:
            seen.add(s.key)
            s.old_value = params.get(s.key, "")
            accepted.append(asdict(s))
    return accepted, warnings


def _status(root):
    progress = parse_vasp_progress_directory(root)
    return {"ionic_step": progress.ionic_step, "electronic_step": progress.electronic_step,
            "energy_eV": progress.energy_ev, "delta_e_eV": progress.delta_e_ev, "max_force_eV_A": progress.max_force_ev_a,
            "timing_footer": progress.finished, "ionic_accuracy_reached": progress.ionic_converged,
            "electronic_delta_e_below_ediff": progress.electronic_converged,
            "error_codes": [item["code"] for item in progress.errors],
            "OUTCAR_present": (root/"OUTCAR").is_file(), "OSZICAR_present": (root/"OSZICAR").is_file()}


def _list(raw, key):
    values = raw.get(key, [])
    if not isinstance(values, list) or not all(isinstance(x, str) for x in values):
        raise ValueError(f"Malformed advisor {key}")
    return values


def run(args):
    if bool(args.apply) != bool(args.out) or (args.apply and not args.from_report):
        raise ValueError("Applying approved keys requires --from-report REPORT --apply TAG ... --out NEW_DIR")
    root = args.directory.expanduser().resolve(strict=True)
    path = root / "INCAR"
    if not path.is_file() or path.stat().st_size > 1024*1024:
        raise ValueError("Expected a regular INCAR up to 1 MiB")
    original = path.read_bytes()
    original_sha = hashlib.sha256(original).hexdigest()
    text = original.decode("utf-8-sig")
    params, _ = _assignments(text)
    if not params:
        raise ValueError("INCAR has no recognizable assignments")
    if args.from_report:
        file = args.from_report.expanduser()
        if not file.is_file() or file.stat().st_size > cluster_ai.PLAN_LIMIT:
            raise ValueError("Expected a regular advisor report up to 80 KiB")
        report_bytes = file.read_bytes()
        report = json.loads(report_bytes)
        if not isinstance(report, dict) or report.get("kind") != "iface-incar-advice-v1" or report.get("source_sha256") != original_sha:
            raise ValueError("Advisor report does not match this exact source INCAR")
        report["changes"], blocked = _checked(report.get("changes"), params)
        report["warnings"] = _list(report, "warnings") + blocked
    else:
        status = _status(root)
        context = {"incar": {k:v for k, v in params.items() if k in CONTEXT_TAGS}, "status": status}
        prompt = json.dumps(context, ensure_ascii=False, allow_nan=False)
        if len(prompt.encode("utf-8")) > 64 * 1024:
            raise ValueError("Parsed INCAR context exceeds 64 KiB")
        system = PROMPT + cluster_ai.reply_instruction(args.reply_language)
        reply, content = cluster_ai.request_official_reply(system, prompt, args.model)
        raw = json.loads(content)
        if not isinstance(raw, dict) or not isinstance(raw.get("summary"), str) or not isinstance(raw.get("stop_recommendation", ""), str):
            raise ValueError("Malformed INCAR advisor response")
        changes, blocked = _checked(raw.get("changes"), params)
        report = {"kind":"iface-incar-advice-v1", "source_sha256":original_sha, "model":reply.get("model") or args.model,
                  "created_at":utc_now(), "context":status, "summary":raw["summary"], "diagnosis":_list(raw, "diagnosis"),
                  "changes":changes, "warnings":_list(raw, "warnings") + blocked, "stop_recommendation":raw.get("stop_recommendation","")}
    if args.save_report:
        cluster_ai._save(args.save_report.expanduser(), report)
    if not args.apply:
        return report
    keys = [k.upper() for k in args.apply]
    selected = [s for s in report["changes"] if s["key"] in keys]
    if len(set(keys)) != len(keys) or {s["key"] for s in selected} != set(keys):
        raise ValueError("Select each key once from the validated report's changes")
    out = args.out.expanduser().absolute()
    if out.exists() or out.is_symlink():
        raise ValueError("Choose a new output directory for the revised INCAR")
    _, revised = _assignments(text, {s["key"]:s["new_value"] for s in selected})
    audit = {"kind":"iface-approved-incar-v1", "applied_at":utc_now(), "source_sha256":original_sha,
             "report_sha256":hashlib.sha256(report_bytes).hexdigest(), "selected":selected,
             "revised_sha256":hashlib.sha256(revised.encode()).hexdigest()}
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out.parent, prefix=".iface-incar-") as tmp:
        stage = Path(tmp) / "revised"
        stage.mkdir(mode=0o700)
        (stage/"INCAR").write_bytes(revised.encode("utf-8"))
        (stage/"changes.json").write_text(json.dumps(audit, ensure_ascii=False, indent=2)+"\n", encoding="utf-8")
        stage.rename(out)
    return {"directory":str(out), "new_incar":str(out/"INCAR"), "audit":str(out/"changes.json"), "selected":keys}
