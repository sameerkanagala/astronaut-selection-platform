"""Run with: python -m unittest discover tests"""
import base64
import copy
import json
import os
import re
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.pop("S3_BUCKET_NAME", None)

import app as webapp
import data_loader
import lineage
import signing
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from astronaut_eval.policy import (PRESETS, policy_from_dict, policy_to_dict,
                                   policy_version, validate_policy)
from astronaut_eval.stub_agents import StubOrchestrator
from lineage import build_lineage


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
        self.assertEqual(run["lineage"]["policy"], run["policy"]["version"])
        self.assertEqual(len(run["lineage"]["applications"]), len(run["decisions"]))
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


class Lineage(unittest.TestCase):
    def setUp(self):
        self.apps = data_loader.load_applications()
        self.policy = copy.deepcopy(PRESETS["deep_space"])

    def test_same_lineage_gives_the_same_decisions(self):
        def run():
            orch = webapp._build_redaction_only_orchestrator(self.policy)
            ds = [webapp.decision_to_dict(orch.evaluate(a)) for a in self.apps]
            return build_lineage(self.policy, self.apps)["id"], [
                (d["app_id"], d["weighted_score"], d["review_type"], d["final_outcome"]) for d in ds]
        self.assertEqual(run(), run())

    def test_each_part_changes_the_run_id(self):
        base = build_lineage(self.policy, self.apps)
        self.policy.approve_threshold += 1
        policy = build_lineage(self.policy, self.apps)
        self.assertNotEqual(policy["id"], base["id"])
        self.assertEqual(policy["rubric"], base["rubric"])
        self.policy.approve_threshold -= 1

        edited = copy.deepcopy(self.apps)
        edited[3].flight_hours += 1
        apps = build_lineage(self.policy, edited)
        self.assertNotEqual(apps["id"], base["id"])
        self.assertEqual([a != b for a, b in zip(apps["applications"], base["applications"])].count(True), 1)

        for name in ("build_version", "rubric_version"):
            with mock.patch.object(lineage, name, return_value="other"):
                self.assertNotEqual(build_lineage(self.policy, self.apps)["id"], base["id"])

    def test_build_comes_from_railway(self):
        with mock.patch.dict(os.environ, {"RAILWAY_GIT_COMMIT_SHA": "a" * 40}):
            lineage.build_version.cache_clear()
            self.assertEqual(lineage.build_version(), "a" * 40)
        lineage.build_version.cache_clear()


class Signing(unittest.TestCase):
    NAME = "results_20260101_000000_abc123.json"

    def setUp(self):
        key = Ed25519PrivateKey.generate()
        public = key.public_key().public_bytes_raw()
        self.key_id = signing.key_id(public)
        for p in (mock.patch.dict(os.environ, {"RUN_SIGNING_KEY": base64.b64encode(key.private_bytes_raw()).decode()}),
                  mock.patch.object(signing, "_public_keys", lambda: {self.key_id: base64.b64encode(public).decode()})):
            p.start()
            self.addCleanup(p.stop)
        self.run_ = {"filename": self.NAME, "decisions": [{"name": "Zoë", "final_outcome": "declined", "score": 94.0}]}
        self.run_["signature"] = signing.sign(self.run_)

    def test_valid_until_anything_changes(self):
        downloaded = json.loads(json.dumps(self.run_, indent=2))
        self.assertEqual(signing.check(downloaded, self.NAME), "valid")
        downloaded["decisions"][0]["final_outcome"] = "approved"
        self.assertEqual(signing.check(downloaded, self.NAME), "invalid")
        self.assertEqual(signing.check({**self.run_, "extra": 1}), "invalid")

    def test_run_copied_over_another_file_is_invalid(self):
        self.assertEqual(signing.check(self.run_, "results_20260102_000000_abc123.json"), "invalid")

    def test_other_key_and_damaged_signature(self):
        sig = self.run_["signature"]
        self.assertEqual(signing.check({**self.run_, "signature": {**sig, "key_id": "key-x"}}), "unknown_key")
        for bad in ({**sig, "value": "AAAA"}, {**sig, "value": None}, "text", {"value": "x"}):
            self.assertNotEqual(signing.check({**self.run_, "signature": bad}), "valid")

    def test_missing_or_bad_key_saves_unsigned(self):
        for value in ("", "not a key"):
            with mock.patch.dict(os.environ, {"RUN_SIGNING_KEY": value}), self.assertLogs(signing.log) if value else mock.MagicMock():
                self.assertIsNone(signing.sign(self.run_))
        self.assertEqual(signing.check({"filename": self.NAME}), "unsigned")

    def test_edited_file_is_caught_when_loaded(self):
        cwd = os.getcwd()
        with tempfile.TemporaryDirectory() as tmp:
            os.chdir(tmp)
            try:
                name = data_loader.save_results("abc1234567", [{"final_outcome": "declined"}])
                data_loader._result_cache.clear()
                self.assertEqual(data_loader.load_result(name)["signature_check"], "valid")
                path = os.path.join("results", name)
                with open(path) as f:
                    text = f.read()
                self.assertNotIn(os.environ["RUN_SIGNING_KEY"], text)
                with open(path, "w") as f:
                    f.write(text.replace("declined", "approved"))
                data_loader._result_cache.clear()
                self.assertEqual(data_loader.load_result(name)["signature_check"], "invalid")
            finally:
                os.chdir(cwd)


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
