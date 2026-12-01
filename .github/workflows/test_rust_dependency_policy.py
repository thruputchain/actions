"""Offline tests for rust-dependency-policy's git dependency token: the input
guard and the URL rewrite, run straight from the workflow the way
cargo-publish/test_action_steps.py runs its steps. A stand-in for cargo
reports how git expands each URL instead of running cargo-deny.

Run with Python + PyYAML and git:
    python3 .github/workflows/test_rust_dependency_policy.py
"""

import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest

import yaml


WORKFLOW = Path(__file__).with_name("rust-dependency-policy.yml")
TOKEN = "dummy-token"
OWNER = "thruputchain"
WITH_TOKEN = f"https://x-access-token:{TOKEN}@github.com/{OWNER}/dep.git"

OWNER_URLS = [
    f"ssh://git@github.com/{OWNER}/dep.git",
    f"git@github.com:{OWNER}/dep.git",
    f"https://github.com/{OWNER}/dep.git",
]
OTHER_URLS = [
    "https://github.com/rustsec/advisory-db",
    "ssh://git@github.com/other/dep.git",
    "git@github.com:other/dep.git",
    "https://github.com/other/dep.git",
]

# Called as `cargo deny --manifest-path <path> ...`, once per manifest.
FAKE_CARGO = """#!/bin/sh
echo "manifest=$3"
echo "cwd=$(pwd -P)"
echo "fetch-with-cli=${CARGO_NET_GIT_FETCH_WITH_CLI:-}"
for url in $URLS; do
  echo "$url $(git ls-remote --get-url "$url")"
done
exit "${FAKE_CARGO_STATUS:-0}"
"""


def condition_holds(condition, inputs):
    """Evaluates an `if:` made of `inputs.<name> (==|!=) ''` terms joined
    by `&&`, the only form these steps use."""
    for term in condition.split("&&"):
        match = re.fullmatch(r"inputs\.([\w-]+) (==|!=) ''", term.strip())
        if match is None:
            raise ValueError(f"unsupported condition term: {term!r}")
        empty = inputs.get(match[1], "") == ""
        if empty != (match[2] == "=="):
            return False
    return True


class GitTokenTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        workflow = yaml.safe_load(WORKFLOW.read_text())
        cls.steps = workflow["jobs"]["dependency-policy"]["steps"]

    def step(self, name):
        return next(step for step in self.steps if step["name"] == name)

    def run_step(self, token, manifest_paths="", working_directory=".",
                 cargo_status=0):
        """Runs the check step with the fake cargo from a scratch repository
        root holding working_directory, and returns the finished process and
        that root."""
        step = self.step("Check dependency policy")
        bindings = {
            "${{ inputs.toolchain }}": "stable",
            "${{ inputs.checks }}": "",
            "${{ inputs.working-directory }}": working_directory,
            "${{ inputs.manifest-paths }}": manifest_paths,
            "${{ inputs.registry-name }}": "",
            "${{ secrets.registry-token }}": "",
            "${{ steps.git-app-token.outputs.token }}": token,
            "${{ github.repository_owner }}": OWNER,
        }
        bin_dir = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: subprocess.run(["rm", "-rf", str(bin_dir)]))
        root = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(lambda: subprocess.run(["rm", "-rf", str(root)]))
        (root / (working_directory or ".")).mkdir(parents=True, exist_ok=True)
        cargo = bin_dir / "cargo"
        cargo.write_text(FAKE_CARGO)
        cargo.chmod(0o755)
        # The step sets these itself; one inherited from the shell running
        # the tests would read as the step's.
        env = {
            key: value for key, value in os.environ.items()
            if not key.startswith("GIT_CONFIG")
            and key != "CARGO_NET_GIT_FETCH_WITH_CLI"
        }
        env.update(
            {var: bindings[expression] for var, expression in step["env"].items()},
            PATH=f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
            GIT_CONFIG_GLOBAL=os.devnull,
            GIT_CONFIG_NOSYSTEM="1",
            URLS=" ".join(OWNER_URLS + OTHER_URLS),
            FAKE_CARGO_STATUS=str(cargo_status),
        )
        result = subprocess.run(
            ["bash", "-c", step["run"]], env=env, cwd=root,
            capture_output=True, text=True, timeout=60,
        )
        return result, root

    def run_check(self, token, manifest_paths=""):
        """Runs the check step with the fake cargo and returns, per URL,
        what git fetches instead, CARGO_NET_GIT_FETCH_WITH_CLI, and the
        manifests checked, in order."""
        result, _ = self.run_step(token, manifest_paths)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        # Skip workflow commands such as ::group::.
        lines = [l for l in result.stdout.splitlines() if not l.startswith("::")]
        manifests = [l.split("=", 1)[1] for l in lines if l.startswith("manifest=")]
        fetch_with_cli = next(
            l.split("=", 1)[1] for l in lines if l.startswith("fetch-with-cli=")
        )
        fetched = dict(l.split(" ", 1) for l in lines if " " in l)
        return fetched, fetch_with_cli, manifests

    def test_owner_urls_fetch_with_token(self):
        fetched, fetch_with_cli, _ = self.run_check(TOKEN)
        self.assertEqual(fetch_with_cli, "true")
        for url in OWNER_URLS:
            self.assertEqual(fetched[url], WITH_TOKEN, url)

    def test_other_urls_untouched(self):
        fetched, _, _ = self.run_check(TOKEN)
        for url in OTHER_URLS:
            self.assertEqual(fetched[url], url)

    def test_no_token_no_rewrite(self):
        fetched, fetch_with_cli, _ = self.run_check("")
        self.assertEqual(fetch_with_cli, "")
        for url in OWNER_URLS + OTHER_URLS:
            self.assertEqual(fetched[url], url)

    def test_root_manifest_only_by_default(self):
        _, _, manifests = self.run_check("")
        self.assertEqual(manifests, ["Cargo.toml"])

    def test_manifest_paths_checked_after_root_once(self):
        _, _, manifests = self.run_check(
            "", "a/Cargo.toml Cargo.toml\n  b/Cargo.toml\n./Cargo.toml\n"
        )
        self.assertEqual(manifests, ["Cargo.toml", "a/Cargo.toml", "b/Cargo.toml"])

    def test_root_is_the_default_working_directory(self):
        for working_directory in (".", ""):
            result, root = self.run_step("", working_directory=working_directory)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn(f"cwd={root}", result.stdout.splitlines())

    def test_working_directory_holds_the_workspaces(self):
        result, root = self.run_step(
            "", "../tool/Cargo.toml", working_directory="ws/rust/",
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        lines = result.stdout.splitlines()
        self.assertEqual(
            [l for l in lines if l.startswith("cwd=")],
            [f"cwd={root / 'ws' / 'rust'}"] * 2,
        )
        self.assertEqual(
            [l.split("=", 1)[1] for l in lines if l.startswith("manifest=")],
            ["Cargo.toml", "../tool/Cargo.toml"],
        )
        self.assertEqual(
            [l for l in lines if l.startswith("::group::")],
            ["::group::ws/rust/Cargo.toml", "::group::ws/rust/../tool/Cargo.toml"],
        )

    def test_failure_names_the_manifest_from_the_root(self):
        for working_directory, annotated in (
            (".", "Cargo.toml"),
            ("./ws/rust", "ws/rust/Cargo.toml"),
        ):
            result, _ = self.run_step(
                "", working_directory=working_directory, cargo_status=1,
            )
            self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
            self.assertIn(
                f"::error file={annotated}::dependency policy check failed",
                result.stdout.splitlines(),
            )

    def run_with_fakes(self, step_name, env, fakes):
        """Runs a step's script with stand-ins on PATH that log their
        arguments, and returns the process and the logged calls."""
        step = self.step(step_name)
        bin_dir = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: subprocess.run(["rm", "-rf", str(bin_dir)]))
        log = bin_dir / "calls.log"
        for name, body in fakes.items():
            fake = bin_dir / name
            fake.write_text(
                "#!/bin/sh\n"
                f'echo "{name} $*" >> "{log}"\n' + body
            )
            fake.chmod(0o755)
        result = subprocess.run(
            ["bash", "-c", step["run"]],
            env={
                **{k: v for k, v in os.environ.items() if not k.startswith("GIT_CONFIG")},
                **env,
                "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
            },
            capture_output=True, text=True, timeout=60,
        )
        calls = log.read_text().splitlines() if log.exists() else []
        return result, calls

    def test_submodules_initialized_shallow_and_only_when_named(self):
        step = self.step("Initialize submodules")
        self.assertTrue(condition_holds(step["if"], {"submodules": "a"}))
        self.assertFalse(condition_holds(step["if"], {}))
        result, calls = self.run_with_fakes(
            "Initialize submodules",
            {"SUBMODULES": "  vendor/a\n vendor/b \n"},
            {"git": "exit 0\n"},
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(
            calls, ["git submodule update --init --depth 1 -- vendor/a vendor/b"]
        )

    def test_submodule_ssh_urls_fetched_over_https(self):
        # The stand-in git asks the real one how it would expand each URL
        # under the step's environment.
        real_git = shutil.which("git")
        urls = {
            "git@github.com:owner/dep.git": "https://github.com/owner/dep.git",
            "ssh://git@github.com/owner/dep.git": "https://github.com/owner/dep.git",
            "https://github.com/owner/dep.git": "https://github.com/owner/dep.git",
            "git@gitlab.com:owner/dep.git": "git@gitlab.com:owner/dep.git",
        }
        expand = "".join(
            f'echo "{url} $({real_git} ls-remote --get-url "{url}")"\n' for url in urls
        )
        env = {
            "SUBMODULES": "vendor/a",
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_NOSYSTEM": "1",
        }
        result, _ = self.run_with_fakes(
            "Initialize submodules", env, {"git": expand},
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        fetched = dict(line.split(" ", 1) for line in result.stdout.splitlines())
        self.assertEqual(fetched, urls)

    def test_present_toolchain_not_reinstalled(self):
        result, calls = self.run_with_fakes(
            "Install toolchain", {"TOOLCHAIN": "stable"}, {"rustup": "exit 0\n"},
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(calls, ["rustup run stable cargo --version"])

    def test_missing_toolchain_installed_minimal(self):
        # `rustup run` fails for the missing toolchain; install succeeds.
        result, calls = self.run_with_fakes(
            "Install toolchain",
            {"TOOLCHAIN": "nightly-2026-05-01"},
            {"rustup": '[ "$1" = run ] && exit 1\nexit 0\n'},
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(calls, [
            "rustup run nightly-2026-05-01 cargo --version",
            "rustup toolchain install nightly-2026-05-01 --profile minimal --no-self-update",
        ])

    def test_guard_stops_a_token_for_the_whole_installation(self):
        names = [step["name"] for step in self.steps]
        guard = self.step("Check git dependency inputs")
        token = self.step("Generate git dependency token")
        self.assertLess(names.index(guard["name"]), names.index(token["name"]))
        app = {"git-app-id": "123"}
        self.assertTrue(condition_holds(guard["if"], app))
        self.assertFalse(condition_holds(guard["if"], {**app, "git-repositories": "dep"}))
        self.assertFalse(condition_holds(guard["if"], {}))
        self.assertTrue(condition_holds(token["if"], app))
        self.assertFalse(condition_holds(token["if"], {}))
        result = subprocess.run(
            ["bash", "-c", guard["run"]], capture_output=True, text=True, timeout=60,
        )
        self.assertEqual(result.returncode, 1)
        self.assertIn("git-repositories is empty", result.stdout)


if __name__ == "__main__":
    unittest.main()
