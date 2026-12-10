# Structure tools and scientific analysis

These commands run without a graphical display. The numbered menu shows a terminal projection and coordinates. `view --image` renders a structure through the non-interactive Matplotlib backend.

## View, select and measure

```bash
./iface view examples/Al/POSCAR --image al-cell.png
./iface view examples/Al/POSCAR --element Al --z 0 0.5
./iface measure examples/Al/POSCAR 1 2 --periodic
./iface measure examples/Al/POSCAR 1 2 3
./iface measure examples/Al/POSCAR 1 2 3 4
```

Atom IDs begin at 1. The a–b terminal projection uses fractional coordinates. A plus sign marks projected overlap in a character cell. Combine `--indices`, `--element`, Cartesian `--x/--y/--z` ranges (Å), or `--layer HEIGHT TOL`. Layer heights use the normal to the first two cell vectors, oriented toward the third. The JSON result includes site coordinates and selective-dynamics flags. Use `--azimuth` and `--elevation` for PNG, SVG or PDF exports.

Two, three or four atom IDs return a distance (Å), angle (degrees), or signed dihedral (degrees). `--periodic` uses the nearest image for each successive pair.

## Convert and edit

```bash
./iface convert examples/Al/POSCAR --out Al.cif
./iface convert Al.cif --out Al-cart.vasp --cartesian
./iface edit examples/Al/POSCAR --supercell 2 2 1 --out supercell.vasp
./iface edit supercell.vasp --replace Mg --indices 1 --out Al-Mg.vasp
./iface edit Al-Mg.vasp --vacancy --indices 2 --out vacancy.vasp
./iface edit slab.vasp --vacuum 12 --out slab-vac.vasp
./iface edit slab-vac.vasp --fix-bottom 2 --layer-tolerance 0.25 --out fixed.vasp
./iface edit fixed.vasp --add H 0.5 0.5 0.7 --fractional --out adsorbate.vasp
```

Each edit writes a new structure. Atom replacements, vacancies and constraints require a selection or `--all`. Vacuum is measured on each side and the slab is centered. Make a slab contiguous across the periodic boundary before adjusting its vacuum. Inspect the resulting site order before preparing potentials. Use POSCAR to preserve selective-dynamics flags; CIF does not encode those VASP constraints.

## Surface energies, PDOS and charge differences

```bash
./iface surface-energy --slab-energy -48 --bulk-energy-per-atom -3.5 --atoms 16 --area 32 --surfaces 2
./iface pdos results/pdos/vasprun.xml --out export-pdos
./iface charge-diff interface/CHGCAR substrate/CHGCAR film/CHGCAR --out export-charge
```

The surface energy is `(E_slab − N × E_bulk_per_atom) / (n_surfaces × A)`, with single-face area A in Å². Results include eV/Å² and J/m². Two inequivalent surfaces give an average; nonstoichiometric surfaces require appropriate chemical potentials. The sample values illustrate the syntax.

PDOS export requires `vasprun.xml` with projected densities (for example, from `LORBIT=11`). Energies are relative to the Fermi level. Plots display spin-down DOS below the horizontal axis, while the spreadsheet retains its density values. Outputs include PNG, TIFF, PDF, SVG and XLSX.

Charge differencing subtracts the isolated substrate density and then the isolated film density from the interface density. All three systems need a common origin, fragment positions, cell, FFT grid, calculation settings and potentials. Outputs include `CHGCAR_diff`, profiles, slices, spreadsheets, a full-grid NPZ and an integrated charge. For an inclined c vector, use its projection on the a×b normal when converting heights into normal distances. `--full-grid-excel` adds individual grid points to the workbook.
