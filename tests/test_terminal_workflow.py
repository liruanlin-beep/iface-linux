import argparse
from concurrent.futures import ThreadPoolExecutor
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from app import terminal_workflow as flow
from app import terminal_workflow_stages as stages


class TerminalWorkflowTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve()
        self.root = self.home / "pipe"
        self.source = self.home / "POSCAR"
        self.source.write_text("Fe Al fixture\n1\n3 0 0\n0 3 0\n0 0 5\nFe Al\n2 1\nSelective Dynamics\nDirect\n0 0 0 T T T\n.5 .5 .2 F F F\n.1 .1 .5 T F T\n")
        self.library = self.home / "potentials"
        for el in ["Fe", "Al"]:
            folder = self.library / el
            folder.mkdir(parents=True)
            (folder / "POTCAR").write_bytes(f"VRHFIN ={el}:\nEnd of Dataset\n".encode())
        self.parser = argparse.ArgumentParser()
        flow.register(self.parser.add_subparsers())
        self.jobs = []
        self.queue = {}
        self.system_states = {}
        for target, replacement in [
            ("app.terminal_workflow._queue", lambda: dict(self.queue)),
            ("app.terminal_workflow._scheduler", lambda job: self.system_states.get(job, ("RUNNING", "0:0"))),
            ("app.cluster_slurm.submit_slurm", self.submit),
        ]:
            ctx = patch(target, replacement)
            ctx.start()
            self.addCleanup(ctx.stop)
        ctx = patch.dict(os.environ, IFACE_SLURM_SCRIPT="", IFACE_POTCAR_ROOT="")
        ctx.start()
        self.addCleanup(ctx.stop)

    def invoke(self, *args):
        parsed = self.parser.parse_args(["workflow", *map(str, args)])
        return parsed.handler(parsed)

    def create(self, *options):
        return self.invoke("create", "--out", self.root, "--poscar", self.source,
                           "--potcar-root", self.library, *options)

    def submit(self, args):
        directory = Path(args.directory)
        job = str(101 + len(self.jobs))
        self.jobs.append(directory)
        self.queue[job] = str(directory)
        result = {"ok": True, "job_id": job, "state": "submitted"}
        (directory / ".iface-slurm.json").write_text(json.dumps(result))
        return result

    def finish(self, idx, state="COMPLETED", ions=True, density=None):
        directory = self.jobs[idx]
        job = str(101 + idx)
        self.system_states[job] = (state, "0:0" if state == "COMPLETED" else "1:0")
        self.queue.pop(job)
        if state != "COMPLETED":
            return
        (directory / "OUTCAR").write_text("free energy TOTEN = -3.40 eV\naborting loop because EDIFF is reached\n"
            + ("reached required accuracy - stopping structural energy minimisation\n" if ions else "")
            + "General timing and accounting informations for this job:\n")
        if ions:
            shutil.copyfile(directory / "POSCAR", directory / "CONTCAR")
        if density:
            (directory / "CHGCAR").write_text((directory / "POSCAR").read_text() + "\n2 1 1\n " +
                                               " ".join(map(str, density)) + "\n")

    def tick(self):
        return self.invoke("run", self.root, "--execute")

    def test_idempotent_batch_and_exact_group_membership(self):
        duplicate = self.home / "POSCAR-duplicate"
        shutil.copyfile(self.source, duplicate)
        model = self.home / "model.json"
        model.write_text(json.dumps({"models":[{"poscar":"POSCAR", "substrate_sites":[1,3]},
                                                {"poscar":duplicate.name, "substrate_sites":[1,3]}]}))
        args = ("create", "--out", self.root, "--models", model, "--charge", "--pdos")
        report = self.invoke(*args)
        self.assertEqual(len(report["tasks"]), 6)
        self.assertTrue(self.invoke(*args)["reused"])
        case = flow._load(self.root / "workflow.json")["cases"]["c001"]
        self.assertEqual(len(case["sources"]), 2)
        self.assertEqual(case["substrate_sites"], [1,3])
        with self.assertRaisesRegex(ValueError, "partition"):
            self.create("--charge")
        self.assertFalse(self.jobs)

    def test_two_controllers_cannot_submit_twice_and_parent_is_verified(self):
        self.create()
        with ThreadPoolExecutor(2) as pool:
            list(pool.map(lambda _: self.tick(), range(2)))
        self.assertEqual(len(self.jobs), 1)
        self.finish(0)
        self.tick()
        self.assertEqual(len(self.jobs), 2)
        self.assertEqual((self.jobs[1]/"POSCAR").read_bytes(), (self.jobs[0]/"CONTCAR").read_bytes())
        self.finish(1, ions=False)
        self.assertTrue(self.tick()["complete"])
        self.assertTrue(self.tick()["complete"])
        self.assertEqual(len(self.jobs), 2)

    def test_missing_convergence_or_contcar_blocks_descendants(self):
        self.create()
        self.tick()
        self.finish(0, ions=False)
        report = self.tick()
        self.assertEqual(report["counts"], {"failed":1,"blocked":1})
        self.assertEqual(len(self.jobs), 1)
        self.invoke("retry", self.root, "c001.relax")
        self.tick()
        self.assertTrue(self.jobs[1].name.endswith("002"))
        self.assertTrue((self.jobs[0]/"OUTCAR").is_file())

    def test_reconcile_after_submit_crash_and_reject_repeating_unknown(self):
        self.create()
        self.tick()
        state = flow._load(self.root / flow.FILE)
        task = state["tasks"]["c001.relax"]
        task.update(state="waiting",job_id=None)
        flow.atomic_write_json(self.root / flow.FILE, state)
        (self.jobs[0]/".iface-slurm.json").write_text('{"state":"pending"}')
        self.assertEqual(self.tick()["tasks"][0]["job_id"], "101")
        self.assertEqual(len(self.jobs), 1)
        self.queue.clear()
        self.system_states["101"] = (None,None)
        self.assertEqual(self.tick()["counts"]["unconfirmed"], 1)
        with self.assertRaisesRegex(ValueError, "confirmed failed"):
            self.invoke("retry", self.root, "c001.relax")
        self.assertEqual(len(self.jobs), 1)
        (self.jobs[0]/".iface-workflow-exit").write_text("101 7\n")
        self.assertEqual(self.tick()["counts"]["failed"], 1)

    def test_external_slots_and_retry_budget(self):
        self.create("--max-active", 1, "--auto-retries", 1)
        self.queue["50"] = "/another/project"
        self.tick()
        self.assertFalse(self.jobs)
        self.queue.clear()
        self.tick()
        self.finish(0, state="NODE_FAIL")
        self.tick()
        self.assertEqual(len(self.jobs), 2)
        self.finish(1, state="PREEMPTED")
        self.assertEqual(self.tick()["counts"]["failed"], 1)

    def test_fragment_keeps_site_order_and_selective_dynamics(self):
        text = stages.select_sites(self.source, {2,3})
        self.assertIn("Fe Al\n1 1", text)
        self.assertIn(".5 .5 .2 F F F\n.1 .1 .5 T F T", text)

    @unittest.skipUnless(importlib.util.find_spec("pymatgen") and importlib.util.find_spec("numpy"), "scientific runtime needed")
    def test_real_chgcar_handoff_fft_grid_and_subtraction(self):
        groups = self.home / "groups.json"
        groups.write_text(json.dumps({"POSCAR":[1,2]}))
        self.create("--charge", "--groups",groups, "--u","Fe=3.5","--moment","Fe=4.5","--vdw","d3bj")
        self.tick()
        self.finish(0)
        self.tick()
        self.finish(1, ions=False, density=[8,6])
        report = self.tick()
        self.assertEqual(report["counts"]["submitted"], 2, report)
        for idx, density in ((2, [3,2]), (3,[1,1])):
            incar = (self.jobs[idx]/"INCAR").read_text()
            self.assertIn("NGXF = 2\n", incar)
            self.assertIn("IVDW = 12\n", incar)
            if idx == 2:
                self.assertIn("LDAUU = 3.5\n", incar)
                self.assertIn("MAGMOM = 2*4.5\n", incar)
            else:
                self.assertNotIn("LDAUU", incar)
            self.finish(idx, ions=False, density=density)
        result = self.tick()
        self.assertTrue(result["complete"], result)
        from pymatgen.io.vasp.outputs import Chgcar
        diff = Chgcar.from_file(Path(result["tasks"][-1]["directory"])/"CHGCAR.diff")
        self.assertEqual(diff.data["total"].ravel().tolist(), [4,3])

    @unittest.skipUnless(importlib.util.find_spec("pymatgen") and importlib.util.find_spec("numpy"), "scientific runtime needed")
    def test_pdos_receives_verified_static_charge(self):
        self.create("--pdos")
        self.tick()
        self.finish(0)
        self.tick()
        self.finish(1, ions=False, density=[4, 5])
        self.tick()
        self.assertEqual(len(self.jobs), 3)
        self.assertEqual((self.jobs[1]/"CHGCAR").read_bytes(), (self.jobs[2]/"CHGCAR").read_bytes())
        self.assertIn("ICHARG = 11", (self.jobs[2]/"INCAR").read_text())

    @unittest.skipUnless(importlib.util.find_spec("pymatgen") and importlib.util.find_spec("numpy"), "scientific runtime needed")
    def test_adaptive_waits_for_bulk_then_reconstructs_relaxed_inputs(self):
        self.source.write_text("fcc Al\n1\n4.05 0 0\n0 4.05 0\n0 0 4.05\nAl\n4\nDirect\n0 0 0\n0 .5 .5\n.5 0 .5\n.5 .5 0\n")
        other = self.home / "film"
        shutil.copyfile(self.source, other)
        report = self.invoke("adaptive","--substrate",self.source,"--film",other,"--out",self.root,
            "--potcar-root",self.library,"--bulk-mesh",3,3,3,"--mesh",3,3,1,
            "--substrate-layers",2,"--film-layers",2,"--limit",1,"--max-area",40,"--gap",2.5,"--charge")
        self.assertEqual(len(report["tasks"]),2)  # Same bulk input relaxed once for A and B.
        self.tick()
        self.assertIn("3 3 3", (self.jobs[0]/"KPOINTS").read_text())
        self.finish(0)
        relaxed = self.jobs[0]/"CONTCAR"
        relaxed.write_text(relaxed.read_text().replace("4.05", "4.11"))
        report = self.tick()
        self.assertEqual(len(report["tasks"]),7, report)
        manifest = self.root/"jobs/adaptive/rebuild/attempt-001/models/model.json"
        parents = json.loads(manifest.read_text(encoding="utf-8"))["inputs"]
        self.assertEqual(parents["substrate"]["sha256"],stages.sha256_file(relaxed))
        self.assertEqual(parents["film"]["sha256"],stages.sha256_file(relaxed))
        case = flow._load(self.root/flow.FILE)["cases"]["c001"]
        self.assertTrue(0 < len(case["substrate_sites"]) < case["atoms"])
        self.tick()
        self.assertEqual(len(self.jobs),2)
        self.assertIn("3 3 1", (self.jobs[1]/"KPOINTS").read_text())
        self.assertIn("ISIF = 2", (self.jobs[1]/"INCAR").read_text())

    def test_distinct_bulk_dependencies_and_nonmagnetic_configuration(self):
        second = self.home / "other.vasp"
        second.write_text(self.source.read_text().replace("Fe Al fixture","Al/Fe alternate source"))
        with self.assertRaisesRegex(ValueError, "geometry limits"):
            self.invoke("adaptive","--substrate",self.source,"--film",second,"--out",self.root,"--max-strain",0.26)
        self.assertFalse(self.root.exists())
        initial = self.invoke("adaptive","--substrate",self.source,"--film",second,"--out",self.root,
            "--potcar-root",self.library,"--set","ISPIN=1")
        self.assertEqual(initial["counts"], {"ready":2,"blocked":1})
        self.tick()
        self.assertNotIn("MAGMOM", (self.jobs[0]/"INCAR").read_text())
        self.finish(0)
        self.assertEqual(self.tick()["counts"], {"done":1,"submitted":1,"blocked":1})

    @unittest.skipUnless(os.name == "posix" and shutil.which("bash"), "POSIX bash required")
    def test_site_script_records_subshell_exit_with_exec(self):
        site = self.home / "script.sh"
        site.write_text("#!/bin/bash -e\n#SBATCH --ntasks=1\nexec bash -c 'exit 12'\n")
        result = subprocess.run(["bash","-e","-c",stages.wrapped_script(site)], cwd=self.home,
            env=dict(os.environ,SLURM_JOB_ID="1234",SLURM_SUBMIT_DIR=str(self.home)))
        self.assertEqual(result.returncode, 12)
        self.assertEqual((self.home/".iface-workflow-exit").read_text(), "1234 12\n")
