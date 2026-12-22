"""Offline checks. Run with python3 -B -S cac/analysis/01_timing/test_audit.py."""
import json
import unittest

from audit import HERE, INITIALS, SIDES, audit, index, scores, shared_limit


class TestTiming(unittest.TestCase):
    def test_same_averages_different_pairs(self):
        # One identical pair of successes vs two complementary successes.
        self.assertEqual(scores([[1, 1], [0, 0]])["extra"], 0)
        self.assertEqual(scores([[1, 0], [0, 1]])["extra"], 1)

    def test_unknown_direction(self):
        rows = {(i, side): [int(side == -1), int(side == 1)]
                for i in INITIALS for side in SIDES}
        self.assertEqual(scores(list(rows.values()))["hindsight"], 12)
        self.assertEqual(shared_limit(rows), 6)

    def test_missing_or_duplicate(self):
        for rows in [[1], [1, 1], [1, 2, 3]]:
            with self.assertRaises(ValueError):
                index(rows, lambda n: n, [1, 2])

    def test_malformed_scores(self):
        for rows in [[], [[]], [[1, 0], [1]], [[2]], [[-1]]]:
            with self.assertRaises(ValueError):
                scores(rows)

    def test_archived_results(self):
        result = audit()
        saved = json.loads((HERE / "results.json").read_text(encoding="utf8"))
        self.assertEqual(json.loads(json.dumps(result)), saved)
        b1 = result["square"]
        self.assertEqual(b1["fixed"], [66, 72, 81, 87, 93])
        self.assertEqual(b1["hindsight"], 99)
        self.assertEqual(b1["min_extra_calls"], 5 * (63 - 34) + (125 - 34))
        self.assertEqual(result["passage"]["observed_150"]["extra_without_each_initial"],
                         [0, 0, 1, 1, 1, 1])
        self.assertEqual(result["passage"]["moving_210"]["extra"], 0)
        for key, maximum, corrected in [(1, 4, 11), (2, 5, 9)]:
            group = result["settle"][key]
            self.assertEqual(group["fixed"], [4, 4])
            self.assertEqual(group["shared_before_direction"], maximum)
            self.assertEqual(group["corrected"], corrected)
        self.assertEqual(result["mirror"]["all_failed"], ["36m"])
        for row in result["response"].values():
            self.assertEqual(row["positive"], [36, 39])
            self.assertEqual(row["goal_rescued"], [[39, "right"]])
            self.assertEqual(row["goal_lost"], [])


if __name__ == "__main__":
    unittest.main()
