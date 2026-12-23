"""Checks for donor leakage, counting, and the lightweight result export."""
import json
import unittest
from itertools import product

from summarize import (CASES, HERE, INITIALS, contrast, matrix, parse, read_csv, shift,
                       summarize)
from supplement import review
from lesson import build


class Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rows = read_csv()
        cls.data = parse(cls.rows)

    def test_export(self):
        result = json.loads((HERE / "results.json").read_text())
        self.assertEqual(json.loads(json.dumps(summarize(self.data))), result)
        for b in "JL":
            self.assertEqual(result[b]["arms"]["S0"]["physical"], 4)
            self.assertEqual(result[b]["arms"]["S0"]["goal"], 5)
            for layer in result[b]["limits"].values():
                for m in layer.values():
                    self.assertLessEqual(max(m["U"], m["D"], m["F"]), m["V"])
                    self.assertGreaterEqual(m["U"] * 2, m["D"] + m["F"])
                self.assertLessEqual(layer["coupled"]["U"], layer["crossed"]["U"])

    def test_absolute_donor(self):
        # Every world needs its own image. A shared donor can win only once per pair.
        rows = {(i, s, a): {"y": int(a == "S0")} for i, s in CASES for a in ("S0", "X0")}
        def scores():
            q = matrix(rows, "y", [(-1, 0), (1, 0)], "S0", "X0")
            return q["D"], q["F"], q["U"], q["V"]
        self.assertEqual(scores(), (12, 0, 6, 12))
        # Left image always wins, even with a right-moving gate.
        for i in INITIALS:
            rows[i, 1, "S0"]["y"] = 0
            rows[i, 1, "X0"]["y"] = 1
        self.assertEqual(scores(), (6, 6, 12, 12))

    def test_refuse_bad_data(self):
        for rows in (self.rows[1:], self.rows + self.rows[:1]):
            with self.assertRaises(ValueError):
                parse(rows)
        for key, value in [("world", "0"), ("arm", "unknown"), ("physical", "2"),
                           ("model_view", "1"), ("book1", "nan"), ("a5", "9"),
                           ("total_calls", "999"), ("cue", "1")]:
            with self.subTest(key=key), self.assertRaises(ValueError):
                parse([dict(self.rows[0], **{key: value})] + self.rows[1:])

    def test_same_motion_projection(self):
        x = self.data["J", 39, 1, "S0"]
        self.assertEqual(set(shift(x, x).values()), {0})
        y = self.data["J", 39, 1, "X0"]
        self.assertAlmostEqual(shift(x, y)["hand_mm"], -shift(y, x)["hand_mm"])

    def test_contact_censoring_only_for_motion(self):
        rows = {(i, s, a): dict(self.data["J", i, s, a], hit_ms=None)
                for i, s in CASES for a in ("S0", "X0")}
        baseline = contrast(rows, "S0-X0")
        rows[36, 1, "X0"]["hit_ms"] = 200
        changed = contrast(rows, "S0-X0")
        self.assertEqual(changed["physical"], baseline["physical"])
        self.assertEqual(changed["excluded"], ["36R"])
        self.assertEqual(changed["motion"]["hand_mm"]["n"], 11)

    def test_all_fixed_rules_and_switches(self):
        extra = review(self.data)
        self.assertEqual(extra, json.loads((HERE / "supplement.json").read_text()))
        for b in "JL":
            for target in ("physical", "goal"):
                def value(plan):
                    n = 0
                    for i, sign in zip(INITIALS, plan):
                        for world in (-1, 1):
                            a = "S0" if sign == 0 else "SS" if world == sign else "SX"
                            n += self.data[b, i, world, a][target]
                    return n
                choices = [value(p) for p in product((-1, 0, 1), repeat=6)]
                self.assertEqual((len(choices), max(choices)), (729, 6))
                self.assertEqual(max(choices), extra[b]["fixed_limit"])
        # Enumerate all 4,096 binary schedules, including the shared-key restriction.
        scores = []
        for schedule in product(("S0", "SS"), repeat=12):
            totals = [sum(self.data[b, i, s, a]["physical"]
                          for (i, s), a in zip(CASES, schedule)) for b in "JL"]
            scores.append((*totals, schedule.count("SS")))
        for idx, b in enumerate("JL"):
            best = max(x[idx] for x in scores)
            self.assertEqual(best, extra[b]["oracle"])
            self.assertEqual(min(x[2] for x in scores if x[idx] == best), extra[b]["min_pulses"])
        self.assertEqual(min(n for j, l, n in scores if j == l == 11),
                         extra["shared"]["min_pulses_for_max_sum"])

    def test_lesson_generated_from_export(self):
        self.assertEqual(build(), (HERE / "lesson.html").read_text())


if __name__ == "__main__":
    unittest.main()
