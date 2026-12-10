import argparse
import hashlib
import importlib.util
import json
import math
import tempfile
import unittest
from pathlib import Path

from app.cluster_models import register


AL = Path(__file__).resolve().parents[1] / "examples" / "Al" / "POSCAR"


class ClusterModelTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.output = Path(self.temp.name) / "model"
        self.parser = argparse.ArgumentParser()
        register(self.parser.add_subparsers(required=True))

    def model(self, *args):
        parsed = self.parser.parse_args([*map(str, args), "--out", str(self.output)])
        return parsed.handler(parsed)

    @unittest.skipUnless(importlib.util.find_spec("pymatgen"), "pymatgen required")
    def test_inclined_fcc_planes_and_each_side_vacuum(self):
        import numpy as np
        from pymatgen.core import Structure
        from pymatgen.core.surface import SlabGenerator

        result = self.model("slab", AL, "--miller", 1, 1, 1, "--layers", 3, "--vacuum", 8)
        manifest = json.loads(Path(result["manifest"]).read_text(encoding="utf-8"))
        self.assertEqual(manifest["input"]["sha256"], hashlib.sha256(AL.read_bytes()).hexdigest())
        self.assertEqual(manifest["parameters"]["miller"], [1, 1, 1])
        slab = Structure.from_file(self.output / "POSCAR")
        a, b, c = slab.lattice.matrix
        n = np.cross(a, b)
        n /= np.linalg.norm(n)
        h = slab.cart_coords @ n
        self.assertEqual(len(set(np.round(h, 6))), 3)
        self.assertAlmostEqual(h.min(), 8)
        self.assertAlmostEqual(c @ n - h.max(), 8)
        # The FCC (111) layer separation and nearest-neighbor distance are known analytically.
        self.assertAlmostEqual(np.ptp(h), 2 * 4.05 / math.sqrt(3))
        self.assertAlmostEqual(slab.distance_matrix[np.triu_indices(len(slab), 1)].min(),
                               4.05 / math.sqrt(2))
        bulk = Structure.from_file(AL)
        raw = SlabGenerator(bulk, (1, 1, 1), 3, 8, in_unit_planes=True,
                            primitive=False).get_slab(shift=0)
        np.testing.assert_allclose(slab.lattice.matrix[:2], raw.lattice.matrix[:2], atol=1e-8)

    @unittest.skipUnless(importlib.util.find_spec("pymatgen"), "pymatgen required")
    def test_surface_species_follow_normal(self):
        from pymatgen.core import Lattice, Structure
        from app.core.slab_builder import _surface_species

        lattice = Lattice([[4, 0, -4], [0, 4, -4], [0, 0, 20]])
        slab = Structure(lattice, ["Na", "Cl"], [[0, 0, 0.30], [0.9, 0.9, 0.45]])
        self.assertEqual(_surface_species(slab), (["Cl"], ["Na"]))

    @unittest.skipUnless(importlib.util.find_spec("pymatgen"), "pymatgen required")
    def test_interface_candidates_and_repeated_output(self):
        from pymatgen.core import Structure

        result = self.model("interface", AL, AL, "--substrate-miller", 0, 0, 1,
                            "--film-miller", 0, 0, 1, "--substrate-layers", 2,
                            "--film-layers", 2, "--gap", 2.1, "--max-area", 40, "--limit", 2)
        self.assertEqual(result["count"], 2)
        meta = json.loads(Path(result["manifest"]).read_text(encoding="utf-8"))
        for number, row in enumerate(meta["models"], 1):
            self.assertEqual(row["geometry_rank"], number)
            self.assertEqual(row["gap_angstrom"], 2.1)
            self.assertEqual(row["atoms"], len(Structure.from_file(self.output / row["poscar"])))
        self.assertNotEqual(meta["models"][0]["lateral_offset_fractional"], meta["models"][1]["lateral_offset_fractional"])
        with self.assertRaises(FileExistsError):
            self.model("slab", AL)
        self.assertEqual(json.loads(Path(result["manifest"]).read_text(encoding="utf-8")), meta)

    def test_failed_model_leaves_no_output(self):
        with self.assertRaisesRegex(ValueError, "Miller"):
            self.model("slab", AL, "--miller", 0, 0, 0)
        with self.assertRaisesRegex(ValueError, "gap"):
            self.model("interface", AL, AL, "--gap", -1, 2.5)
        with self.assertRaises(FileNotFoundError):
            self.model("slab", self.output.parent / "missing.cif")
        self.assertFalse(self.output.exists())


if __name__ == "__main__":
    unittest.main()
