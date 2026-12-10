import argparse
import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app import cluster_cli, terminal_menu, terminal_scan
from app.core.task_bundle import sha256_file


ROOT = Path(__file__).resolve().parents[1]
AL = ROOT / "examples/Al/POSCAR"


class TerminalConsoleTests(unittest.TestCase):
    def test_303_selects_cores_and_mode_and_keeps_batch_default(self):
        parser, subs = cluster_cli.parser_for_cli()
        seen = []
        def capture(args, interactive):
            seen.append((args.cores, args.execute))
        with patch.dict(os.environ, {"IFACE_DEFAULT_CORES": ""}), patch("sys.stdin.isatty", return_value=True), \
             patch("builtins.input", side_effect=["303 example", "12", "2", "3.3", "example", "", "", "q"]), \
             contextlib.redirect_stdout(io.StringIO()):
            terminal_menu.run(parser, subs, capture)
        self.assertEqual(seen, [(12, True), (None, False)])
        self.assertIsNone(parser.parse_args(["submit", "example"]).cores)
        self.assertEqual(parser.parse_args(["submit", "example", "--cores", "8"]).cores, 8)
        with patch("builtins.input", side_effect=AssertionError("help must not prompt")):
            self.assertEqual(terminal_menu._submit_guide(subs, ["--help"]), ["submit", "--help"])

    def test_303_site_preference_is_visible_and_explicit_cores_win(self):
        parser, subs = cluster_cli.parser_for_cli()
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "Svasp.sh").write_text("#!/bin/bash\n#SBATCH --ntasks=32\n")
            with patch.dict(os.environ, {"IFACE_DEFAULT_CORES": "12"}), \
                 patch("builtins.input", side_effect=["", "", "6", "1"]) as prompt:
                self.assertEqual(terminal_menu._submit_guide(subs, [tmp]), ["submit", tmp, "--cores", "12"])
                self.assertIn("Enter = 12 cores; site template: 32 MPI ranks", prompt.call_args_list[0].args[0])
                self.assertEqual(terminal_menu._submit_guide(subs, [tmp]), ["submit", tmp, "--cores", "6"])
            with patch.dict(os.environ, {"IFACE_DEFAULT_CORES": "invalid"}):
                with self.assertRaisesRegex(ValueError, "IFACE_DEFAULT_CORES"):
                    terminal_menu._submit_guide(subs, [tmp])
                explicit = [tmp, "--execute", "--cores", "4"]
                self.assertEqual(terminal_menu._submit_guide(subs, explicit), ["submit", *explicit])
                self.assertIsNone(parser.parse_args(["submit", tmp]).cores)

    def test_framed_menu_layout_and_navigable_number_aliases(self):
        parser, subs = cluster_cli.parser_for_cli()
        for columns in (92, 80, 42, 28):
            with self.subTest(columns=columns):
                output = io.StringIO()
                with patch("shutil.get_terminal_size", return_value=os.terminal_size((columns, 24))), \
                     contextlib.redirect_stdout(output):
                    terminal_menu._panel()
                    home = output.getvalue()
                    terminal_menu._panel(2)
                lines = output.getvalue().splitlines()
                self.assertTrue(all(terminal_menu._width(line) == columns for line in lines))
                self.assertIn("206", output.getvalue())
                self.assertIn("701", output.getvalue())
                if columns >= 80:
                    self.assertIn("702  Review INCAR", home)
                    self.assertIn("find <words>", home)
                    for group, quick in enumerate(terminal_menu.SHORTCUTS, 1):
                        for index, name in quick:
                            self.assertIn(f"{group}{index:02}  {name}", home)
                    self.assertLessEqual(len(home.splitlines()) + 1, 24)  # include the prompt
        dispatched = []
        def capture(args, interactive):
            dispatched.append(args.command)
        commands = ["2", "201 examples/Al/POSCAR", "0", "3", "304", "b",
                    "2.1 examples/Al/POSCAR", "601 .", "7", "q"]
        output = io.StringIO()
        with patch("builtins.input", side_effect=commands), contextlib.redirect_stdout(output):
            self.assertEqual(terminal_menu.run(parser, subs, capture), 0)
        self.assertEqual(dispatched, ["view", "doctor", "view", "summary"])
        self.assertGreaterEqual(output.getvalue().count("1-7 Open group"), 3)

    def test_search_and_catalog_match_menu_and_shell(self):
        parser, subs = cluster_cli.parser_for_cli()
        args = parser.parse_args(["commands"])
        all_entries = args.handler(args)["commands"]
        self.assertEqual(len(all_entries), sum(len(items) for _, items in terminal_menu.GROUPS))
        self.assertEqual(len({r["code"] for r in all_entries}), len(all_entries))
        for alias in terminal_menu.CATALOG_ALIASES:
            with self.subTest(alias=alias):
                args = parser.parse_args([alias, "CPU", "submit"])
                self.assertEqual([r["code"] for r in args.handler(args)["commands"]], ["303"])
        for lookup in ("6.1", "601"):
            args = parser.parse_args(["find", lookup])
            self.assertEqual(args.handler(args)["commands"][0]["command"], "summary")
        output = io.StringIO()
        with patch("builtins.input", side_effect=["find vacuum", "search unknown-search-term", "q"]), \
             contextlib.redirect_stdout(output):
            terminal_menu.run(parser, subs, cluster_cli.dispatch)
        self.assertIn("206  slab", output.getvalue())
        self.assertIn("No commands matched", output.getvalue())

    def test_701_offline_job_preview_accepts_empty_prompt_without_requesting_a_key(self):
        parser, subs = cluster_cli.parser_for_cli()
        seen = []
        def capture(args, interactive):
            seen.append((args.prompt, str(args.job), args.show_context))
        with patch.dict(os.environ, {"DEEPSEEK_API_KEY": ""}), patch("sys.stdin.isatty", return_value=True), \
             patch("getpass.getpass", side_effect=AssertionError("Offline preview must not request a key")), \
             patch("builtins.input", side_effect=["701", "", "--job example --show-context", "q"]), \
             contextlib.redirect_stdout(io.StringIO()):
            terminal_menu.run(parser, subs, capture)
        self.assertEqual(seen, [(None, "example", True)])

    def test_menu_numbers_map_to_real_commands(self):
        parser, subs = cluster_cli.parser_for_cli()
        menu_tokens = set()
        for _, actions in terminal_menu.GROUPS:
            for command, _ in actions:
                with self.subTest(command=command):
                    self.assertIsInstance(terminal_menu._lookup(subs, command), argparse.ArgumentParser)
                    menu_tokens.add(command.split()[0])
        self.assertEqual(menu_tokens, set(subs.choices) - {"menu", *terminal_menu.CATALOG_ALIASES})
        out = io.StringIO()
        with patch("builtins.input", side_effect=["3", "3.4", "q"]), contextlib.redirect_stdout(out):
            self.assertEqual(terminal_menu.run(parser, subs, cluster_cli.dispatch), 0)
        self.assertIn("$ ./iface doctor", out.getvalue())
        hints = []
        def capture(args, interactive):
            hints.append((args.command, getattr(args, "prompt", None), os.environ.get("DEEPSEEK_API_KEY")))
        with patch.dict(os.environ, {"DEEPSEEK_API_KEY": ""}), patch("sys.stdin.isatty", return_value=True), \
             patch("builtins.input", side_effect=["7.1","检查 Al POSCAR 的计算设置","","doctor","q"]), \
             patch("getpass.getpass", return_value="local-test-placeholder"), contextlib.redirect_stdout(out):
            terminal_menu.run(parser, subs, capture)
        self.assertEqual(hints,[("ai","检查 Al POSCAR 的计算设置","local-test-placeholder"),("doctor",None,None)])
        self.assertNotIn("local-test-placeholder",out.getvalue())

    def test_cli_has_no_display_or_desktop_dependency(self):
        code = ("import sys; from app.cluster_cli import main; main(['doctor']); "
                "assert not any(m == 'tkinter' or m.startswith('app.ui') for m in sys.modules)")
        result = subprocess.run([sys.executable,"-c",code], cwd=ROOT, capture_output=True,
                                text=True, env={**os.environ,"DISPLAY":":99"})
        self.assertEqual(result.returncode,0,result.stderr)

    def test_scan_estimate_has_no_side_effects(self):
        parser, _ = cluster_cli.parser_for_cli()
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)/"new"
            args = parser.parse_args(["scan","--substrates",str(AL),"--films",str(AL),
                                      "--substrate-layers","2","3","--gap","2.2","2.6","--out",str(out),"--estimate"])
            self.assertEqual(args.handler(args)["maximum_candidates"],4)
            self.assertFalse(out.exists())

    def test_actual_interface_site_ids_and_partial_static_ranking(self):
        parser, _ = cluster_cli.parser_for_cli()
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            out = base / "models"
            args = parser.parse_args(["scan","--substrates",str(AL),"--films",str(AL),
                "--substrate-layers","2","--film-layers","2","--gap","2.2","2.6",
                "--max-area","40","--per-case","1","--out",str(out)])
            result = args.handler(args)
            manifest = Path(result["manifest"])
            records = json.loads(manifest.read_text(encoding="utf-8"))["models"]
            self.assertEqual(len(records),2)
            self.assertTrue(all(0 < len(r["substrate_sites"]) < r["atoms"] for r in records))
            self.assertTrue(all(set(r["substrate_sites"]) <= set(range(1,r["atoms"]+1)) for r in records))
            flow = base/"flow"
            job = flow/"jobs/c1/static/attempt-001"
            job.mkdir(parents=True)
            (job/"OUTCAR").write_text("free energy TOTEN = -18.5 eV\nGeneral timing and accounting informations")
            case = {"sha256":sha256_file(out/records[0]["poscar"])}
            rel = {"case":"c1","stage":"static","state":"done","attempt":1}
            (flow/"workflow.json").write_text(json.dumps({"cases":{"c1":case},"tasks":{"c1.static":rel}}))
            rank = terminal_scan.rank_models(argparse.Namespace(models=manifest,workflow=flow,csv=None))
            self.assertEqual([r["delta_eV"] for r in rank["rows"]],[0.0,None])
