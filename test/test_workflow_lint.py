"""Offline tests for workflow-lint's checks, checks/lint/check.sh and
checks/zizmor/check.sh: which files each linter is given, and that both run
with nothing to find. They run in a scratch git repository, with stand-ins
for the linters that log their arguments.

These checks also run locally, on macOS too, so they must work under bash
3.2. They run under `bash` from PATH, or under $STEP_BASH if set; CI sets it
to macOS's /bin/bash. The install step runs only on Linux runners and is not
tested here.

Run with Python + PyYAML and git:
    python3 test/test_workflow_lint.py
"""

import os
from pathlib import Path
import subprocess
import tempfile
import unittest

import yaml


ROOT = Path(__file__).parents[1]
WORKFLOW = ROOT / ".github" / "workflows" / "workflow-lint.yml"
CHECKS = ROOT / "checks"
BASH = os.environ.get("STEP_BASH", "bash")
LINTERS = ("python3", "pyflakes", "shellcheck", "actionlint", "zizmor")


class WorkflowLintStepTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        workflow = yaml.safe_load(WORKFLOW.read_text())
        cls.workflow = workflow
        cls.steps = workflow["jobs"]["workflow-lint"]["steps"]

    def run_step(self, check, files, env, zizmor_body=""):
        """Runs checks/<check>/check.sh in a scratch repository tracking
        `files`, with every linter replaced by a stand-in, zizmor's running
        `zizmor_body` after it logs. Returns the process and the logged
        calls, one per line: the linter's name, then its arguments, each in
        brackets so that spaces inside one stay visible."""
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
                + (zizmor_body if name == "zizmor" else "")
            )
            fake.chmod(0o755)
        result = subprocess.run(
            [BASH, str(CHECKS / check / "check.sh")],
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
        return {"GH_TOKEN": "", "RUN_ZIZMOR": run, "PEDANTIC": pedantic}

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

    def test_zizmor_defaults_to_running_with_the_pedantic_pass(self):
        result, calls = self.run_step("zizmor", [".github/workflows/ci.yml"], {})
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(len(calls), 2)
        self.assertIn("[--persona=pedantic]", calls[1])

    def test_zizmor_runs_without_an_empty_token(self):
        body = '[ "${GH_TOKEN+set}" = set ] && echo "token set" >&2 && exit 2\nexit 0\n'
        result, _ = self.run_step(
            "zizmor", [".github/workflows/ci.yml"], self.zizmor_env(), body,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_zizmor_without_access_reruns_without_the_online_audits(self):
        # The first run dies for want of access; later runs succeed.
        body = (
            'n=$(grep -c ^zizmor "$(dirname "$0")/../calls.log")\n'
            '[ "$n" -gt 1 ] && exit 0\n'
            "echo \"error: 'impostor-commit' audit failed: no access\"\n"
            "exit 1\n"
        )
        result, calls = self.run_step(
            "zizmor", [".github/workflows/ci.yml", ".github/zizmor.yml"],
            self.zizmor_env(), body,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("::warning::zizmor could not read", result.stdout)
        [helper] = self.calls_to(calls, "python3")
        self.assertRegex(helper, r"^python3 \[-I\] \[[^]]+/fallback_config\.py\] \[")
        zizmor = self.calls_to(calls, "zizmor")
        self.assertEqual(len(zizmor), 2)
        self.assertRegex(zizmor[1], r"^zizmor \[--no-progress\] \[--config\] \[[^]]+\]")

    def test_zizmor_failure_for_another_reason_fails(self):
        body = 'echo "some finding"\nexit 1\n'
        result, calls = self.run_step(
            "zizmor", [".github/workflows/ci.yml"], self.zizmor_env(), body,
        )
        self.assertEqual(result.returncode, 1)
        self.assertIn("some finding", result.stdout)
        self.assertEqual(len(calls), 1)

    def test_fallback_config_disables_the_online_audits_and_keeps_the_rest(self):
        work = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: subprocess.run(["rm", "-rf", str(work)]))
        (work / ".github").mkdir()
        (work / ".github" / "zizmor.yml").write_text(
            "rules:\n"
            "  impostor-commit:\n"
            "    ignore:\n"
            "      - ci.yml\n"
            "  unpinned-uses:\n"
            "    config:\n"
            "      policies:\n"
            "        '*': hash-pin\n"
        )
        out = work / "fallback.yml"
        subprocess.run(
            ["python3", "-I", str(CHECKS / "zizmor" / "fallback_config.py"), str(out)],
            cwd=work, check=True,
        )
        rules = yaml.safe_load(out.read_text())["rules"]
        self.assertEqual(rules["unpinned-uses"]["config"]["policies"], {"*": "hash-pin"})
        for audit in ("impostor-commit", "stale-action-refs", "ref-version-mismatch",
                      "ref-confusion", "known-vulnerable-actions"):
            self.assertEqual(rules[audit], {"disable": True}, audit)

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
