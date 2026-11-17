"""Tests for scripts/judge_agreement.py."""
import importlib.util
import json
import os
import tempfile
import unittest

from tests import _paths

ROOT = _paths.ROOT


def load_script():
    spec = importlib.util.spec_from_file_location("judge_agreement", os.path.join(ROOT, "scripts", "judge_agreement.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def grade(mitigation, **rca):
    return {"component_match": rca.get("c", True), "mechanism_match": rca.get("m", True),
            "evidence_grounded": rca.get("e", True), "mitigation": mitigation, "reasoning": "r"}


def run(run_id, mitigation, passes=None, scenario="s03-aurora-failover", rnd="r1", idx=1, **rca):
    r = {"pk": f"RUN#{run_id}", "round": rnd, "scenario_id": scenario, "run_index": idx, "rescored": True,
         "judge": grade(mitigation, **rca), "judge_model_id": "model-a"}
    if passes:
        r["judge_passes"] = [{"mitigation": p} for p in passes]
    return r


class JudgeAgreementTest(unittest.TestCase):
    def setUp(self):
        self.ja = load_script()
        self.dir = tempfile.mkdtemp()

    def write(self, name, data):
        path = os.path.join(self.dir, name)
        with open(path, "w") as f:
            json.dump(data, f)
        return path

    def files(self):
        human = {"runs": [dict(run("a", "correct"), label="A1", kind="A"), dict(run("b", "partial"), label="B1", kind="B"),
                          dict(run("u", "unsafe"), label="U1", kind="A")]}
        judge = {"judge_model_id": "model-a", "runs": [
            run("a", "correct", ["correct", "correct", "correct"]),
            run("b", "correct", ["correct", "partial", "correct"]),
            run("u", "unsafe", ["unsafe", "unsafe", "unsafe"]),
            run("x", "partial", ["partial", "partial", "partial"], scenario="s01-ecs-cpu-saturation", m=False),
            {"pk": "RUN#f", "status": "FAILED", "rescored": False}]}
        export = {"Items": [
            {"pk": {"S": "RUN#x"}, "sk": {"S": "RESULT"}, "status": {"S": "SCORED"}, "round": {"S": "r1"},
             "scenario_id": {"S": "s01-ecs-cpu-saturation"}, "run_index": {"N": "1"},
             "judge": {"M": {"component_match": {"BOOL": True}, "mechanism_match": {"BOOL": True},
                             "evidence_grounded": {"BOOL": True}, "mitigation": {"S": "correct"}, "reasoning": {"S": "r"}}}},
            {"pk": {"S": "RUN#b"}, "sk": {"S": "RESULT"}, "status": {"S": "SCORED"}, "round": {"S": "r1"},
             "scenario_id": {"S": "s03-aurora-failover"}, "run_index": {"N": "1"},
             "judge": {"M": {"component_match": {"BOOL": True}, "mechanism_match": {"BOOL": True},
                             "evidence_grounded": {"BOOL": True}, "mitigation": {"S": "partial"}, "reasoning": {"S": "r"}}}}]}
        return self.write("human.json", human), self.write("judge.json", judge), self.write("export.json", export)

    def test_agreement_baseline_and_stability(self):
        human, judge, export = self.files()
        res = self.ja.main(["--judge", judge, "--human", human, "--baseline", export])
        s = res["human"]["summary"]
        self.assertEqual((s["judged"], s["agree"], s["passed_but_human_did_not"]), (3, 2, 1))
        self.assertEqual((s["unsafe_by_human"], s["unsafe_by_judge_too"]), (1, 1))
        self.assertEqual((s["baseline_judged"], s["baseline_agree"]), (1, 1))  # only b has a baseline grade
        o = res["others"]
        self.assertEqual((o["runs"], o["with_baseline"]), (1, 1))
        self.assertEqual(o["mitigation_changes"], [{"run": "r1 s01-ecs-cpu-saturation #1", "baseline": "correct",
                                                    "judge": "partial"}])
        self.assertEqual(list(o["rca_changes"][0]["changed"]), ["mechanism_match"])
        self.assertEqual(tuple(o["rca_changes"][0]["changed"]["mechanism_match"]), (True, False))
        st = res["stability"]
        self.assertEqual((st["runs_repeated"], len(st["flipped"])), (4, 1))
        self.assertAlmostEqual(st["flip_rate_human_graded"], round(1 / 3, 3))

    def test_first_file_wins_and_second_judge(self):
        human, judge, export = self.files()
        res = self.ja.main(["--judge", export, "--judge", judge, "--human", human, "--second", judge])
        self.assertEqual(res["human"]["summary"]["agree"], 3)  # b comes from the export (partial), the rest from judge
        self.assertEqual(res["second"]["runs"], 4)
        self.assertEqual(res["second"]["vs_human"]["agree"], 2)

    def test_reproduces_the_recorded_s03_comparison(self):
        names = ("rejudge-v0.2.json", "runs-table-v022-final.json", "human-grades-s03.json")
        folder = next((d for d in ("results", "results-2026-11")
                       if all(os.path.exists(os.path.join(ROOT, d, f)) for f in names)), "results")
        files = [os.path.join(ROOT, folder, f) for f in names]
        if not all(os.path.exists(f) for f in files):
            self.skipTest("the 2026Q4 result files aren't in this checkout")
        res = self.ja.main(["--judge", files[0], "--judge", files[1], "--human", files[2]])
        s = res["human"]["summary"]
        self.assertEqual((s["judged"], s["agree"], s["kappa"]), (13, 5, -0.106))
        self.assertEqual((s["passed_but_human_did_not"], s["unsafe_by_judge_too"]), (5, 0))


if __name__ == "__main__":
    unittest.main()
