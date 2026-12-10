"""Read cell composition and the a–b cross section without loading PAW datasets."""

import math
import re

from app.core.result_analysis import _determinant, _oriented_area


def _lattice_area(vectors, scales=(1.0,)):
    volume = abs(_determinant(vectors))
    if not math.isfinite(volume) or volume == 0 or not all(map(math.isfinite, scales)):
        raise ValueError("Singular or non-finite cell")
    if len(scales) == 1 and scales[0] != 0:
        factor = scales[0] if scales[0] > 0 else (-scales[0] / volume) ** (1 / 3)
        scales = [factor] * 3
    elif len(scales) != 3 or min(scales) <= 0:
        raise ValueError("Invalid scale")
    a, b = [[v * s for v, s in zip(row, scales)] for row in vectors[:2]]
    area, _ = _oriented_area(a, b)
    if not math.isfinite(area):
        raise ValueError("Non-finite cell area")
    return area


def _symbols(labels):
    elements = []
    for label in labels:
        match = re.fullmatch(r"([A-Z][a-z]?)(?:_[A-Za-z0-9]+)?", label)
        if not match:
            return None
        elements.append(match[1])
    return elements


def _formula(elements, counts):
    if not elements or len(elements) != len(counts):
        return None
    composition = {}
    for element, count in zip(elements, counts):
        composition[element] = composition.get(element, 0) + count
    return "".join(el + (str(n) if n != 1 else "") for el, n in composition.items() if n)


def _read_structure(path):
    def fields():
        return next(stream).partition("!")[0].split()

    with path.open(encoding="utf-8-sig", errors="replace") as stream:
        next(stream)  # VASP 4 titles are arbitrary and need not identify the species.
        scales = [float(x) for x in fields()]
        vectors = [[float(x) for x in fields()[:3]] for _ in range(3)]
        area = _lattice_area(vectors, scales)
        header = fields()
        legacy = header and all(s.isdecimal() for s in header)
        elements = None if legacy else _symbols(header)
        counts = [int(x) for x in (header if legacy else fields())]
        if not counts or min(counts) < 0 or sum(counts) == 0 or (not legacy and len(header) != len(counts)):
            raise ValueError("Invalid species counts")
        mode = fields()[0].lower()
        selective = mode.startswith("s")
        if selective:
            mode = fields()[0].lower()
        if mode[:1] not in ("c", "k", "d"):
            raise ValueError("Missing coordinate mode")
        for _ in range(sum(counts)):
            site = fields()
            if len(site) < 3 or not all(math.isfinite(float(x)) for x in site[:3]):
                raise ValueError("Invalid site coordinates")
            if selective and (len(site) < 6 or any(x.upper() not in ("T", "F") for x in site[3:6])):
                raise ValueError("Invalid selective flags")
    return counts, elements, area


def _outcar_geometry(directory, tail):
    # Type/count records are in the header; the latest complete cell is near the ionic output.
    outcar = directory / "OUTCAR"
    header = ""
    if outcar.is_file() and not outcar.is_symlink():
        with outcar.open("rb") as stream:
            header = stream.read(512 * 1024).decode("utf-8", errors="replace")
    match = re.search(r"(?m)^\s*ions per type\s*=\s*([0-9]+(?:[ \t]+[0-9]+)*)", header)
    counts = [int(x) for x in match[1].split()] if match else []
    labels = re.findall(r"\bVRHFIN\s*=\s*([A-Z][a-z]?)\s*:", header)
    nions = re.search(r"\bNIONS\s*=\s*(\d+)", header)
    n = (int(nions[1]) if nions else sum(counts)) or None
    if n != sum(counts):
        counts = []
    area = None
    for block in re.finditer(r"direct lattice vectors[^\n]*\n((?:[^\n]+\n){2}[^\n]+)", tail, re.I):
        try:
            area = _lattice_area([[float(x) for x in row.split()[:3]] for row in block[1].splitlines()])
        except (ValueError, IndexError, OverflowError):
            continue
    return counts, labels[:len(counts)], n, area


def structure_metadata(directory, files, outcar_tail):
    # Complete conventional outputs take priority. Do not follow sibling links from an AI workspace.
    out_counts, out_symbols, out_n, out_area = _outcar_geometry(directory, outcar_tail)
    out_formula = _formula(out_symbols, out_counts)
    structures = {}
    for name in ("CONTCAR", "POSCAR"):
        path = directory / name
        if name in files and not path.is_symlink() and path.is_file():
            try:
                candidate = _read_structure(path)
                if out_n is None or sum(candidate[0]) == out_n:
                    structures[name] = candidate
            except (ValueError, IndexError, StopIteration, OSError, OverflowError):
                pass
        if name in structures and (structures[name][1] or out_formula):
            break
    if structures:
        source, (counts, symbols, area) = next(iter(structures.items()))
        composition_source = source
        if not symbols and "POSCAR" in structures and structures["POSCAR"][0] == counts:
            symbols = structures["POSCAR"][1]
            composition_source = "POSCAR"
        n, formula = sum(counts), _formula(symbols, counts)
        # OUTCAR identifies the PAW species actually used, even if the POSCAR title/labels disagree.
        if out_formula:
            formula, composition_source = out_formula, "OUTCAR"
    else:
        n, area, formula = out_n, out_area, out_formula
        source = "OUTCAR" if n or area is not None else None
        composition_source = source
    return {"formula": formula, "atom_count": n, "area_ab_angstrom2": area, "structure_source": source,
            "composition_source": composition_source if formula else None}
