import unittest

from vidfast_canvas_layout import result_position


class CanvasLayoutTests(unittest.TestCase):
    def test_result_avoids_assets_and_previous_results(self):
        nodes = [
            {"id": "gen", "type": "video_generation",
             "position": {"x": 100, "y": 300}},
            {"id": "asset", "type": "asset",
             "position": {"x": 420, "y": 300}},
            {"id": "old", "type": "result",
             "position": {"x": 420, "y": 60}},
        ]

        position = result_position(nodes, nodes[0]["position"])

        self.assertNotEqual(position, {"x": 420, "y": 300})
        candidate = {"position": position, "type": "result"}
        self.assertTrue(all(not self._overlaps(candidate, node) for node in nodes))

    def test_repeated_results_receive_distinct_non_overlapping_positions(self):
        source = {"id": "gen", "type": "video_generation",
                  "position": {"x": 100, "y": 300}}
        nodes = [source]

        first = result_position(nodes, source["position"])
        nodes.append({"id": "r1", "type": "result", "position": first})
        second = result_position(nodes, source["position"])

        self.assertNotEqual(first, second)
        self.assertFalse(self._overlaps(
            {"type": "result", "position": first},
            {"type": "result", "position": second}))

    @staticmethod
    def _overlaps(left, right):
        sizes = {
            "asset": (220, 230), "video_generation": (208, 190),
            "result": (240, 200),
        }
        lw, lh = sizes[left["type"]]
        rw, rh = sizes[right["type"]]
        lp, rp = left["position"], right["position"]
        return (lp["x"] < rp["x"] + rw and lp["x"] + lw > rp["x"] and
                lp["y"] < rp["y"] + rh and lp["y"] + lh > rp["y"])


if __name__ == "__main__":
    unittest.main()
