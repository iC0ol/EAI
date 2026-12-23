"""Deterministic checks requiring only the public CSV and Python 3.9+."""
import copy
import json
import unittest

from score import (ARMS, CASES, HERE, INITS, MENU, NAMES, parse, read_csv, decision, frontier,
                   summarize)
from secondary import secondary, table
from matched import matched
from lesson import build


class Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.raw = read_csv()
        cls.data = parse(cls.raw)
        cls.result = summarize(cls.data)

    def test_data_and_reports(self):
        self.assertEqual(len(self.raw), 540)
        for filename, obj in (("results",self.result), ("secondary",secondary(self.data)),
                              ("matched",matched(self.data))):
            self.assertEqual(json.loads((HERE/(filename+".json")).read_text()), obj)
        self.assertEqual(build(), (HERE/"lesson.html").read_text())

    def test_sources_and_eligible(self):
        self.assertEqual(self.result["sources"]["02"], 48)
        self.assertEqual(self.result["sources"]["03"], 324)
        for b in "JL":
            group = self.result[b]["all"]
            self.assertEqual(group["eligible"], 48)
            self.assertEqual(len(self.result[b]["early"]), 6)
            self.assertEqual(sum(self.result[b][n]["eligible"] for n in NAMES), 48)
            for a in ARMS+"T":
                self.assertEqual(sum(self.result[b][n]["arms"][a]["physical"] for n in NAMES),
                                 group["arms"][a]["physical"])
            self.assertEqual([group["arms"][a]["query"] for a in ARMS], [0,48,0,48,0])
            self.assertEqual(self.result[b]["signal"], {"n":48, "gate":48, "bias":48})

    def test_rule_thresholds(self):
        def choose(cue, e):
            return decision({"eligible":1, "cue":cue, "error_m":e})
        self.assertEqual(choose(0, 0), "C")
        self.assertEqual(choose(0, -.010), "R")
        self.assertEqual(choose(1, .0099), "P")
        self.assertEqual(choose(1, .010), "C")
        self.assertEqual(choose(1, -.010), "P")
        self.assertEqual(choose(-1, -.010), "C")
        self.assertEqual(decision({"eligible":0}), "C")

    def test_reject_bad_rows(self):
        for rows in (self.raw[1:], self.raw + self.raw[:1]):
            with self.assertRaises(ValueError):
                parse(rows)
        for k, val in (("batch","Z"), ("physical","2"), ("gate","7"), ("obs","wrong"),
                       ("cue","0"), ("error_m","nan"), ("replan","1"),
                       ("correction","0.12"), ("total_calls","0"), ("source","02")):
            with self.subTest(field=k), self.assertRaises(ValueError):
                parse([dict(self.raw[0], **{k:val})]+self.raw[1:])

    def test_original_transfer(self):
        with (HERE.parent / "02_swap" / "runs.csv").open(newline="") as f:
            import csv
            rows = [r for r in csv.DictReader(f) if r["arm"] in ("S0","SS")]
        self.assertEqual(len(rows), 48)
        for r in rows:
            key = int(r["initial"]),int(r["world"]),0
            x = self.data[r["batch"]][key][{"S0":"R","SS":"B"}[r["arm"]]]
            for k in ("goal","physical","entry","stop","total_calls","hit_ms"):
                self.assertEqual("" if x[k] is None else str(x[k]),r[k])

    def test_budget_dynamic_program(self):
        for b in "JL":
            for menu in (MENU, ARMS):
                cells = self.data[b]
                # Maximum placements for each allowed budget, with at most one action per case.
                scores = [0]*49
                for k in CASES:
                    states = list(scores)
                    for q in range(49):
                        scores[q] = max(states[q-r["replan"]]+r["physical"] for a in menu
                                        for r in [cells[k][a]] if r["replan"] <= q)
                self.assertEqual(scores, frontier(cells, CASES, menu)["scores"])

    def test_no_other_key_or_self_in_fold(self):
        # Changing any L label or held-out J label cannot change that initial's choice.
        for i in INITS:
            m = copy.deepcopy(self.data)
            for b in "JL":
                for k in CASES:
                    if b == "L" or k[0] == i:
                        for a in ARMS:
                            m[b][k][a]["physical"] = 1 - m[b][k][a]["physical"]
            for menu in (MENU, ARMS):
                self.assertEqual(table(m,menu)["folds"][str(i)],table(self.data,menu)["folds"][str(i)])

    def test_matched_rows(self):
        report = matched(self.data)
        for b in "JL":
            for target in ("goal", "physical"):
                for m in report[b][target].values():
                    self.assertEqual(m["n"], 10)
                    self.assertEqual(m["free"]-m["common"], len(m["strict"]))
                    for v in m["cases"]:
                        self.assertEqual(v["strict"],bool(v["aligned"] and v["opposed"] and not
                                                          set(v["aligned"]).intersection(v["opposed"])))

    def test_example_37(self):
        for b in "JL":
            for d in (-1, 1):
                rows = self.data[b][37, 1, d]
                self.assertEqual(rows["P"]["correction"], rows["B"]["correction"])
                self.assertEqual(rows["P"]["correction"], .010)
                self.assertEqual(rows["P"]["cue"], 1)
                self.assertEqual(rows["P"]["physical"] - rows["B"]["physical"], d)


if __name__ == "__main__":
    unittest.main()
