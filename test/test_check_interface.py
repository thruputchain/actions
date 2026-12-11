"""Offline tests for the interface between the reusable workflows and their
check scripts in checks/<name>/check.sh, which developers' tools also run
locally, mapping a caller's inputs to the scripts' environment by name:

- each check step calls `$/checks/<name>` and passes every input that action
  takes, a workflow input under its own name;
- each action passes every input to its script as the upper-cased variable of
  the same name (`manifest-paths` -> MANIFEST_PATHS), tokens aside;
- defaults agree between workflow and action, and the script names each
  variable it reads in its header.

Run with Python + PyYAML:
    python3 test/test_check_interface.py
"""

from pathlib import Path
import re
import unittest

import yaml


ROOT = Path(__file__).parents[1]
WORKFLOWS = ROOT / ".github" / "workflows"

# (workflow, job, step id, check name)
CHECKS = [
    ("rust-dependency-policy.yml", "dependency-policy", "check", "dependency-policy"),
    ("workflow-lint.yml", "workflow-lint", "lint", "lint"),
    ("workflow-lint.yml", "workflow-lint", "zizmor", "zizmor"),
]

# Action inputs that are not the workflow's caller inputs: tokens and context
# the workflow supplies, which a local run leaves unset.
NOT_CALLER_INPUTS = {
    "dependency-policy": {"registry-token", "git-token", "git-owner"},
    "zizmor": {"token"},
}
# Variables named for the tool that reads them rather than by the convention.
ENV_EXCEPTIONS = {("zizmor", "token"): "GH_TOKEN"}


def env_name(check, name):
    return ENV_EXCEPTIONS.get((check, name), name.upper().replace("-", "_"))


def default_text(value):
    """A workflow default as an action receives it: booleans as true/false."""
    if isinstance(value, bool):
        return "true" if value else "false"
    return "" if value is None else str(value)


class CheckInterfaceTests(unittest.TestCase):
    def cases(self):
        for workflow_file, job, step_id, check in CHECKS:
            workflow = yaml.safe_load((WORKFLOWS / workflow_file).read_text())
            # PyYAML reads the bare key `on` as the boolean True.
            inputs = workflow[True]["workflow_call"]["inputs"]
            step = next(
                s for s in workflow["jobs"][job]["steps"] if s.get("id") == step_id
            )
            action_dir = ROOT / "checks" / check
            action = yaml.safe_load((action_dir / "action.yml").read_text())
            with self.subTest(check=check):
                yield check, inputs, step, action, action_dir

    def test_check_steps_call_their_action_by_self_reference(self):
        for check, _, step, _, _ in self.cases():
            self.assertEqual(step["uses"], f"$/checks/{check}")
            self.assertNotIn("run", step)

    def test_every_action_input_is_passed(self):
        for _, _, step, action, _ in self.cases():
            self.assertEqual(set(step["with"]), set(action["inputs"]))

    def test_caller_inputs_keep_their_names(self):
        for check, inputs, step, _, _ in self.cases():
            skip = NOT_CALLER_INPUTS.get(check, set())
            for name, value in step["with"].items():
                if name in skip:
                    continue
                self.assertEqual(value, "${{ inputs.%s }}" % name, name)
                self.assertIn(name, inputs)

    def test_defaults_agree(self):
        for check, inputs, _, action, _ in self.cases():
            skip = NOT_CALLER_INPUTS.get(check, set())
            for name, spec in action["inputs"].items():
                if name in skip:
                    continue
                self.assertEqual(
                    default_text(spec.get("default")),
                    default_text(inputs[name].get("default")),
                    name,
                )

    def test_actions_map_inputs_to_variables_by_name(self):
        for check, _, _, action, _ in self.cases():
            [step] = action["runs"]["steps"]
            self.assertEqual(action["runs"]["using"], "composite")
            self.assertEqual(step["shell"], "bash")
            self.assertEqual(step["run"], 'bash "$GITHUB_ACTION_PATH/check.sh"')
            self.assertEqual(
                step["env"],
                {
                    env_name(check, name): "${{ inputs.%s }}" % name
                    for name in action["inputs"]
                },
            )

    def test_scripts_document_their_variables(self):
        for check, _, _, action, action_dir in self.cases():
            header = re.match(r"(?:#.*\n)+", (action_dir / "check.sh").read_text())[0]
            skip = NOT_CALLER_INPUTS.get(check, set())
            for name in action["inputs"]:
                if name in skip:
                    continue
                self.assertIn(env_name(check, name), header, name)


if __name__ == "__main__":
    unittest.main()
