import argparse
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from app.cluster_prepare import MANIFEST, register, validate_poscar, verify_prepared


class ClusterPrepareTests(unittest.TestCase):
    def setUp(self):
        environment = patch.dict(os.environ, {"IFACE_POTCAR_ROOT": "", "IFACE_SLURM_SCRIPT": ""})
        environment.start()
        self.addCleanup(environment.stop)
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.out = self.root / "space in name"
        self.source = self.root / "CONTCAR"
        self.source.write_bytes((
            "test\r\n1\r\n3 0 0\r\n1 3 0\r\n0 0 4\r\nFe Al Fe\r\n1 2 1\r\nSelective dynamics\r\n"
            "Direct\r\n0 0 0 T T F\r\n.5 .5 0 F T T\r\n0 .5 .5 T T T\r\n.5 0 .5 F F F\r\n"
        ).encode())
        self.library = self.root / "library"
        for variant in ("Fe", "Fe_pv", "Al"):
            folder = self.library / variant
            folder.mkdir(parents=True)
            (folder / "POTCAR").write_text("fixture " + variant + "\nVRHFIN =" + variant.split("_")[0] + ":\n", encoding="ascii")
        self.parser = argparse.ArgumentParser()
        register(self.parser.add_subparsers())

    def prepare(self, *options):
        args = self.parser.parse_args(["prepare", str(self.source), "--out", str(self.out), *map(str, options)])
        return args.handler(args)

    def test_draft_keeps_structure_and_flags_and_blocks_launch_without_potcar(self):
        original = self.source.read_bytes()
        result = self.prepare("--preset", "surface_interface_relax")
        self.assertFalse(result["potcar_included"])
        self.assertTrue(result["warnings"])
        self.assertEqual(result["mesh"], [5, 5, 1])
        self.assertFalse((self.out / "POTCAR").exists())
        self.assertEqual((self.out / "POSCAR").read_bytes(), original.replace(b"\r\n", b"\n"))
        self.assertEqual(self.source.read_bytes(), original)
        self.assertIn("MAGMOM = 1*5 2*1 1*5", (self.out / "INCAR").read_text())
        if shutil.which("sh") and not str(self.out.drive):  # Native POSIX path semantics
            run = subprocess.run(["sh", str(self.out / "Svasp.sh")], capture_output=True, text=True)
            self.assertEqual(run.returncode, 2)
            self.assertIn("Missing input: POTCAR", run.stderr)

    def test_potential_variants_in_order_and_rerun_preserves_results(self):
        options = ["--potcar-root", self.library, "--potentials", "Fe_pv", "Al", "Fe", "--mesh", "3", "3", "1",
                   "--vasp-command", "mpirun -np 2 '/opt/vasp build/vasp_std'"]
        self.assertFalse(self.prepare(*options)["reused"])
        manifest = verify_prepared(self.out)
        self.assertEqual(manifest["launcher"], "local")
        self.assertIn("exec mpirun -np 2 '/opt/vasp build/vasp_std'", (self.out / "Svasp.sh").read_text())
        self.assertEqual((self.out / "POTCAR").read_text().splitlines()[::2], ["fixture Fe_pv", "fixture Al", "fixture Fe"])
        (self.out / "OUTCAR").write_text("results", encoding="ascii")
        self.assertTrue(self.prepare(*options)["reused"])
        self.assertEqual((self.out / "OUTCAR").read_text(), "results")
        with self.assertRaisesRegex(ValueError, "different inputs"):
            self.prepare(*options, "--preset", "static")
        (self.out / "INCAR").write_text("updated", encoding="ascii")
        with self.assertRaisesRegex(ValueError, "modified: INCAR"):
            self.prepare(*options)
        self.assertEqual((self.out / "INCAR").read_text(), "updated")

    def test_concurrent_prepares_share_one_immutable_result(self):
        with ThreadPoolExecutor(2) as pool:
            runs = list(pool.map(lambda _: self.prepare(), range(2)))
        self.assertEqual(sorted(r["reused"] for r in runs), [False, True])
        self.assertEqual(verify_prepared(self.out)["preset"], "bulk_relax")

    def test_preserves_slurm_site_script_variables_and_directives(self):
        script = self.root / "site.sh"
        script.write_bytes(b'#!/bin/bash\r\n#SBATCH -n 4\r\n# site\r\n"$MPIRUN" -np 4 "$VASP"\r\n')
        self.prepare("--launcher", "slurm", "--script", script, "--preset", "pdos")
        result = (self.out / "Svasp.sh").read_bytes()
        self.assertTrue(result.startswith(b"#!/bin/bash\n#SBATCH -n 4\n"))
        self.assertIn(b'"$MPIRUN" -np 4 "$VASP"', result)
        self.assertIn(b"POTCAR CHGCAR", result)
        self.assertNotIn(b"\r", result)
        self.assertEqual(verify_prepared(self.out)["launcher"], "slurm")

    def test_bad_or_missing_dataset_does_not_publish(self):
        (self.library / "Fe" / "POTCAR").write_text("VRHFIN =Co:\n", encoding="ascii")
        with self.assertRaisesRegex(ValueError, "does not match"):
            self.prepare("--potcar-root", self.library)
        with self.assertRaisesRegex(ValueError, "Missing POTCAR"):
            self.prepare("--potcar-root", self.library, "--potentials", "Fe_sv", "Al", "Fe_pv")
        self.assertFalse(self.out.exists())
        with self.assertRaisesRegex(ValueError, "library directory does not exist"):
            self.prepare("--potcar-root", self.root / "absent", "--potentials", "Fe", "Al", "Fe")

    def test_overrides_are_recorded_and_mesh_validation_uses_effective_ismear(self):
        with self.assertRaisesRegex(ValueError, "four k-points"):
            self.prepare("--preset", "static", "--mesh", 1, 1, 1)
        self.prepare("--preset", "static", "--mesh", 1, 1, 1, "--set", "ismear=0", "--set", "ENCUT=345")
        self.assertEqual(verify_prepared(self.out)["incar_overrides"], {"ISMEAR": "0", "ENCUT": "345"})
        self.assertIn("ENCUT = 345\n", (self.out / "INCAR").read_text())
        self.assertIn("ISMEAR = 0\n", (self.out / "INCAR").read_text())

    def test_rejects_multiple_assignments_and_empty_or_multiline_overrides(self):
        for option in ["=1", "1BAD=3", "NSW=", "NSW=1\nISIF=3", "FOO=3;ISIF=1", "NSW=2#x",
                       "ENCUT=4!x", "ENCUT=3=4", "A B=4", "ENCUT=44\r"]:
            with self.subTest(option=option):
                with self.assertRaisesRegex(ValueError, "--set"):
                    self.prepare("--set", option)
        self.assertFalse(self.out.exists())

    def test_neb_override_checks_each_image_and_icharg_override_uses_effective_value(self):
        self.prepare("--preset", "neb", "--set", "IMAGES=3", "--set", "ICHARG=11")
        script = (self.out / "Svasp.sh").read_text()
        self.assertIn('while [ "$i" -le 4 ]', script)
        self.assertIn("POTCAR CHGCAR", script)
        self.out = self.root / "fresh-pdos"
        result = self.prepare("--preset", "pdos", "--set", "ICHARG=2")
        self.assertNotIn("CHGCAR", (self.out / "Svasp.sh").read_text())
        self.assertFalse(any("CHGCAR" in w for w in result["warnings"]))

    def test_env_defaults_and_explicit_parameters_have_precedence(self):
        script = self.root / "site.sh"
        script.write_text("#!/bin/bash\n#SBATCH -n 4\nsite_vasp\n", encoding="ascii")
        with patch.dict(os.environ, IFACE_POTCAR_ROOT=str(self.library), IFACE_SLURM_SCRIPT=str(script)):
            self.assertTrue(self.prepare("--launcher", "slurm")["potcar_included"])
            self.assertIn("site_vasp", (self.out / "Svasp.sh").read_text())
            self.out = self.root / "other"
            self.prepare("--launcher", "slurm", "--vasp-command", "srun vasp_std")
            self.assertNotIn("site_vasp", (self.out / "Svasp.sh").read_text())
            self.out = self.root / "explicit"
            with self.assertRaisesRegex(ValueError, "library directory does not exist"):
                self.prepare("--potcar-root", self.root / "absent")

    def test_rejects_bad_coordinate_count_and_refuses_unrelated_directory(self):
        self.source.write_text(self.source.read_text().replace("1 2 1", "1 2 3"), encoding="ascii")
        with self.assertRaisesRegex(ValueError, "fewer sites"):
            self.prepare()
        self.assertFalse(self.out.exists())
        self.out.mkdir()
        old = self.out / "POSCAR"
        old.write_text("previous calculation", encoding="ascii")
        with self.assertRaisesRegex(ValueError, "existing calculation"):
            self.prepare()
        self.assertEqual(old.read_text(), "previous calculation")

    def test_validation_rejects_bad_scales_flags_and_manifest_paths(self):
        original = self.source.read_text()
        for old, new in [("test\n1", "test\n0"), ("3 0 0", "0 0 0"), ("T T F", "T T X"),
                         ("0 .5 .5", "NaN .5 .5"), ("Fe Al Fe", "3 1")]:
            with self.subTest(old=old):
                self.source.write_text(original.replace(old, new), encoding="ascii")
                with self.assertRaises(ValueError):
                    validate_poscar(self.source)
        self.source.write_text(original, encoding="ascii")
        self.prepare()
        record = verify_prepared(self.out)
        record["files"]["../unrelated"] = "00" * 32
        (self.out / MANIFEST).write_text(json.dumps(record), encoding="ascii")
        with self.assertRaisesRegex(ValueError, "file list"):
            verify_prepared(self.out)


if __name__ == "__main__":
    unittest.main()
