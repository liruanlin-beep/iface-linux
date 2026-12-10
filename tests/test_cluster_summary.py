import argparse
import csv
import contextlib
import io
import math
import tempfile
import unittest
from pathlib import Path

from app.cluster_summary import display_summary, register


class ClusterSummaryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.parser = argparse.ArgumentParser()
        register(self.parser.add_subparsers(required=True))

    def write(self, path, text):
        path = self.root / path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def summary(self, *args):
        options = self.parser.parse_args(["summary", str(self.root), *args])
        return options.handler(options)

    def test_input_fixtures_pruned_trees_and_unfinished_output(self):
        self.write("library/POSCAR", "structure")
        for name in (".git", ".venv", "__pycache__", "cache"):
            self.write(f"{name}/OUTCAR", "irrelevant")
        self.write("planned/POSCAR", "structure")
        self.write("planned/INCAR", "ENCUT = 450")
        self.write("empty/OUTCAR", "")
        self.write("interrupted/OSZICAR", " 2 F= -4.3 E0= -4.1 d E = -0.21\n")
        data = self.summary()
        self.assertEqual(data["count"], 3)
        self.assertFalse(data["scan_errors"])
        self.assertEqual([(r["path"], r["status"]) for r in data["rows"]],
                         [("empty", "empty_output"), ("interrupted", "output_present"), ("planned", "inputs_only")])
        observed = data["rows"][1]
        self.assertEqual((observed["ionic_step"], observed["energy_ev"]), (2, -4.1))
        self.assertIn("OSZICAR E0", observed["energy_source"])

    def test_energy_sources_termination_and_error_evidence_are_independent(self):
        self.write("OSZICAR", " DAV: 3 -10.6 -0.1\n 1 F= -9.5 E0= -9.3 d E = -0.2\n")
        self.write("OUTCAR", " free energy TOTEN = -9.51 eV\nGeneral timing and accounting informations for this job:\n")
        row = self.summary()["rows"][0]
        self.assertEqual((row["path"], row["status"], row["energy_ev"]), (".", "finished", -9.51))
        self.assertIn("OUTCAR TOTEN", row["energy_source"])
        self.assertTrue(row["timing_footer"])
        self.assertFalse(row["ionic_accuracy_reached"])
        self.assertEqual(row["electronic_step"], 3)
        self.write("vasp.out", "WARNING: verify input\nBRMIX: very serious problems\n")
        row = self.summary()["rows"][0]
        self.assertEqual(row["status"], "error_detected")
        self.assertIn("BRMIX", row["errors"])
        self.assertIn("verify input", row["warnings"][0])

    def test_csv_handles_relative_paths_and_refuses_overwrite(self):
        self.write("a,b/OUTCAR", " reached required accuracy - stopping structural energy minimisation\n")
        destination = self.root / "table.csv"
        self.summary("--csv", str(destination))
        with destination.open(newline="", encoding="utf-8") as stream:
            row = next(csv.DictReader(stream))
        self.assertEqual(row["path"], "a,b")
        self.assertEqual(row["ionic_accuracy_reached"], "True")
        original = destination.read_bytes()
        with self.assertRaises(FileExistsError):
            self.summary("--csv", str(destination))
        self.assertEqual(original, destination.read_bytes())

    def test_reports_only_the_bounded_tail(self):
        self.write("OUTCAR", "ERROR: earlier segment\n" + "a" * (2 * 1024 * 1024) + "\n free energy TOTEN = -5 eV\n")
        row = self.summary()["rows"][0]
        self.assertEqual(row["energy_ev"], -5)
        self.assertFalse(row["errors"])

    def test_native_vasp_force_blocks_and_md_steps(self):
        header = " POSITION                                  TOTAL-FORCE (eV/Angst)\n -----------------------------\n"
        self.write("OUTCAR", header + " 0.0 0.0 0.0 0.10 -0.2 0.2\n -----------------------------\n"
                   + header + " 0.0 0.0 0.0 2.0 4.0 1.0\n")
        self.write("OSZICAR", " 6 T= 300. E= -.1034E+02 F= -.107E+02 E0= -.109E+02 EK= .1032E+00 SP= .00E+00\n")
        row = self.summary()["rows"][0]
        self.assertAlmostEqual(row["max_force_ev_a"], 0.3)
        self.assertEqual((row["ionic_step"], row["energy_ev"]), (6, -10.9))
        self.assertTrue(row["energy_source"].startswith("OSZICAR E0"))

    def test_complete_geometry_priority_and_independent_energies(self):
        poscar = "actual cell\n1\n2 0 0\n1 3 0\n0 1 4\nAl O Al\n1 2 1\nSelective dynamics\nDirect\n"
        coords = "0 0 0 T T F\n" * 4
        self.write("POSCAR", poscar + coords)
        self.write("CONTCAR", poscar.replace("1 3 0", "1 4 0") + coords)
        self.write("OSZICAR", " 2 F= -11 E0= -10.6 d E = -.3\n")
        self.write("OUTCAR", " Iteration 2(  3)\n aborting loop because EDIFF is reached\n"
                   " free energy TOTEN = -11.2 eV\n energy without entropy= -10  energy(sigma->0) = -10.8\n"
                   " General timing and accounting informations for this job:\n")
        row = self.summary("--json")["rows"][0]
        self.assertEqual((row["formula"], row["atom_count"], row["area_ab_angstrom2"]), ("Al2O2", 4, 8))
        self.assertEqual((row["structure_source"], row["energy_stage"]), ("CONTCAR", "completed_output"))
        self.assertEqual((row["toten_ev"], row["toten_ev_per_atom"]), (-11.2, -2.8))
        self.assertEqual((row["sigma0_ev"], row["sigma0_ev_per_atom"]), (-10.8, -2.7))
        self.assertEqual(row["sigma0_source"], "OUTCAR energy(sigma->0)")
        self.assertTrue(row["electronic_ediff_reached"])
        for incomplete in ("", poscar + coords.rsplit("0 0 0", 1)[0], poscar + ("0 0 0\n" * 4)):
            with self.subTest(incomplete=incomplete[:12]):
                self.write("CONTCAR", incomplete)
                self.assertEqual(self.summary()["rows"][0]["structure_source"], "POSCAR")
                self.assertEqual(self.summary()["rows"][0]["area_ab_angstrom2"], 6)

    def test_cartesian_component_scales_and_negative_target_volume(self):
        # a=(1,0,1), b=(0,1,0); component and row scaling have different results.
        base = "tilted\n{}\n1 0 1\n0 1 0\n0 0 1\nAl\n1\nCartesian\n0 0 0\n"
        self.write("INCAR", "")
        self.write("POSCAR", base.format("2 3 4"))
        row = self.summary()["rows"][0]
        self.assertAlmostEqual(row["area_ab_angstrom2"], math.sqrt(180))
        self.assertIsNone(row["toten_ev"])
        self.assertEqual(row["energy_stage"], "unavailable")
        self.write("POSCAR", base.format("-8"))
        self.assertAlmostEqual(self.summary()["rows"][0]["area_ab_angstrom2"], 4 * math.sqrt(2))

    def test_outcar_only_metadata_and_absent_structure(self):
        outcar = (" VRHFIN =Al: p\n VRHFIN =O: p\n ions per type =  2  3\n NIONS = 5\n"
                  " direct lattice vectors                 reciprocal lattice vectors\n"
                  " 2 0 0   1 0 0\n 1 3 0   0 1 0\n 0 0 5   0 0 1\n"
                  " free energy TOTEN = -15 eV\n")
        self.write("OUTCAR", outcar)
        row = self.summary()["rows"][0]
        self.assertEqual((row["formula"], row["atom_count"], row["area_ab_angstrom2"]), ("Al2O3", 5, 6))
        self.assertEqual((row["structure_source"], row["toten_ev_per_atom"]), ("OUTCAR", -3))
        self.assertEqual(row["energy_stage"], "latest_partial")
        self.write("OUTCAR", "free energy TOTEN = -15 eV\n")
        row = self.summary()["rows"][0]
        self.assertIsNone(row["formula"])
        self.assertIsNone(row["toten_ev_per_atom"])
        self.assertEqual(row["toten_ev"], -15)

    def test_legacy_poscar_and_changed_inputs_do_not_guess_species(self):
        geometry = "title is arbitrary\n1\n1 0 0\n0 1 0\n0 0 4\n"
        self.write("INCAR", "")
        self.write("CONTCAR", geometry + "2\nDirect\n0 0 0\n0 0 .5\n")
        self.write("POSCAR", geometry + "Al\n2\nDirect\n0 0 0\n0 0 .5\n")
        row = self.summary()["rows"][0]
        self.assertEqual((row["formula"], row["composition_source"], row["structure_source"]), ("Al2", "POSCAR", "CONTCAR"))
        self.write("OUTCAR", " VRHFIN =Cu: s\n ions per type = 2\n NIONS = 2\n free energy TOTEN = -6\n")
        self.assertEqual(self.summary()["rows"][0]["formula"], "Cu2")
        self.write("OUTCAR", " NIONS = 5\n free energy TOTEN = -15\n")
        row = self.summary()["rows"][0]
        self.assertEqual((row["atom_count"], row["formula"], row["toten_ev_per_atom"]), (5, None, -3))
        self.assertIsNone(row["area_ab_angstrom2"])

    def test_terminal_csv_and_oszicar_fallback_do_not_label_e0_as_toten(self):
        self.write("POSCAR", "test\n1\n2 0 0\n1 3 0\n0 0 9\nAl\n2\nDirect\n0 0 0\n0 0 .5\n")
        self.write("OSZICAR", " 1 F= -3.8 E0= -3.7 d E = -0.2\n")
        target = self.root / "data.csv"
        results = self.summary("--csv", str(target))
        row = results["rows"][0]
        self.assertEqual((row["energy_ev"], row["sigma0_ev_per_atom"], row["sigma0_source"]), (-3.7, -1.85, "OSZICAR E0"))
        self.assertIsNone(row["toten_ev"])
        with target.open(newline="", encoding="utf-8") as stream:
            csv_row = next(csv.DictReader(stream))
        self.assertEqual((csv_row["formula"], csv_row["sigma0_source"], csv_row["toten_ev"]), ("Al2", "OSZICAR E0", ""))
        with contextlib.redirect_stdout(io.StringIO()) as captured:
            display_summary(results)
        self.assertIn("a×b", captured.getvalue())
        self.assertIn("eV/atom", captured.getvalue())
        self.assertIn("latest recorded energy (run incomplete)", captured.getvalue())
        self.assertNotIn("TOTEN", captured.getvalue())

    def test_stale_oszicar_record_and_mismatched_contcar(self):
        base = "cell\n1\n1 0 0\n0 1 0\n0 0 5\nAl\n"
        self.write("POSCAR", base + "2\nDirect\n0 0 0\n0 0 .5\n")
        self.write("CONTCAR", base + "1\nDirect\n0 0 0\n")
        self.write("OSZICAR", "1 F= -9 E0= -8.9 d E = -1\n")
        self.write("OUTCAR", "NIONS = 2\nfree energy TOTEN = -10\n")
        row = self.summary()["rows"][0]
        self.assertEqual(row["structure_source"], "POSCAR")
        self.assertIsNone(row["sigma0_ev"])
        self.write("OSZICAR", "2 F= -10.000001 E0= -9.9 d E = -1\n")
        self.assertAlmostEqual(self.summary()["rows"][0]["sigma0_ev"], -9.9)
