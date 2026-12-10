"""Offline tests for workflow-lint's check steps (`lint` and `zizmor`): which
files each linter is given, and that both run with nothing to find. Steps run
straight from the workflow, in a scratch git repository, with stand-ins for
the linters that log their arguments.

These steps also run locally, on macOS too, so they must work under bash 3.2.
Steps run under `bash` from PATH, or under $STEP_BASH if set; CI sets it to
macOS's /bin/bash. The install step runs only on Linux runners and is not
tested here.

Run with Python + PyYAML and git:
    python3 .github/workflows/test_workflow_lint.py
"""

import os
from pathlib import Path
import subprocess
import tempfile
import unittest

import yaml


WORKFLOW = Path(__file__).with_name("workflow-lint.yml")
BASH = os.environ.get("STEP_BASH", "bash")
LINTERS = ("python3", "pyflakes", "shellcheck", "actionlint", "zizmor")


class WorkflowLintStepTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        workflow = yaml.safe_load(WORKFLOW.read_text())
        cls.workflow = workflow
        cls.steps = workflow["jobs"]["workflow-lint"]["steps"]

    def step(self, step_id):
        return next(step for step in self.steps if step.get("id") == step_id)

    def run_step(self, step_id, files, env):
        """Runs a step in a scratch repository tracking `files`, with every
        linter replaced by a stand-in. Returns the process and the logged
        calls, one per line: the linter's name, then its arguments, each
        in brackets so that spaces inside one stay visible."""
        work = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(lambda: subprocess.run(["rm", "-rf", str(work)]))
        repo, bin_dir = work / "repo", work / "bin"
        repo.mkdir()
        bin_dir.mkdir()
        log = work / "calls.log"
        git_env = {
            **os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
        }
        subprocess.run(["git", "init", "-q"], cwd=repo, check=True, env=git_env)
        for name in files:
            path = repo / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("")
        if files:
            subprocess.run(["git", "add", "--", *files], cwd=repo, check=True, env=git_env)
        for name in LINTERS:
            fake = bin_dir / name
            fake.write_text(
                "#!/bin/sh\n"
                f'printf %s {name} >> "{log}"\n'
                f'for a in "$@"; do printf \' [%s]\' "$a" >> "{log}"; done\n'
                f'echo >> "{log}"\n'
            )
            fake.chmod(0o755)
        result = subprocess.run(
            [BASH, "-c", self.step(step_id)["run"]],
            cwd=repo,
            env={
                **git_env,
                **env,
                "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
            },
            capture_output=True, text=True, timeout=60,
        )
        calls = log.read_text().splitlines() if log.exists() else []
        return result, calls

    def calls_to(self, calls, name):
        return [c for c in calls if c.split(" ", 1)[0] == name]

    # lint

    def test_lint_passes_every_tracked_python_file_to_pyflakes(self):
        result, calls = self.run_step(
            "lint", ["a.py", "dir with space/b.py", "c.txt"],
            {"SHELLCHECK_SCRIPTS": "false"},
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(
            self.calls_to(calls, "python3"),
            ["python3 [-I] [-m] [pyflakes] [a.py] [dir with space/b.py]"],
        )
        self.assertEqual(self.calls_to(calls, "shellcheck"), [])

    def test_lint_runs_actionlint_with_pyflakes(self):
        result, calls = self.run_step("lint", ["a.py"], {"SHELLCHECK_SCRIPTS": "false"})
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        [call] = self.calls_to(calls, "actionlint")
        self.assertTrue(call.startswith("actionlint [-color] [-pyflakes] ["), call)
        self.assertTrue(call.endswith("/pyflakes]"), call)

    def test_lint_with_no_python_or_shell_files(self):
        result, calls = self.run_step("lint", [], {"SHELLCHECK_SCRIPTS": "true"})
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("pyflakes: no python files", result.stdout)
        self.assertEqual(self.calls_to(calls, "python3"), [])
        self.assertEqual(self.calls_to(calls, "shellcheck"), [])
        self.assertEqual(len(self.calls_to(calls, "actionlint")), 1)

    def test_lint_shellchecks_scripts_only_when_asked(self):
        files = ["s.sh", "tools/t.sh"]
        _, calls = self.run_step("lint", files, {"SHELLCHECK_SCRIPTS": "false"})
        self.assertEqual(self.calls_to(calls, "shellcheck"), [])
        result, calls = self.run_step("lint", files, {"SHELLCHECK_SCRIPTS": "true"})
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(
            self.calls_to(calls, "shellcheck"),
            ["shellcheck [-x] [--severity=warning] [s.sh] [tools/t.sh]"],
        )

    # zizmor

    def zizmor_env(self, run="true", pedantic="false"):
        return {"GH_TOKEN": "", "RUN_ZIZMOR": run, "ZIZMOR_PEDANTIC": pedantic}

    def test_zizmor_skipped_when_off(self):
        result, calls = self.run_step("zizmor", [], self.zizmor_env(run="false"))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("zizmor skipped", result.stdout)
        self.assertEqual(calls, [])

    def test_zizmor_audits_workflows_and_every_action_definition(self):
        files = [".github/workflows/ci.yml", "action.yml", "a/action.yaml",
                 ".github/actions/b c/action.yml", "a/not-action.yml"]
        result, calls = self.run_step("zizmor", files, self.zizmor_env())
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(calls, [
            "zizmor [--no-progress] [.github/workflows/]"
            " [.github/actions/b c/action.yml] [a/action.yaml] [action.yml]",
        ])

    def test_zizmor_pedantic_pass_without_a_fallback_config(self):
        result, calls = self.run_step(
            "zizmor", [".github/workflows/ci.yml"], self.zizmor_env(pedantic="true"),
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(calls, [
            "zizmor [--no-progress] [.github/workflows/]",
            "zizmor [--no-progress] [--persona=pedantic] [.github/workflows/]",
        ])

    # versions

    def test_tool_versions_are_constants_not_inputs(self):
        inputs = self.workflow[True]["workflow_call"]["inputs"]
        self.assertEqual(
            [name for name in inputs if name.endswith(("-version", "-sha256"))], []
        )
        env = self.workflow["env"]
        for name in ("TOOL_ACTIONLINT_VERSION", "TOOL_ACTIONLINT_SHA256",
                     "TOOL_ZIZMOR_VERSION", "TOOL_ZIZMOR_SHA256"):
            with self.subTest(name=name):
                self.assertRegex(env[name], r"^[0-9a-f.]+$")
        install = next(s for s in self.steps if s["name"] == "Install linters")["run"]
        for name in env:
            with self.subTest(uses=name):
                self.assertIn("${%s}" % name, install)


if __name__ == "__main__":
    unittest.main()
