"""
Selection Policy
================
Externalises routing logic into mission-specific, configurable policy objects.
Different selection programmes (initial candidate screening vs. deep-space mission
assignment) can have different risk tolerances, scrutiny levels, and escalation
requirements without changing core infrastructure.

Each policy controls:
  - Confidence thresholds          (when AI confidence is sufficient)
  - Decision sensitivity rules     (cost of a wrong selection)
  - Disagreement tolerance         (how much signal divergence triggers escalation)
  - Escalation thresholds          (composite risk scores for each routing tier)
  - Human oversight requirements   (mandatory review rules)
"""
import hashlib
import json
from dataclasses import dataclass, field
from typing import Literal


AwardSensitivity = Literal["low", "medium", "high"]


@dataclass
class ProgramPolicy:
    """
    A complete routing and governance policy for one selection programme.
    All thresholds are on a 0-1 scale unless otherwise noted.
    """

    # ── Identity ──────────────────────────────────────────────────────────────
    program_name: str = "Custom Programme"
    program_type: str = "custom"       # initial_screening | mission_assignment | deep_space | custom
    description:  str = ""

    # ── Decision cutoffs (rubric score, 0-100) ────────────────────────────────
    approve_threshold:  float = 70.0   # >= this: approve (AI and reviewers)
    waitlist_threshold: float = 50.0   # >= this: waitlist, below: decline

    # ── Composite risk weights (normalised, so they need not sum to 1) ────────
    risk_weight_confidence:   float = 0.35
    risk_weight_sensitivity:  float = 0.35
    risk_weight_disagreement: float = 0.30

    # ── Confidence thresholds ─────────────────────────────────────────────────
    confidence_high: float = 0.78      # >= this: AI has strong signal
    confidence_low:  float = 0.50      # < this: AI signal is weak

    # ── Decision sensitivity ──────────────────────────────────────────────────
    cutoff_zone_pts:   float = 5.0     # pts from approve/waitlist boundary = high sensitivity
    award_sensitivity: AwardSensitivity = "medium"
    # Sensitivity score contribution per level: low=0.10  medium=0.20  high=0.35

    # ── Disagreement signals ──────────────────────────────────────────────────
    disagreement_tolerance:       float = 0.45
    evidence_mismatch_threshold:  float = 0.35
    rubric_variance_threshold:    float = 0.25

    # ── Routing thresholds (composite risk score 0-1) ─────────────────────────
    auto_max_sensitivity:        float = 0.25
    escalation_threshold:        float = 0.55
    senior_escalation_threshold: float = 0.75

    # ── Mandatory oversight rules ─────────────────────────────────────────────
    require_human_near_cutoff:   bool  = False
    min_reviewers_escalated:     int   = 1
    senior_adjudication_enabled: bool  = True

    # ── Simulated disagreement controls ──────────────────────────────────────
    reviewer_strictness:   float = 0.20
    disagreement_sim_rate: float = 0.25
    reviewer_noise_sigma:  float = 2.5

    # ── Signal hierarchy ──────────────────────────────────────────────────────
    # Quantitative (verifiable):  Technical Expertise + Physical/Medical Fitness
    # Qualitative  (assessed):    Mission Experience  + Psychological Readiness
    quant_weight: float = 0.50

    # ── Fairness & governance ─────────────────────────────────────────────────
    fairness_monitoring: bool = True
    audit_all_decisions: bool = True


# ── Programme Presets ──────────────────────────────────────────────────────────

