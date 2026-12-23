import struct
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))

import face_anim as fa  # noqa: E402
import tool_paths  # noqa: E402

tool_paths.ensure_numpy_path()  # numpy from setup_tools.py's bin folder, if not installed
try:
    import numpy  # noqa: F401
    import lipsync as ls
except ImportError:  # the lip sync model needs numpy
    ls = None


def _export_data(names: list[int], stream: bytes) -> bytes:
    """Export data laid out as a cooked curve animation's (after its properties)."""
    head = bytes(range(16)) + b"\x01\x00" + struct.pack("<iii", 1, 1234, 0)
    head += struct.pack("<i", len(names)) + b"".join(struct.pack("<ii", n, 0) for n in names)
    path = fa.CODEC_PATH
    return (head + bytes(12) + struct.pack("<i", len(path)) + path + struct.pack("<i", len(stream)) + stream
            + struct.pack("<i", 1))


class FaceAnimTests(unittest.TestCase):
    def curves(self):
        return [fa.Curve("CTRL_expressions_jawOpen", [0.0, 0.5, 1.0], [0.0, 0.8, 0.1], [0.0, 0.2, 0.0],
                         [0.0, 0.3, 0.0]),
                fa.Curve("CTRL_expressions_eyeBlinkL", [0.0, 1.0], [0.0, 0.0], [0.0, 0.0], [0.0, 0.0])]

    def test_stream_round_trip(self):
        curves = self.curves()
        back = fa.decode_stream(fa.encode_stream(curves), [c.name for c in curves])
        self.assertEqual(len(back), 2)
        self.assertEqual(back[0].times, [0.0, 0.5, 1.0])
        self.assertAlmostEqual(back[0].values[1], 0.8, places=6)
        self.assertAlmostEqual(back[0].arrive[1], 0.2, places=6)
        self.assertAlmostEqual(back[0].leave[1], 0.3, places=6)

    def test_rebuild_replaces_names_and_stream_only(self):
        old = self.curves()[:1]
        data = _export_data([0], fa.encode_stream(old))
        new = self.curves()
        rebuilt = fa.rebuild(data, new, {"CTRL_expressions_jawOpen": 0, "CTRL_expressions_eyeBlinkL": 7})
        self.assertEqual(rebuilt[:30], data[:30])  # header kept
        self.assertTrue(rebuilt.endswith(struct.pack("<i", 1)))  # trailer kept
        at = fa._layout(rebuilt, "test")
        self.assertEqual(at["count"], 2)
        self.assertEqual(struct.unpack_from("<4i", rebuilt, at["names_at"]), (0, 0, 7, 0))
        stream = rebuilt[at["stream_at"] + 4:at["stream_end"]]
        self.assertEqual(fa.decode_stream(stream, ["a", "b"])[1].times, [0.0, 1.0])
        self.assertEqual(fa.rebuild(data, old, {"CTRL_expressions_jawOpen": 0}), data)

    def test_sample_is_cubic_between_keys(self):
        curve = fa.Curve("x", [0.0, 1.0], [0.0, 1.0], [0.0, 0.0], [0.0, 0.0])
        self.assertAlmostEqual(curve.sample(0.5), 0.5)
        self.assertAlmostEqual(curve.sample(0.25), 0.15625)
        self.assertEqual(curve.sample(-1), 0.0)
        self.assertEqual(curve.sample(2), 1.0)

    def test_from_frames_drops_keys_a_line_predicts(self):
        frames = [[i / 10, 0.5] for i in range(11)]  # a ramp and a constant
        ramp, flat = fa.from_frames(["ramp", "flat"], frames)
        self.assertEqual(len(ramp.times), 2)
        self.assertEqual(len(flat.times), 2)
        bumpy = fa.from_frames(["b"], [[0.0], [0.5], [0.0]])[0]
        self.assertEqual(bumpy.values, [0.0, 0.5, 0.0])
        self.assertEqual(bumpy.arrive[1], 0.0)  # a peak gets a flat tangent: no overshoot


@unittest.skipIf(ls is None, "needs numpy")
class LipsyncTests(unittest.TestCase):
    def test_dtw_follows_a_delay(self):
        import numpy as np

        rng = np.random.default_rng(1)
        a = rng.standard_normal((40, 8))
        b = np.concatenate([a[:10], a[10:11].repeat(5, 0), a[10:]])  # a held for 5 frames
        path = ls.dtw_path(a, b)
        self.assertEqual(path[0], (0, 0))
        self.assertEqual(path[-1], (39, 44))
        self.assertIn((20, 25), path)

    def test_sample_curves_matches_curve_sample(self):
        import numpy as np

        curve = fa.Curve("x", [0.0, 0.4, 1.0], [0.0, 1.0, 0.2], [0.0, 0.5, 0.0], [0.0, -0.5, 0.0])
        anim = fa.FaceAnim([curve])
        times = np.array([0.0, 0.1, 0.4, 0.7, 1.0, 1.5])
        got = ls.sample_curves(anim, ["x", "missing"], len(times), times)
        for t, value in zip(times, got[:, 0]):
            self.assertAlmostEqual(float(value), curve.sample(float(t)), places=5)
        self.assertTrue((got[:, 1] == 0).all())

    def test_model_learns_a_simple_mapping(self):
        import numpy as np

        rng = np.random.default_rng(0)
        x = rng.standard_normal((2000, 6)).astype(np.float32)
        y = np.stack([np.tanh(x[:, 0]), 0.5 * x[:, 1]], 1).astype(np.float32)
        groups = np.arange(2000) // 20
        model = ls.train(x, y, groups, ["a", "b"], epochs=20, hidden=32, log=lambda m: None)
        self.assertGreater(model.meta["scores"]["a"], 0.6)
        self.assertGreater(model.meta["scores"]["b"], 0.6)
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "m.npz"
            model.save(path)
            again = ls.MouthModel.load(path)
        self.assertTrue(np.allclose(again.predict(x[:5]), model.predict(x[:5])))


if __name__ == "__main__":
    unittest.main()
