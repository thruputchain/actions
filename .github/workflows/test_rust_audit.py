"""Offline tests for rust-audit: that it stays a faithful pass-through to the
two workflows it calls. Its inputs and secrets must match theirs (name, type,
default), each must be passed on, and every input of rust-dependency-policy
must be offered unless it is listed below as deliberately left out.

Run with Python + PyYAML:
    python3 .github/workflows/test_rust_audit.py
"""

from pathlib import Path
import unittest

import yaml


HERE = Path(__file__).parent
AUDIT = HERE / "rust-audit.yml"
POLICY = HERE / "rust-dependency-policy.yml"
ISSUE = HERE / "rust-advisory-issue.yml"

# rust-dependency-policy inputs that rust-audit fixes or doesn't need: it
# runs only `advisories`, so the cooldown tooling never installs.
NOT_OFFERED = {"checks", "cooldown-check-version", "cooldown-check-sha256"}
# rust-audit inputs that go to rust-advisory-issue rather than the scan.
FOR_ISSUE = {"issue-title"}


def load(path):
    workflow = yaml.safe_load(path.read_text())
    # PyYAML reads the bare key `on` as the boolean True.
    return workflow, workflow[True]["workflow_call"]


def signature(spec):
    return (spec.get("type"), spec.get("required", False), spec.get("default"))


class RustAuditTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.audit, cls.call = load(AUDIT)
        _, cls.policy = load(POLICY)
        _, cls.issue = load(ISSUE)
        cls.scan = cls.audit["jobs"]["scan"]
        cls.notify = cls.audit["jobs"]["notify"]

    def test_calls_the_workflows_beside_it(self):
        self.assertEqual(self.scan["uses"], "./.github/workflows/" + POLICY.name)
        self.assertEqual(self.notify["uses"], "./.github/workflows/" + ISSUE.name)

    def test_scan_runs_advisories_only(self):
        self.assertEqual(self.scan["with"]["checks"], "advisories")

    def test_every_policy_input_offered_unless_excluded(self):
        missing = set(self.policy["inputs"]) - NOT_OFFERED - set(self.call["inputs"])
        self.assertEqual(missing, set(), "add these to rust-audit, or to NOT_OFFERED")

    def test_scan_inputs_match_the_policy_s(self):
        for name, spec in self.call["inputs"].items():
            if name in FOR_ISSUE:
                continue
            with self.subTest(input=name):
                self.assertIn(name, self.policy["inputs"])
                self.assertEqual(signature(spec), signature(self.policy["inputs"][name]))

    def test_scan_inputs_passed_through(self):
        for name in set(self.call["inputs"]) - FOR_ISSUE:
            with self.subTest(input=name):
                self.assertEqual(self.scan["with"][name], "${{ inputs.%s }}" % name)

    def test_secrets_match_and_are_passed_through(self):
        self.assertEqual(set(self.call["secrets"]), set(self.policy["secrets"]))
        for name, spec in self.call["secrets"].items():
            with self.subTest(secret=name):
                self.assertEqual(
                    spec.get("required", False),
                    self.policy["secrets"][name].get("required", False),
                )
                self.assertEqual(self.scan["secrets"][name], "${{ secrets.%s }}" % name)

    def test_issue_inputs_match_and_are_passed_through(self):
        for name, value in self.notify["with"].items():
            with self.subTest(input=name):
                self.assertIn(name, self.issue["inputs"])
                self.assertEqual(value, "${{ inputs.%s }}" % name)
                if name not in ("runs-on", "working-directory"):
                    self.assertEqual(
                        signature(self.call["inputs"][name]),
                        signature(self.issue["inputs"][name]),
                    )
        for name in FOR_ISSUE:
            self.assertIn(name, self.notify["with"])

    def test_only_the_notify_job_can_write_issues(self):
        self.assertEqual(self.scan["permissions"], {"contents": "read"})
        self.assertEqual(self.notify["permissions"], {"contents": "read", "issues": "write"})
        self.assertEqual(self.notify["needs"], "scan")
        self.assertEqual(self.notify["if"], "failure()")


if __name__ == "__main__":
    unittest.main()
