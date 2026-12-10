import argparse
from pathlib import Path
import tempfile
import unittest

from app.terminal_science import register


POSCAR = """reference
1
10 0 0
1 10 0
2 0 10
Al O
3 1
Selective dynamics
Direct
0.05 0.1 0.2 F T F
0.95 0.1 0.2 T T T
0.05 0.3 0.2 T T T
0.05 0.3 0.4 T T T
"""


class TerminalScienceTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.source = self.root / "POSCAR"
        self.source.write_text(POSCAR)
        self.parser = argparse.ArgumentParser()
        register(self.parser.add_subparsers(required=True))

    def invoke(self, *values):
        args = self.parser.parse_args(list(map(str, values)))
        return args.handler(args)

    def test_load_select_and_image_without_display(self):
        output = self.root / "lattice.png"
        r = self.invoke("view", self.source, "--element", "Al", "--layer", "2", ".01", "--image", output)
        self.assertEqual(r["selected_count"], 3)
        self.assertEqual(len(r["preview"]["lines"]), 10)
        self.assertEqual(r["sites"][0]["movable_axes"], [False,True,False])
        self.assertTrue(output.read_bytes().startswith(b"\x89PNG"))
        with self.assertRaises(FileExistsError):
            self.invoke("view", self.source, "--image", output)

    def test_convert_preserves_poscar_flags_and_refuses_data_loss(self):
        dest = self.root / "CONTCAR"
        self.invoke("convert", self.source, "--out", dest, "--cartesian")
        self.assertIn("cartesian", dest.read_text().lower())
        self.assertEqual(self.invoke("view",dest)["sites"][0]["movable_axes"],[False,True,False])
        with self.assertRaises(FileExistsError):
            self.invoke("convert", self.source, "--out", self.source)
        cif = self.root / "model.cif"
        self.assertTrue(self.invoke("convert", self.source, "--out", cif)["warnings"])
        self.assertEqual(self.invoke("view",cif)["atom_count"],4)
        self.assertEqual(self.source.read_text(),POSCAR)

    def test_selection_vacancy_substitution_and_adsorbate(self):
        dest = self.root / "altered.vasp"
        self.invoke("edit", self.source, "--out", dest, "--indices", "1", "--replace", "Mg")
        site = self.invoke("view", dest, "--element","Mg")["sites"][0]
        self.assertEqual((site["id"],site["movable_axes"]),(1,[False,True,False]))
        vacancy = self.root / "vacancy"
        self.invoke("edit", dest, "--out", vacancy, "--indices","3", "--vacancy")
        added = self.root / "adsorbate"
        self.invoke("edit", vacancy, "--out", added, "--add", "H", ".3", ".3", ".9", "--fractional")
        self.assertEqual(self.invoke("view", added, "--element","H")["sites"][0]["movable_axes"],[True]*3)
        with self.assertRaises(ValueError):
            self.invoke("edit", self.source, "--out", self.root/"bad", "--vacancy")

    def test_supercell_fix_and_oblique_slab_vacuum(self):
        expanded = self.root / "big"
        self.assertEqual(self.invoke("edit", self.source, "--out", expanded,"--supercell",2,1,1)["atom_count"],8)
        fixed = self.root / "bottom"
        self.invoke("edit", self.source, "--out", fixed, "--fix-bottom",1)
        sites = self.invoke("view",fixed)["sites"]
        self.assertEqual([r["movable_axes"] for r in sites],[[False]*3]*3+[[True]*3])
        vacuum = self.root / "vacuum"
        self.invoke("edit", fixed, "--out", vacuum, "--vacuum", 9)
        r = self.invoke("view",vacuum)
        zs = [site["cartesian_angstrom"][2] for site in r["sites"]]
        self.assertAlmostEqual(min(zs),9)
        self.assertAlmostEqual(r["cell_angstrom"][2][2]-max(zs),9)
        self.assertAlmostEqual(r["cell_angstrom"][2][0],2)

    def test_periodic_measurements_and_invalid_sites(self):
        self.assertAlmostEqual(self.invoke("measure",self.source,1,2)["value"],9)
        self.assertAlmostEqual(self.invoke("measure",self.source,1,2,"--periodic")["value"],1)
        self.assertGreater(self.invoke("measure",self.source,2,1,3)["value"], 80)
        raw = self.invoke("measure",self.source,2,1,3,4)
        from pymatgen.core import Structure
        self.assertAlmostEqual(raw["value"],Structure.from_file(self.source).get_dihedral(1,0,2,3))
        with self.assertRaises(ValueError):
            self.invoke("measure",self.source,0,2)

    def test_surface_energy(self):
        r = self.invoke("surface-energy","--slab-energy",-10,"--bulk-energy-per-atom",-3,
                        "--atoms",4,"--area",10)
        self.assertAlmostEqual(r["energy_ev_per_angstrom2"],.1)
        with self.assertRaises(ValueError):
            self.invoke("surface-energy","--slab-energy","nan","--bulk-energy-per-atom",-3,
                        "--atoms",4,"--area",10)

    def test_real_charge_file_pipeline_and_exclusive_output(self):
        from pymatgen.core import Structure
        from pymatgen.io.vasp.outputs import Chgcar
        import numpy as np
        from zipfile import ZipFile
        model = Structure.from_file(self.source)
        inputs = []
        for n,value in enumerate((3.5,1,2)):
            path = self.root/f"charge{n}"
            Chgcar(model, {"total": np.full((2,2,2), value)}).write_file(path)
            inputs.append(path)
        out = self.root / "charge-plots"
        r = self.invoke("charge-diff", *inputs, "--out", out, "--full-grid-excel")
        self.assertAlmostEqual(r["report"]["electron_difference"],.5)
        self.assertTrue(all(Path(file).is_file() for file in r["files"].values()))
        with ZipFile(r["files"]["excel"]) as archive:
            self.assertIn(b"FullGrid",archive.read("xl/workbook.xml"))
        with self.assertRaises(FileExistsError):
            self.invoke("charge-diff",*inputs,"--out",out)

    def test_pdos_export_from_vasp_xml(self):
        source = self.root/"vasprun.xml"
        source.write_text("""<modeling>
<generator><i name="version" type="string">6.4</i></generator><incar/>
<parameters><i name="NELM" type="int">60</i></parameters>
<atominfo><array name="atoms"><set><rc><c>Al</c><c>1</c></rc></set></array></atominfo>
<structure name="initialpos"><crystal><varray name="basis"><v>4 0 0</v><v>0 4 0</v><v>0 0 4</v>
</varray></crystal><varray name="positions"><v>0 0 0</v></varray></structure>
<calculation><scstep><energy><i name="e_fr_energy">-1</i></energy></scstep>
<dos><i name="efermi">2.0</i>
<total><array><set><set comment="spin 1"><r>1.0 .1 0</r><r>2.0 1 .2</r><r>3.0 .2 1</r>
</set></set></array></total>
<partial><array><field>energy</field><field>s</field><set><set comment="ion 1"><set comment="spin 1">
<r>1.0 .1</r><r>2.0 1.0</r><r>3.0 .2</r></set></set></set></array></partial>
</dos></calculation></modeling>""")
        out = self.root/"pdos-plots"
        r = self.invoke("pdos", source, "--out",out)
        self.assertEqual(set(r["files"]), {"png","tiff","pdf","svg","excel"})
        self.assertIn("Al", r["channels"])
        self.assertEqual(r["fermi_energy_ev"], 2)
        self.assertTrue(all(Path(p).is_file() for p in r["files"].values()))
        source.write_text("<broken>")
        with self.assertRaises(ValueError):
            self.invoke("pdos",source,"--out",self.root/"badxml")
        self.assertFalse((self.root/"badxml").exists())
