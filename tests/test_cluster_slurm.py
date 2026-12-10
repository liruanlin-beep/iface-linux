import subprocess
import json
import tempfile
import unittest
from argparse import Namespace
from pathlib import Path
from unittest.mock import patch

from app.cluster_slurm import check_inputs, submit_slurm
from app.cluster_resources import core_count, mpi_script


class ClusterSlurmTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        source = Path(__file__).resolve().parents[1] / "examples/Al/POSCAR"
        (self.root / "POSCAR").write_bytes(source.read_bytes())
        for name, value in {
            "INCAR": "ENCUT = 520\n",
            "KPOINTS": "mesh\n0\nGamma\n5 5 5\n0 0 0\n",
            "POTCAR": "VRHFIN =Al: fixture\n",
            "Svasp.sh": "#!/bin/bash\n#SBATCH --ntasks=1\nsrun vasp_std\n",
        }.items():
            (self.root / name).write_bytes(value.encode())

    def test_explicit_mesh_and_windows_script_are_rejected(self):
        (self.root / "KPOINTS").write_bytes(b"explicit\n4\nCartesian\n1 1 1\n")
        script = self.root / "Svasp.sh"
        script.write_bytes(script.read_bytes().replace(b"\n", b"\r\n"))
        report = check_inputs(self.root)
        self.assertFalse(report["ok"])
        self.assertEqual(report["atom_count"], 4)
        self.assertTrue(any("LF" in err for err in report["errors"]))
        self.assertTrue(any("Gamma" in err for err in report["errors"]))

    def test_pdos_requires_charge_density(self):
        (self.root / "INCAR").write_bytes(b"ICHARG = 11\n")
        self.assertFalse(check_inputs(self.root)["ok"])
        (self.root / "CHGCAR").write_bytes(b"fixture")
        self.assertTrue(check_inputs(self.root)["ok"])

    @patch("app.cluster_slurm.shutil.which", side_effect=lambda name: "sbatch" if name == "sbatch" else None)
    @patch("app.cluster_slurm.subprocess.run")
    def test_explicit_core_count_previews_and_submits_same_single_thread_mpi_job(self, run, _which):
        script = self.root / "Svasp.sh"
        original = b'#!/bin/bash\n#SBATCH --ntasks=1\nexec mpirun -np 1 vasp_std > vasp.out 2>&1\n'
        script.write_bytes(original)
        run.return_value = subprocess.CompletedProcess([], 0, "time estimate", "")
        args = Namespace(directory=self.root, cores=8, execute=False)
        preview = submit_slurm(args)
        expected = ["--ntasks=8", "--cpus-per-task=1", "--hint=nomultithread"]
        self.assertEqual(run.call_args.args[0], ["sbatch", "--test-only", *expected])
        submitted_text = run.call_args.kwargs["input"]
        self.assertIn('exec mpirun -np "${SLURM_NTASKS:?}" vasp_std > vasp.out 2>&1', submitted_text)
        self.assertEqual(preview["mpi_ranks"], 8)
        self.assertFalse((self.root / ".iface-slurm.json").exists())
        run.return_value = subprocess.CompletedProcess([], 0, "5678", "")
        args.execute = True
        submit_slurm(args)
        self.assertEqual(run.call_args.args[0], ["sbatch", "--parsable", *expected])
        self.assertEqual(run.call_args.kwargs["input"], submitted_text)
        self.assertEqual(script.read_bytes(), original)
        self.assertEqual(json.loads((self.root / ".iface-slurm.json").read_text())["cores"], 8)
        with self.assertRaisesRegex(ValueError, "already recorded"):
            submit_slurm(args)

    def test_cores_support_site_launchers_and_reject_opaque_scripts(self):
        site = ('#!/bin/bash\n#SBATCH --nodes=1\n#SBATCH --ntasks=32\n'
                'VASP=/site/bin/vasp_std\nMPIRUN=/mpi/bin/mpirun\nNP=$SLURM_NTASKS\n'
                '"$MPIRUN" -np "$NP" "$VASP" > vasp.out 2>&1\n')
        self.assertIn('"$MPIRUN" -np "${SLURM_NTASKS:?}" "$VASP"', mpi_script(site))
        self.assertIn('srun --ntasks "${SLURM_NTASKS:?}" vasp_std', mpi_script("exec srun vasp_std"))
        for body in ("vasp_std", "exec my_wrapper", "srun -n 1 a_wrapper", "srun vasp_std\nsrun vasp_std"):
            with self.subTest(body=body), self.assertRaisesRegex(ValueError, "--cores"):
                mpi_script(body)
        for value in (True, 0, -1, 1000000, "2.5"):
            with self.assertRaises(ValueError):
                core_count(value)

    @patch("app.cluster_slurm.shutil.which", side_effect=lambda name: "/opt/slurm/bin/sbatch" if name == "sbatch" else None)
    @patch("app.cluster_slurm.subprocess.run")
    def test_scheduler_probe_and_receipt_prevent_duplicate(self, run, _which):
        run.return_value = subprocess.CompletedProcess([], 0, "estimated start", "")
        args = Namespace(directory=self.root, execute=False)
        self.assertTrue(submit_slurm(args)["ok"])
        self.assertIn("--test-only", run.call_args.args[0])
        self.assertFalse((self.root / ".iface-slurm.json").exists())

        run.return_value = subprocess.CompletedProcess([], 0, "123;node01\n", "")
        args.execute = True
        self.assertEqual(submit_slurm(args)["job_id"], "123;node01")
        with self.assertRaisesRegex(ValueError, "already recorded"):
            submit_slurm(args)
        self.assertEqual(run.call_count, 2)

    @patch("app.cluster_slurm.shutil.which", side_effect=lambda name: "sbatch" if name == "sbatch" else None)
    @patch("app.cluster_slurm.subprocess.run")
    def test_uncertain_reply_preserves_reservation(self, run, _which):
        run.return_value = subprocess.CompletedProcess([], 0, "unexpected", "")
        args = Namespace(directory=self.root, execute=True)
        self.assertFalse(submit_slurm(args)["ok"])
        with self.assertRaisesRegex(ValueError, "already recorded"):
            submit_slurm(args)
        self.assertEqual(run.call_count, 1)