PRESETS: dict[str, ProgramPolicy] = {

    "initial_screening": ProgramPolicy(
        program_name="Initial Candidate Screening",
        program_type="initial_screening",
        description=(
            "Large applicant pool, early elimination round. Optimised for throughput. "
            "AI automation encouraged for clear-cut cases. Human review reserved "
            "for ambiguous candidates. Generous threshold — err on side of inclusion."
        ),
        approve_threshold=65.0, waitlist_threshold=48.0,
        confidence_high=0.78, confidence_low=0.50,
        cutoff_zone_pts=5.0, award_sensitivity="low",
        disagreement_tolerance=0.50, evidence_mismatch_threshold=0.40,
        rubric_variance_threshold=0.28, auto_max_sensitivity=0.30,
        escalation_threshold=0.60, senior_escalation_threshold=0.80,
        require_human_near_cutoff=False, min_reviewers_escalated=1,
        senior_adjudication_enabled=True, fairness_monitoring=True,
        reviewer_strictness=0.10, disagreement_sim_rate=0.15, reviewer_noise_sigma=2.0,
        quant_weight=0.55,
    ),

    "mission_assignment": ProgramPolicy(
        program_name="Mission Assignment Selection",
        program_type="mission_assignment",
        description=(
            "Assigning candidates to specific missions. Every error carries operational "
            "and crew safety cost. Stricter thresholds, mandatory human review near "
            "cutoffs, higher reviewer disagreement rate, elevated approval bar."
        ),
        approve_threshold=70.0, waitlist_threshold=52.0,
        confidence_high=0.85, confidence_low=0.60,
        cutoff_zone_pts=8.0, award_sensitivity="high",
        disagreement_tolerance=0.35, evidence_mismatch_threshold=0.30,
        rubric_variance_threshold=0.22, auto_max_sensitivity=0.15,
        escalation_threshold=0.48, senior_escalation_threshold=0.68,
        require_human_near_cutoff=True, min_reviewers_escalated=2,
        senior_adjudication_enabled=True, fairness_monitoring=True,
        reviewer_strictness=0.45, disagreement_sim_rate=0.40, reviewer_noise_sigma=3.0,
        quant_weight=0.65,
    ),

    "deep_space": ProgramPolicy(
        program_name="Deep Space / Long-Duration Mission",
        program_type="deep_space",
        description=(
            "Crewed deep-space or long-duration mission (18+ months, no abort option). "
            "Maximum scrutiny, mandatory human oversight, full audit trails. "
            "AI is advisory only. Strictest approval bar, high disagreement simulation, "
            "senior adjudication for the highest-risk cases."
        ),
        approve_threshold=74.0, waitlist_threshold=56.0,
        confidence_high=0.90, confidence_low=0.65,
        cutoff_zone_pts=10.0, award_sensitivity="high",
        disagreement_tolerance=0.25, evidence_mismatch_threshold=0.25,
        rubric_variance_threshold=0.20, auto_max_sensitivity=0.10,
        escalation_threshold=0.35, senior_escalation_threshold=0.42,
        require_human_near_cutoff=True, min_reviewers_escalated=2,
        senior_adjudication_enabled=True, fairness_monitoring=True,
        reviewer_strictness=0.70, disagreement_sim_rate=0.60, reviewer_noise_sigma=3.5,
        quant_weight=0.72,
    ),

    "custom": ProgramPolicy(
        program_name="Custom Programme",
        program_type="custom",
        description="Manually configured policy — all parameters adjustable.",
    ),
}

# Legacy aliases so any code referencing old preset keys still works
PRESETS["high_volume"]  = PRESETS["initial_screening"]
PRESETS["high_dollar"]  = PRESETS["mission_assignment"]
PRESETS["regulatory"]   = PRESETS["deep_space"]


