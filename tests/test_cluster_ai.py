import argparse
import hashlib
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from app import cluster_ai, cluster_ai_plan, cluster_prepare


class ClusterAiTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.parser = argparse.ArgumentParser()
        cluster_ai.register(self.parser.add_subparsers())
        env = patch.dict(os.environ, DEEPSEEK_API_KEY="", IFACE_SLURM_SCRIPT="", IFACE_POTCAR_ROOT="")
        env.start()
        self.addCleanup(env.stop)
        (self.root / "POSCAR").write_text("Al\n1\n4 0 0\n0 4 0\n0 0 4\nAl\n1\nDirect\n0 0 0\n")
        self.plan = {"version": 1, "advice": "检查收敛性", "steps": [
            {"op": "prepare", "source": "POSCAR", "out": "run", "preset": "static", "incar": {"ENCUT": 400}},
            {"op": "check", "directory": "run"},
        ]}

    def invoke(self, *args):
        parsed = self.parser.parse_args(["ai", "--workspace", str(self.root), *map(str, args)])
        return parsed.handler(parsed)

    def write_plan(self):
        (self.root / "input.json").write_text(json.dumps(self.plan), encoding="utf-8")

    def library(self):
        folder = self.root / "pa-w" / "Al"
        folder.mkdir(parents=True)
        (folder / "POTCAR").write_text("test fixture\nVRHFIN =Al:\n", encoding="ascii")
        os.environ["IFACE_POTCAR_ROOT"] = str(folder.parent)

    @patch("app.cluster_ai.request_plan")
    def test_preview_save_and_exact_keyless_replay(self, request):
        self.library()
        request.return_value = self.plan
        report = self.invoke("准备 Al 静态计算", "--save-plan", "approved.json")
        self.assertEqual((report["mode"], report["plan"]), ("preview", self.plan))
        self.assertFalse((self.root / "run").exists())
        self.assertEqual(json.loads((self.root / "approved.json").read_text(encoding="utf-8")), self.plan)
        with self.assertRaises(FileExistsError):
            self.invoke("--apply-plan", "approved.json", "--save-plan", "approved.json")
        result = self.invoke("--apply-plan", "approved.json", "--execute")
        self.assertTrue(result["ok"], result)
        self.assertEqual([r["op"] for r in result["results"]], ["prepare", "check"])
        self.assertIn("ENCUT = 400", (self.root / "run" / "INCAR").read_text())
        self.assertEqual(request.call_count, 1)

    def test_invalid_later_step_prevents_earlier_writes(self):
        for step in [{"op": "shell", "command": "anything"}, {"op": "summary", "directory": "../escape"},
                     {"op": "prepare", "source": "POSCAR", "out": "new", "launcher": "local"},
                     {"op": "prepare", "source": "POSCAR", "out": "new", "incar": {"SYSTEM": "override"}},
                     {"op": "slab", "source": "POSCAR", "out": ".git"}, {"op": "check", "directory": "/tmp/out"},
                     {"op": "interface", "film": "POSCAR", "substrate": "POSCAR", "out": "x", "gap": [float("nan")]}]:
            with self.subTest(step=step):
                self.plan["steps"][-1] = step
                self.write_plan()
                with self.assertRaises(ValueError):
                    self.invoke("--apply-plan", "input.json", "--execute")
                self.assertFalse((self.root / "run").exists())

    def test_symlink_is_rejected_before_writing(self):
        other = self.root / "other"
        other.mkdir()
        try:
            (self.root / "alias").symlink_to(other, target_is_directory=True)
        except OSError:
            self.skipTest("This filesystem does not grant symlink creation")
        self.plan["steps"][-1] = {"op": "summary", "directory": "alias"}
        self.write_plan()
        with self.assertRaisesRegex(ValueError, "symbolic link"):
            self.invoke("--apply-plan", "input.json", "--execute")
        self.assertFalse((self.root / "run").exists())

    def test_preflight_failure_stops_dependent_writes(self):
        (self.root / "other").mkdir()
        self.plan["steps"] = [{"op": "check", "directory": "other"}, {"op": "prepare", "source": "POSCAR", "out": "late"}]
        self.write_plan()
        result = self.invoke("--apply-plan", "input.json", "--execute")
        self.assertFalse(result["ok"])
        self.assertEqual(len(result["results"]), 1)
        self.assertFalse((self.root / "late").exists())

    def test_formal_submission_requires_both_flags_and_verified_script(self):
        self.library()
        self.plan["steps"].append({"op": "submit", "directory": "run"})
        self.write_plan()
        with self.assertRaisesRegex(ValueError, "add --submit"):
            self.invoke("--apply-plan", "input.json", "--execute")
        self.assertFalse((self.root / "run").exists())
        with self.assertRaisesRegex(ValueError, "requires --execute"):
            self.invoke("--apply-plan", "input.json", "--submit")
        os.environ["DEEPSEEK_API_KEY"] = "unit-test-key"
        def sbatch(command, *, input, cwd, **options):
            self.assertNotIn("DEEPSEEK_API_KEY", os.environ)
            self.assertEqual(command, ["fixture-sbatch", "--parsable"])
            self.assertEqual(cwd, self.root / "run")
            self.assertEqual(input.encode(options["encoding"]), (cwd / "Svasp.sh").read_bytes())
            return SimpleNamespace(returncode=0, stdout="12345\n", stderr="")
        with patch("app.cluster_slurm.shutil.which", side_effect=lambda name: "fixture-sbatch" if name == "sbatch" else None), \
             patch("app.cluster_slurm.subprocess.run", side_effect=sbatch):
            self.assertTrue(self.invoke("--apply-plan", "input.json", "--execute", "--submit")["ok"])
        self.assertEqual(os.environ["DEEPSEEK_API_KEY"], "unit-test-key")
        self.plan["steps"] = self.plan["steps"][-1:]
        self.write_plan()
        job = self.root / "run"
        forged = (job / "Svasp.sh").read_bytes() + b"echo altered\n"
        (job / "Svasp.sh").write_bytes(forged)
        manifest = json.loads((job / cluster_prepare.MANIFEST).read_text())
        manifest["files"]["Svasp.sh"] = hashlib.sha256(forged).hexdigest()
        (job / cluster_prepare.MANIFEST).write_text(json.dumps(manifest), encoding="utf-8")
        with patch("app.cluster_slurm.submit_slurm") as dispatch:
            result = self.invoke("--apply-plan", "input.json", "--execute", "--submit")
            self.assertFalse(result["ok"])
            self.assertIn("trusted", result["results"][0]["result"]["error"])
            dispatch.assert_not_called()

    def test_input_shapes_and_generated_model_paths(self):
        self.assertEqual(cluster_ai_plan.arguments(self.root, {"op": "submit", "directory": "run", "cores": 12}).cores, 12)
        for value in ("12", 0, True, 1.5):
            with self.assertRaises(ValueError):
                cluster_ai_plan.arguments(self.root, {"op": "submit", "directory": "run", "cores": value})
        options = cluster_ai_plan.arguments(self.root, {"op": "interface", "substrate": "POSCAR", "film": "bcc.cif",
            "out": "interface", "substrate_layers": 4, "film_layers": 3, "gap": [2.3, 2.8], "limit": 4})
        self.assertEqual(options.gap, [2.3, 2.8])
        slab = cluster_ai_plan.arguments(self.root, {"op": "slab", "source": "POSCAR", "out": "slab",
                                                     "miller": [1, 1, 1], "vacuum": 12, "layers": 8})
        self.assertEqual(slab.layers, 8)
        prep = cluster_ai_plan.arguments(self.root, {"op": "prepare", "source": "interface/candidate_001/POSCAR", "out": "calc"})
        self.assertEqual(prep.launcher, "slurm")
        with self.assertRaises(ValueError):
            cluster_ai_plan.arguments(self.root, {"op": "prepare", "source": "POSCAR", "out": "calc", "mesh": [True, 2, 2]})

    def test_preview_job_observations_and_read_only_operations(self):
        (self.root / "INCAR").write_text("SYSTEM = private-project-name\n")
        with patch("app.cluster_ai.request_official_reply") as api:
            local = self.invoke("--job", ".", "--show-context")
            facts = local["observations"]
            self.assertEqual((facts["vasp"]["formula"], facts["vasp"]["area_ab_angstrom2"]), ("Al", 16.0))
            self.assertIsNone(facts["vasp"]["toten_ev"])
            self.assertEqual(facts["slurm"]["state"], "NO_RECEIPT")
            self.assertNotIn("private-project-name", json.dumps(facts))
            self.assertNotIn(str(self.root), json.dumps(facts))
            api.assert_not_called()
            self.plan["steps"] = [{"op": op, "directory": "."} for op in ("describe", "status", "progress")]
            self.write_plan()
            rows = self.invoke("--apply-plan", "input.json", "--execute")["results"]
            self.assertEqual(rows[0]["result"], facts)
            self.assertEqual(rows[1]["result"]["state"], "NO_RECEIPT")
            self.assertEqual(rows[2]["result"]["status"], "inputs_only")
            api.assert_not_called()
        for args in (("--show-context",), ("question", "--job", ".", "--show-context"),
                     ("--job", "../outside", "--show-context"), ("--job", ".", "--apply-plan", "input.json")):
            with self.subTest(args=args), self.assertRaises(ValueError):
                self.invoke(*args)

    @patch("app.cluster_ai.http.client.HTTPSConnection")
    def test_attached_job_and_explicit_reply_language(self, connection):
        os.environ["DEEPSEEK_API_KEY"] = "fixture-only"
        client = connection.return_value
        raw = {"choices": [{"message": {"content": json.dumps({"version": 1, "advice": "Read the cell.", "steps": []})}}]}
        client.getresponse.return_value = SimpleNamespace(status=200, read=lambda n: json.dumps(raw).encode())
        for flags, language in (([], "English."), (["--reply-language", "zh"], "Chinese.")):
            self.invoke("计算结果?", "--job", ".", *flags)
            req = json.loads(client.request.call_args.args[2])
            self.assertTrue(req["messages"][0]["content"].endswith(language))
            user = req["messages"][1]["content"]
            self.assertIn("计算结果?", user)
            self.assertIn('"area_ab_angstrom2": 16.0', user)
            self.assertNotIn(str(self.root), user)
            self.assertNotIn("Direct", user)

    def test_verified_slurm_resources_in_job_context(self):
        (self.root / ".iface-slurm.json").write_text(json.dumps(
            {"directory": str(self.root), "job_id": "35", "state": "submitted"}))
        info = (f"JobId=35 UserId=demo(1) JobState=PENDING Reason=Resources NumCPUs=12 NumTasks=12 "
                f"CPUs/Task=1 ReqB:S:C:T=0:0:*:* WorkDir={self.root}")
        with patch("app.terminal_jobs._command", return_value=(True, info)), patch("app.terminal_jobs._user", return_value="demo"):
            observations = self.invoke("--job", ".", "--show-context")["observations"]
        self.assertEqual(observations["slurm"], {"job_id": "35", "verified": True, "state": "PENDING",
                         "reason": "Resources", "requested_cpus": 12, "mpi_tasks": 12, "cpus_per_task": 1})

    @patch("app.cluster_ai.http.client.HTTPSConnection")
    def test_official_request_free_text_and_no_local_context(self, connection):
        os.environ["DEEPSEEK_API_KEY"] = "fixture-only"
        client = connection.return_value
        reply = {"choices": [{"message": {"content": "检查截断能与 k 网格的收敛性。"}}]}
        client.getresponse.return_value = SimpleNamespace(status=200, read=lambda n: json.dumps(reply).encode())
        answer = self.invoke("怎么检查收敛？", "--model", "deepseek-v4-pro")
        self.assertEqual(answer["plan"]["steps"], [])
        self.assertIn("收敛", answer["plan"]["advice"])
        connection.assert_called_once_with("api.deepseek.com", timeout=90)
        req = client.request.call_args
        self.assertEqual(req.args[:2], ("POST", "/chat/completions"))
        payload = json.loads(req.args[2])
        self.assertEqual(payload["model"], "deepseek-v4-pro")
        self.assertEqual(payload["response_format"], {"type": "json_object"})
        self.assertEqual(payload["messages"][-1]["content"], "怎么检查收敛？")
        self.assertNotIn(str(self.root), req.args[2].decode())
        self.assertNotIn("fixture-only", req.args[2].decode())
        client.getresponse.return_value = SimpleNamespace(status=307)
        with self.assertRaisesRegex(RuntimeError, "HTTP 307"):
            self.invoke("next")
        self.assertEqual(client.request.call_count, 2)
        client.getresponse.return_value = SimpleNamespace(status=200, read=lambda n: json.dumps(reply).encode())
        reply = {"choices": [{"message": {"content": json.dumps(self.plan)}, "finish_reason": "stop"}]}
        self.assertEqual(self.invoke("preview")["plan"], self.plan)
        for reason in ("length", "content_filter", "tool_calls", None):
            with self.subTest(finish_reason=reason):
                reply["choices"][0]["finish_reason"] = reason
                with self.assertRaisesRegex(ValueError, "finish_reason"):
                    self.invoke("prepare", "--execute")
                self.assertFalse((self.root / "run").exists())
        for reply in (None, [], {"choices": {}}, {"choices": []}, {"choices": [42]}, {"choices": [{"message": []}]}):
            with self.subTest(response=reply):
                with self.assertRaisesRegex(ValueError, "no assistant message"):
                    self.invoke("prepare", "--execute")


if __name__ == "__main__":
    unittest.main()
