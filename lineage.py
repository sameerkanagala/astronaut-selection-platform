"""What produced a run: build + policy + rubric + applications.

Each part gets a short fingerprint that changes only when that part does, and
the run gets one ID computed from all of them. The same ID means the same
inputs, so the same decisions (scoring is deterministic, and the simulated
reviewers use a fixed random seed).

Fingerprints identify things; signing.py is what makes an edited run
detectable. Nothing here records who changed a policy or why.
"""
import dataclasses
import functools
import hashlib
import inspect
import json
import os
import re
import subprocess

from astronaut_eval.models import Application
from astronaut_eval.policy import ProgramPolicy, policy_version
from astronaut_eval.stub_agents import StubAnalysisAgent, StubScoringAgent


def _fingerprint(prefix: str, value) -> str:
    text = value if isinstance(value, str) else json.dumps(
        value, sort_keys=True, separators=(",", ":"), default=str)
    return f"{prefix}-{hashlib.sha256(text.encode('utf-8')).hexdigest()[:12]}"


@functools.lru_cache(maxsize=1)
def build_version() -> str:
    """Git commit of the running code. Railway provides it for deployments
    triggered from GitHub; in local development, ask git. "-modified" means
    uncommitted changes were present, so the commit alone isn't the full story."""
    sha = os.environ.get("RAILWAY_GIT_COMMIT_SHA", "").strip().lower()
    if re.fullmatch(r"[0-9a-f]{40}", sha):
        return sha
    here = os.path.dirname(os.path.abspath(__file__))
    try:
        def git(*args):
            return subprocess.run(["git", "-C", here, *args], capture_output=True,
                                  text=True, timeout=5, check=True).stdout.strip()
        dirty = git("status", "--porcelain", "--untracked-files=no", "--", "*.py")
        return git("rev-parse", "HEAD") + ("-modified" if dirty else "")
    except (OSError, subprocess.SubprocessError):
        return "unknown"


@functools.lru_cache(maxsize=1)
def rubric_version() -> str:
    """The rubric is code (the analysis and scoring agents), so fingerprint
    that code. Unlike the build, it ignores changes elsewhere in the app."""
    return _fingerprint("rub", inspect.getsource(StubAnalysisAgent)
                        + inspect.getsource(StubScoringAgent))


def application_version(app: Application) -> str:
    return _fingerprint("app", dataclasses.asdict(app))


def build_lineage(policy: ProgramPolicy, applications: list) -> dict:
    parts = {
        "build": build_version(),
        "policy": policy_version(policy),
        "rubric": rubric_version(),
        # In order: the simulated reviewers' random sequence depends on it.
        "applications": [{"id": a.id, "version": application_version(a)}
                         for a in applications],
    }
    return {"id": _fingerprint("run", parts), **parts}
