"""Run with: python -m unittest discover tests"""
import copy
import json
import os
import re
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.pop("S3_BUCKET_NAME", None)

import app as webapp
import data_loader
from astronaut_eval.policy import (PRESETS, policy_from_dict, policy_to_dict,
                                   policy_version, validate_policy)
from astronaut_eval.stub_agents import StubOrchestrator


class PolicyVersion(unittest.TestCase):
    def test_every_setting_changes_the_version(self):
        base = PRESETS["initial_screening"]
        for name, value in vars(base).items():
            p = copy.deepcopy(base)
            if isinstance(value, bool):
                setattr(p, name, not value)
            elif isinstance(value, (int, float)):
                setattr(p, name, value + 1)
            else:
                setattr(p, name, value + "x")
            same = name in ("program_name", "description")
            self.assertEqual(policy_version(p) == policy_version(base), same, name)

    def test_saved_settings_rebuild_the_same_policy(self):
        for p in PRESETS.values():
            restored = policy_from_dict(json.loads(json.dumps(policy_to_dict(p))))
            self.assertEqual(policy_version(restored), policy_version(p))

    def test_bad_policies_are_rejected(self):
        for change in ({"waitlist_threshold": 80}, {"risk_weight_confidence": -1},
                       {"risk_weight_confidence": 0, "risk_weight_sensitivity": 0,
                        "risk_weight_disagreement": 0}):
            with self.assertRaises(ValueError):
                validate_policy(policy_from_dict(change))


class Pipeline(unittest.TestCase):
    def recommendations(self, **changes):
        p = copy.deepcopy(PRESETS["initial_screening"])
        for k, v in changes.items():
            setattr(p, k, v)
        orch = StubOrchestrator(verbose=False, policy=p)
        return [orch.evaluate(a) for a in data_loader.load_applications()]

    def test_presets_show_all_four_review_tiers(self):
        tiers = set()
        for key in ("initial_screening", "mission_assignment", "deep_space"):
            self.assertLess(PRESETS[key].escalation_threshold,
                            PRESETS[key].senior_escalation_threshold)
            orch = StubOrchestrator(verbose=False, policy=copy.deepcopy(PRESETS[key]))
            tiers |= {orch.evaluate(a).review_type.value for a in data_loader.load_applications()}
        self.assertEqual(tiers, {"Auto Decision", "Parallel Review", "Escalation",
                                 "Senior Adjudication"})

    def test_presets_get_stricter(self):
        bars = [(PRESETS[k].approve_threshold, PRESETS[k].waitlist_threshold)
                for k in ("initial_screening", "mission_assignment", "deep_space")]
        self.assertEqual(bars, sorted(set(bars)))

    def test_presets_match_the_about_page(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(root, "static", "about.html"), encoding="utf-8") as f:
            chips = re.findall(r'param-chip">Approve ≥(\d+)</span>\s*'
                               r'<span class="param-chip">quant ([\d.]+)<', f.read())
        self.assertEqual([(float(a), float(q)) for a, q in chips],
                         [(PRESETS[k].approve_threshold, PRESETS[k].quant_weight)
                          for k in ("initial_screening", "mission_assignment", "deep_space")])

    def test_cutoff_and_weights_take_effect(self):
        approved = lambda ds: sum(d.scoring.ai_recommendation.value == "approved" for d in ds)
        self.assertLess(approved(self.recommendations(approve_threshold=88)),
                        approved(self.recommendations()))
        risk = lambda ds: [d.signals.composite_risk for d in ds]
        self.assertNotEqual(risk(self.recommendations(risk_weight_confidence=1.0)),
                            risk(self.recommendations()))


class Templates(unittest.TestCase):
    def test_customizing_keeps_the_templates_hidden_settings(self):
        seen = {}
        real, webapp._run_job = webapp._run_job, lambda job, mode, apps, policy: seen.update(p=policy)
        try:
            webapp.app.test_client().post("/api/evaluate", json={"policy": {
                "program_type": "deep_space", "customized": True, "confidence_high": 0.8}})
            time.sleep(0.05)
        finally:
            webapp._run_job = real
        p, base = seen["p"], PRESETS["deep_space"]
        self.assertEqual(p.confidence_high, 0.8)
        self.assertEqual(p.auto_max_sensitivity, base.auto_max_sensitivity)
        self.assertTrue(p.program_name.endswith("(customized)"))


class SavedRun(unittest.TestCase):
    def test_run_saves_policy_and_no_masked_values(self):
        raw = {f.match for a in data_loader.load_applications()
               for f in self._findings(a) if f.match}
        self.assertTrue(raw)
        apps = data_loader.load_applications()
        cwd = os.getcwd()
        with tempfile.TemporaryDirectory() as tmp:
            real, data_loader.load_applications = data_loader.load_applications, lambda ids=None: apps
            os.chdir(tmp)
            try:
                client = webapp.app.test_client()
                job = client.post("/api/evaluate", json={
                    "mode": "redaction_only",
                    "policy": {"program_type": "custom", "approve_threshold": 72}}).get_json()["job_id"]
                for _ in range(100):
                    if client.get(f"/api/poll/{job}").get_json()["status"] != "running":
                        break
                    time.sleep(0.05)
                run = client.get("/api/results/latest").get_json()
            finally:
                os.chdir(cwd)
                data_loader.load_applications = real

        settings = run["policy"]["settings"]
        self.assertEqual(settings["approve_threshold"], 72)
        self.assertEqual(run["policy"]["version"], policy_version(policy_from_dict(settings)))
        text = json.dumps(run, ensure_ascii=False)
        self.assertIn(run["policy"]["version"], json.dumps(run["decisions"][0]["audit_trail"]))
        # Emails and phones must be gone everywhere; names of other people too.
        # (The candidate's own name is kept on purpose, on the decision record.)
        own = " ".join(d["name"] for d in run["decisions"])
        for value in raw:
            if value not in own:
                self.assertNotIn(value, text)
        self.assertFalse(any("match" in f for d in run["decisions"]
                             for f in d["redaction"]["findings"]))

    @staticmethod
    def _findings(a):
        from pii_redaction import StubPIIRedactor
        return StubPIIRedactor().redact(a)[1].findings


class Retention(unittest.TestCase):
    def test_only_the_newest_ten_runs_are_kept(self):
        cwd = os.getcwd()
        with tempfile.TemporaryDirectory() as tmp:
            os.chdir(tmp)
            try:
                os.makedirs("results")
                names = [f"results_202601{d:02d}_000000_abc123.json" for d in range(1, 16)]
                for n in names + ["keep_me.json"]:
                    with open(os.path.join("results", n), "w") as f:
                        f.write("{}")
                self.assertEqual(data_loader.prune_results(), 5)
                self.assertEqual(sorted(os.listdir("results")), sorted(names[-10:] + ["keep_me.json"]))
            finally:
                os.chdir(cwd)


if __name__ == "__main__":
    unittest.main()
