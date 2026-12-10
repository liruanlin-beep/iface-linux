import tempfile
import unittest
import argparse
from pathlib import Path
from types import SimpleNamespace

import numpy as np
from pymatgen.core import Lattice, Structure
from pymatgen.io.vasp.inputs import Poscar

from app.terminal_junction import change_gap, convergence, generate, ids, register, report_series, _plane


class JunctionTests(unittest.TestCase):
    def test_multiple_planes_including_leading_negative_index(self):
        parser = argparse.ArgumentParser()
        register(parser.add_subparsers())
        args = parser.parse_args("junction build A B --planes -1,0,1/1,0,1 0,-1,1/1,0,1 --layers 2:3 --gaps 2.4 --out J".split())
        self.assertEqual([_plane(p)[0] for p in args.planes], [(-1,0,1),(0,-1,1)])

    def test_selection_and_convergence(self):
        self.assertEqual(ids("1,3-4,3",4), [1,3,4])
        with self.assertRaises(ValueError):
            ids("4-1",4)
        self.assertEqual(convergence([(2,1.),(3,1.02),(4,1.03)],.05), ("converged_on_sampled_grid",2))
        self.assertIsNone(convergence([(2,1.),(3,None),(4,1.)],.05)[1])
        self.assertIsNone(convergence([(2,1.),(3,1.),(4,1.3)],.05)[1])

    def test_wrapped_skew_cell_and_auto_reimport(self):
        s = Structure(Lattice([[3,0,0],[1,4,0],[2,1,20]]),["Si","Si","Ge","Ge"],
                      [[0,0,.85],[.25,.25,.95],[.1,.2,.05],[.3,.4,.15]])
        shifted, outside = change_gap(s,{1,2},3)
        z = shifted.cart_coords[:,2]
        self.assertAlmostEqual(z[2:].min()-z[:2].max(),3)
        self.assertAlmostEqual(outside,14)
        np.testing.assert_allclose(shifted.cart_coords[1]-shifted.cart_coords[0],s.cart_coords[1]-s.cart_coords[0])
        np.testing.assert_allclose(shifted.lattice.matrix[:2],s.lattice.matrix[:2])
        with tempfile.TemporaryDirectory() as tmp:
            inp=Path(tmp)/"POSCAR"
            Poscar(s).write_file(inp)
            spec=SimpleNamespace(action="shift", structure=inp, substrate_sites="1-2", gaps=[2,3],
                                 encut=520, mesh=[3,3,1], out=Path(tmp)/"first")
            self.assertEqual(generate(spec)["count"],2)
            report=report_series(SimpleNamespace(series=spec.out,tolerance=.05))
            self.assertIsNone(report["gap_comparisons"][0]["best_sampled_gap_A"])
            spec.structure=spec.out/"model-001/interface.vasp"
            spec.out=Path(tmp)/"second"
            spec.substrate_sites="auto"
            self.assertEqual(generate(spec)["count"],2)