def policy_from_dict(d: dict) -> ProgramPolicy:
    """Build a ProgramPolicy from a JSON-safe dict (e.g. from the web frontend)."""
    return ProgramPolicy(
        program_name=d.get("program_name", "Custom Programme"),
        program_type=d.get("program_type", "custom"),
        description=d.get("description", ""),
        approve_threshold=float(d.get("approve_threshold", 70.0)),
        waitlist_threshold=float(d.get("waitlist_threshold", 50.0)),
        risk_weight_confidence=float(d.get("risk_weight_confidence", 0.35)),
        risk_weight_sensitivity=float(d.get("risk_weight_sensitivity", 0.35)),
        risk_weight_disagreement=float(d.get("risk_weight_disagreement", 0.30)),
        confidence_high=float(d.get("confidence_high", 0.78)),
        confidence_low=float(d.get("confidence_low",  0.50)),
        cutoff_zone_pts=float(d.get("cutoff_zone_pts", 5.0)),
        award_sensitivity=d.get("award_sensitivity", "medium"),
        disagreement_tolerance=float(d.get("disagreement_tolerance", 0.45)),
        evidence_mismatch_threshold=float(d.get("evidence_mismatch_threshold", 0.35)),
        rubric_variance_threshold=float(d.get("rubric_variance_threshold", 0.25)),
        auto_max_sensitivity=float(d.get("auto_max_sensitivity", 0.25)),
        escalation_threshold=float(d.get("escalation_threshold", 0.55)),
        senior_escalation_threshold=float(d.get("senior_escalation_threshold", 0.75)),
        require_human_near_cutoff=bool(d.get("require_human_near_cutoff", False)),
        min_reviewers_escalated=int(d.get("min_reviewers_escalated", 1)),
        senior_adjudication_enabled=bool(d.get("senior_adjudication_enabled", True)),
        fairness_monitoring=bool(d.get("fairness_monitoring", True)),
        reviewer_strictness=float(d.get("reviewer_strictness", 0.20)),
        disagreement_sim_rate=float(d.get("disagreement_sim_rate", 0.25)),
        reviewer_noise_sigma=float(d.get("reviewer_noise_sigma", 2.5)),
        quant_weight=float(d.get("quant_weight", 0.50)),
    )


def policy_to_dict(p: ProgramPolicy) -> dict:
    """Serialise a ProgramPolicy to a JSON-safe dict."""
    return {
        "program_name":               p.program_name,
        "program_type":               p.program_type,
        "description":                p.description,
        "approve_threshold":          p.approve_threshold,
        "waitlist_threshold":         p.waitlist_threshold,
        "risk_weight_confidence":     p.risk_weight_confidence,
        "risk_weight_sensitivity":    p.risk_weight_sensitivity,
        "risk_weight_disagreement":   p.risk_weight_disagreement,
        "confidence_high":            p.confidence_high,
        "confidence_low":             p.confidence_low,
        "cutoff_zone_pts":            p.cutoff_zone_pts,
        "award_sensitivity":          p.award_sensitivity,
        "disagreement_tolerance":     p.disagreement_tolerance,
        "evidence_mismatch_threshold":p.evidence_mismatch_threshold,
        "rubric_variance_threshold":  p.rubric_variance_threshold,
        "auto_max_sensitivity":       p.auto_max_sensitivity,
        "escalation_threshold":       p.escalation_threshold,
        "senior_escalation_threshold":p.senior_escalation_threshold,
        "require_human_near_cutoff":   p.require_human_near_cutoff,
        "min_reviewers_escalated":     p.min_reviewers_escalated,
        "senior_adjudication_enabled": p.senior_adjudication_enabled,
        "fairness_monitoring":         p.fairness_monitoring,
        "reviewer_strictness":         p.reviewer_strictness,
        "disagreement_sim_rate":       p.disagreement_sim_rate,
        "reviewer_noise_sigma":        p.reviewer_noise_sigma,
        "quant_weight":                p.quant_weight,
        "audit_all_decisions":         p.audit_all_decisions,
    }


def policy_version(p: ProgramPolicy) -> str:
    """Short fingerprint of every setting that can affect a decision.

    The same settings always give the same version, and any change gives a new
    one. Labels (name, description) are left out because they change nothing.
    This identifies a policy; it does not record who changed it or why.
    """
    settings = {k: v for k, v in policy_to_dict(p).items()
                if k not in ("program_name", "description")}
    canonical = json.dumps(settings, sort_keys=True, separators=(",", ":"))
    return "pol-" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:12]


def validate_policy(p: ProgramPolicy) -> None:
    """Raise ValueError if the policy can't be applied sensibly."""
    if not 0 <= p.waitlist_threshold < p.approve_threshold <= 100:
        raise ValueError("The waitlist cutoff must be below the approve cutoff (0-100).")
    weights = (p.risk_weight_confidence, p.risk_weight_sensitivity, p.risk_weight_disagreement)
    if min(weights) < 0 or not 0 < sum(weights) < float("inf"):
        raise ValueError("Risk weights can't be negative, and at least one must be above zero.")
