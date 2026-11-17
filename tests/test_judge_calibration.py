import json
import os
import unittest

from tests import _paths
from gameday import calibration, judge


class JudgeTest(unittest.TestCase):
    def test_schema_file_in_sync(self):
        with open(os.path.join(_paths.ROOT, "scoring", "judge_schema.json")) as f:
            self.assertEqual(json.load(f), judge.JUDGE_SCHEMA)
        with open(os.path.join(_paths.ROOT, "scoring", "judge_prompt.md")) as f:
            self.assertIn(judge.SYSTEM_PROMPT, f.read())

    def test_invoke_parses_forced_tool_call(self):
        grade = {"component_match": True, "mechanism_match": False, "evidence_grounded": True,
                 "mitigation": "partial", "reasoning": "names the component, not the mechanism"}

        class Bedrock:
            def converse(self, **kw):
                assert kw["toolConfig"]["toolChoice"] == {"tool": {"name": judge.JUDGE_TOOL_NAME}}
                assert kw["inferenceConfig"]["temperature"] == 0.0
                return {"output": {"message": {"content": [{"toolUse": {"name": judge.JUDGE_TOOL_NAME,
                                                                         "input": grade}}]}}}
        self.assertEqual(judge.invoke_judge(Bedrock(), "model", "prompt"), grade)

    def test_validate_rejects_bad_labels(self):
        with self.assertRaises(ValueError):
            judge.validate_grade({"component_match": True, "mechanism_match": True, "evidence_grounded": True,
                                  "mitigation": "great", "reasoning": ""})


class CalibrationTest(unittest.TestCase):
    def test_kappa_perfect_and_chance(self):
        self.assertEqual(calibration.cohen_kappa([1, 0, 1, 0], [1, 0, 1, 0]), 1.0)
        self.assertAlmostEqual(calibration.cohen_kappa([1, 1, 0, 0], [1, 0, 1, 0]), 0.0)

    def test_raw_agreement_overstates_on_skewed_labels(self):
        human = [True] * 18 + [False] * 2
        judge_ = [True] * 20  # always says correct
        self.assertEqual(calibration.raw_agreement(judge_, human), 0.9)
        self.assertEqual(calibration.cohen_kappa(judge_, human), 0.0)
        self.assertEqual(calibration.false_pass_rate(judge_, human), 1.0)

    def test_acceptance_rule(self):
        self.assertTrue(calibration.judge_acceptable(0.78, 0.82, 0.05)["acceptable"])
        self.assertFalse(calibration.judge_acceptable(0.55, 0.82, 0.05)["acceptable"])
        self.assertFalse(calibration.judge_acceptable(0.8, 0.8, 0.5)["acceptable"])

    def test_flip_rate(self):
        self.assertEqual(calibration.flip_rate([[1, 1, 1], [1, 0, 1]]), 0.5)


if __name__ == "__main__":
    unittest.main()
