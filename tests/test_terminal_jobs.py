import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from app import terminal_files, terminal_jobs
from app.cluster_prepare import register as register_prepare, verify_prepared


class TerminalJobTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.task = self.root / "study with spaces"
        self.task.mkdir()
        self.parser = argparse.ArgumentParser()
        subs = self.parser.add_subparsers(required=True)
        terminal_jobs.register(subs)
        register_prepare(subs)

    def run_cli(self, *argv):
        args = self.parser.parse_args(list(map(str, argv)))
        return args.handler(args)

    def receipt(self):
        record = {"ok": True, "state": "submitted", "job_id": "1040", "directory": str(self.task)}
        (self.task / terminal_jobs.RECEIPT).write_text(json.dumps(record), encoding="utf-8")

    def test_cancel_requires_receipt_owner_path_and_explicit_execution(self):
        self.receipt()
        owner = terminal_jobs._user()
        details = f"JobId=1040 JobState=PENDING UserId={owner}(1234) WorkDir={self.task} Reason=Resources"
        def command(name, args):
            if name == "scontrol":
                return True, details
            self.assertEqual(name, "scancel")
            self.assertEqual(args, ["--user=" + owner, "1040"])
            return True, ""
        with patch.object(terminal_jobs, "_command", side_effect=command) as calls:
            self.assertEqual(self.run_cli("cancel", self.task)["action"], "preview")
            self.assertEqual(calls.call_count, 1)
            self.assertEqual(self.run_cli("cancel", self.task, "--execute")["action"], "cancellation-requested")
            details = details.replace(str(self.task), str(self.root))
            with self.assertRaisesRegex(ValueError, "verify"):
                self.run_cli("cancel", self.task, "--execute")
            details = details.replace("UserId=" + owner, "UserId=unrelated")
            with self.assertRaisesRegex(ValueError, "verify"):
                self.run_cli("cancel", self.task, "--execute")
            self.assertEqual(len([c for c in calls.call_args_list if c.args[0] == "scancel"]), 1)

    def test_queue_fallback_and_missing_accounting(self):
        self.receipt()
        owner = terminal_jobs._user()
        with patch.object(terminal_jobs, "_command", side_effect=[(False, "pruned"),
                          (True, f"1040|RUNNING|{owner}|{self.task}")]):
            result = self.run_cli("status", self.task)
            self.assertTrue(result["verified"])
            self.assertEqual(result["source"], "squeue")
        with patch.object(terminal_jobs, "_command", side_effect=[(False, "pruned"), (True, ""),
                          (False, "Slurm accounting storage is disabled")]):
            result = self.run_cli("status", self.task)
            self.assertEqual(result["state"], "UNKNOWN")
            self.assertIn("disabled", result["diagnostics"][-1])

    def test_foreign_receipt_and_no_receipt(self):
        self.assertEqual(self.run_cli("status", self.task)["state"], "NO_RECEIPT")
        self.receipt()
        target = self.root / "copied-directory"
        target.mkdir()
        (target / terminal_jobs.RECEIPT).write_bytes((self.task / terminal_jobs.RECEIPT).read_bytes())
        with self.assertRaisesRegex(ValueError, "different"):
            self.run_cli("cancel", target, "--execute")

    def test_diagnose_and_retry_isolated_with_backup_and_checksums(self):
        example = Path(__file__).resolve().parents[1] / "examples/Al/POSCAR"
        library = self.root / "potentials/Al"
        library.mkdir(parents=True)
        (library / "POTCAR").write_text("VRHFIN = Al: parser fixture\n", encoding="utf-8")
        self.task.rmdir()
        self.run_cli("prepare", example, "--preset", "static", "--out", self.task,
                     "--potcar-root", library.parent, "--set", "ALGO=Fast")
        (self.task / "vasp.out").write_text("BRMIX: very serious problems\n", encoding="utf-8")
        (self.task / "CONTCAR").write_bytes((self.task / "POSCAR").read_bytes())
        original = (self.task / "INCAR").read_bytes()
        self.assertEqual(self.run_cli("diagnose", self.task)["recovery"]["error_codes"], ["BRMIX"])
        dest = self.root / "attempt2"
        self.assertEqual(self.run_cli("retry", self.task, "--out", dest)["mode"], "preview")
        self.assertFalse(dest.exists())
        result = self.run_cli("retry", self.task, "--out", dest, "--use-contcar", "--apply")
        self.assertEqual(result["mode"], "prepared")
        self.assertEqual((self.task / "INCAR").read_bytes(), original)
        self.assertEqual((Path(result["backup"]) / "INCAR").read_bytes(), original)
        self.assertEqual(verify_prepared(dest)["incar_overrides"]["ALGO"], "Normal")
        self.assertFalse((dest / terminal_jobs.RECEIPT).exists())
        self.assertFalse((dest / "vasp.out").exists())
        with self.assertRaises(FileExistsError):
            self.run_cli("retry", self.task, "--out", dest, "--apply")

    def test_patch_preserves_other_semicolon_assignments(self):
        incar = self.task / "INCAR"
        incar.write_text("ALGO=Fast; ENCUT=450; ALGO=Fast ! run setup\n", encoding="utf-8")
        terminal_jobs._patch_incar(incar, {"ALGO": "Normal"})
        self.assertEqual(terminal_jobs._incar_values(incar.read_text()), {"ALGO": "Normal", "ENCUT": "450"})
        self.assertIn("! run setup", incar.read_text())

    def test_progress_returns_tail_and_source(self):
        (self.task / "OSZICAR").write_text("DAV: 1 -1 -.5\nDAV: 2 -1 -.3\n 1 F= -1.1 E0= -1.0 d E =-0.1\n")
        data = self.run_cli("progress", self.task, "--history", 1)
        self.assertEqual(data["energy_ev"], -1)
        self.assertEqual(data["energy_source"], "OSZICAR E0 (energy at sigma=0)")
        self.assertEqual(len(data["electronic_history"]), 1)

    def test_projects_and_local_copy(self):
        project = self.root / "project"
        self.run_cli("project", "init", project)
        self.run_cli("project", "task", project, "relax")
        self.assertEqual(self.run_cli("project", "list", self.root)["projects"], ["project"])
        self.assertEqual(self.run_cli("project", "show", project)["tasks"], ["relax"])
        with self.assertRaises(ValueError):
            self.run_cli("project", "task", project, "../outside")
        copy = self.root / "copy"
        self.run_cli("files", "copy", project, copy)
        self.assertIn("tasks", [row["name"] for row in self.run_cli("files", "list", copy)["entries"]])
        with self.assertRaises(FileExistsError):
            self.run_cli("files", "copy", project, copy)
        with self.assertRaises(ValueError):
            self.run_cli("files", "copy", copy, copy / "recursive")

    def test_sftp_treats_arguments_literally_and_uses_new_destinations(self):
        self.assertEqual(terminal_files._quoted_path("a b"), '"a b"')
        for path in ("foo\n!echo foo", "a?b", 'a"b'):
            with self.assertRaises(ValueError):
                terminal_files._quoted_path(path)
        with self.assertRaises(ValueError):
            terminal_files._sftp("-oProxyCommand=x", ["pwd"])
        local = self.root / "file.txt"
        local.write_text("data")
        with patch.object(terminal_files, "_sftp", return_value="") as stub:
            self.run_cli("files", "put", local, "/target dir/model.cif", "--host", "cluster")
            commands = stub.call_args_list[0].args[1]
            self.assertTrue(commands[0].startswith("put "))
            self.assertTrue(commands[1].startswith("ln "))
            self.assertTrue(commands[1].endswith('"/target dir/model.cif"'))
            with self.assertRaises(FileExistsError):
                self.run_cli("files", "get", "/other", local, "--host", "cluster")


if __name__ == "__main__":
    unittest.main()
