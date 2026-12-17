"""Offline tests for rust-dependency-policy: the git dependency token's input
guard and URL rewrite, the workspaces checked, and the choice between
cargo-deny's checks and the cooldown check. The check runs as
checks/dependency-policy/check.sh, the other steps straight from the
workflow the way cargo-publish/test_action_steps.py runs its steps. A
stand-in for cargo reports what it was asked, and how git expands each URL,
instead of running cargo-deny or cargo-cooldown-check.

Run with Python + PyYAML and git:
    python3 test/test_rust_dependency_policy.py

Scripts run under `bash` from PATH, or under $STEP_BASH if set. CI sets it to
macOS's /bin/bash (3.2), since the check also runs on developers' Macs.
The install steps run only on Linux runners, so their tests run only on
Linux.
"""

import hashlib
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

import yaml


ROOT = Path(__file__).parents[1]
WORKFLOW = ROOT / ".github" / "workflows" / "rust-dependency-policy.yml"
SCRIPT = ROOT / "checks" / "dependency-policy" / "check.sh"
BASH = os.environ.get("STEP_BASH", "bash")
LINUX_ONLY = unittest.skipUnless(
    sys.platform.startswith("linux"), "install steps run only on Linux runners"
)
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

# Called as `cargo deny --manifest-path <path> ...`, once per manifest, and,
# for the cooldown check, as `cargo metadata ...` then `cargo cooldown-check`
# from each workspace. Every call is also logged to $CALL_LOG, since the step
# discards cargo metadata's output.
FAKE_CARGO = """#!/bin/sh
case "$1" in
  metadata)
    echo "metadata:$(pwd -P)" >> "$CALL_LOG"
    exit "${FAKE_METADATA_STATUS:-0}" ;;
  cooldown-check)
    echo "cooldown:$(pwd -P)" >> "$CALL_LOG"
    exit "${FAKE_COOLDOWN_STATUS:-0}" ;;
esac
echo "manifest=$3"
shift 8
echo "deny-checks=$*" >> "$CALL_LOG"
echo "cwd=$(pwd -P)"
echo "toolchain=${RUSTUP_TOOLCHAIN:-}"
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
        cls.workflow = workflow
        cls.steps = workflow["jobs"]["dependency-policy"]["steps"]

    def step(self, name):
        return next(step for step in self.steps if step["name"] == name)

    def run_step(self, token, manifest_paths="", working_directory=".",
                 cargo_status=0, checks="", cooldown_policy=True,
                 metadata_status=0, cooldown_status=0, toolchain="stable",
                 owner=OWNER):
        """Runs the check script with the fake cargo from a scratch
        repository root holding working_directory, and returns the finished
        process and that root. Unless cooldown_policy is false, each
        workspace has a .cargo/cooldown.toml. A variable given as None is
        left unset."""
        variables = {
            "TOOLCHAIN": toolchain,
            "CHECKS": checks,
            "WORKING_DIRECTORY": working_directory,
            "MANIFEST_PATHS": manifest_paths,
            "GIT_TOKEN": token,
            "GIT_OWNER": owner,
        }
        bin_dir = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: subprocess.run(["rm", "-rf", str(bin_dir)]))
        root = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(lambda: subprocess.run(["rm", "-rf", str(root)]))
        ws = root / (working_directory or ".")
        ws.mkdir(parents=True, exist_ok=True)
        if cooldown_policy:
            for manifest in ["Cargo.toml", *(manifest_paths or "").split()]:
                policy = (ws / manifest).parent / ".cargo"
                policy.mkdir(parents=True, exist_ok=True)
                (policy / "cooldown.toml").write_text("cooldown_minutes = 11520\n")
        cargo = bin_dir / "cargo"
        cargo.write_text(FAKE_CARGO)
        cargo.chmod(0o755)
        # The script sets these itself; one inherited from the shell running
        # the tests would read as the script's.
        env = {
            key: value for key, value in os.environ.items()
            if not key.startswith("GIT_CONFIG")
            and key not in ("CARGO_NET_GIT_FETCH_WITH_CLI", "RUSTUP_TOOLCHAIN")
            and key not in variables
        }
        env.update(
            {key: value for key, value in variables.items() if value is not None},
            PATH=f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
            GIT_CONFIG_GLOBAL=os.devnull,
            GIT_CONFIG_NOSYSTEM="1",
            URLS=" ".join(OWNER_URLS + OTHER_URLS),
            FAKE_CARGO_STATUS=str(cargo_status),
            FAKE_METADATA_STATUS=str(metadata_status),
            FAKE_COOLDOWN_STATUS=str(cooldown_status),
            CALL_LOG=str(bin_dir / "calls.log"),
        )
        self.call_log = bin_dir / "calls.log"
        result = subprocess.run(
            [BASH, str(SCRIPT)], env=env, cwd=root,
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
        fetched = dict(
            l.split(" ", 1) for l in lines if " " in l and "=" not in l.split(" ")[0]
        )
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
            [
                "::group::ws/rust/Cargo.toml",
                "::group::ws/rust/../tool/Cargo.toml",
                "::group::cooldown: ws/rust/Cargo.toml",
                "::group::cooldown: ws/rust/../tool/Cargo.toml",
            ],
        )
        self.assertEqual(
            [l for l in self.calls(result) if l.startswith("cooldown:")],
            [f"cooldown:{root / 'ws' / 'rust'}", f"cooldown:{root / 'ws' / 'tool'}"],
        )

    def test_unset_variables_take_the_defaults(self):
        result, root = self.run_step(
            None, manifest_paths=None, working_directory=None, checks=None,
            toolchain=None, owner=None,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        lines = result.stdout.splitlines()
        self.assertIn(f"cwd={root}", lines)
        self.assertIn("manifest=Cargo.toml", lines)
        self.assertIn("toolchain=stable", lines)
        self.assertIn("fetch-with-cli=", lines)
        self.assertEqual(
            self.calls(result),
            ["deny-checks=", f"metadata:{root}", f"cooldown:{root}"],
        )

    def test_toolchain_is_passed_to_cargo(self):
        result, _ = self.run_step("", toolchain="nightly-2026-05-01")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("toolchain=nightly-2026-05-01", result.stdout.splitlines())

    def test_token_without_owner_is_refused(self):
        result, _ = self.run_step(TOKEN, owner="")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("GIT_TOKEN is set but GIT_OWNER is empty", result.stdout)
        self.assertEqual(self.calls(result), [])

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

    def calls(self, result):
        """What the fake cargo was asked, in order: deny runs by the checks
        passed, cooldown runs by the directory they ran in."""
        del result  # read from the log the run just wrote
        return self.call_log.read_text().splitlines() if self.call_log.exists() else []

    def test_no_checks_named_runs_cargo_deny_s_all_and_cooldown(self):
        result, root = self.run_step("")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(
            self.calls(result),
            ["deny-checks=", f"metadata:{root}", f"cooldown:{root}"],
        )

    def test_named_checks_go_to_cargo_deny_without_cooldown(self):
        result, _ = self.run_step("", checks="advisories")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.calls(result), ["deny-checks=advisories"])

    def test_cooldown_alone_skips_cargo_deny(self):
        result, root = self.run_step("", checks="cooldown")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.calls(result), [f"metadata:{root}", f"cooldown:{root}"])

    def test_cooldown_is_not_passed_to_cargo_deny(self):
        result, root = self.run_step("", checks="bans\n cooldown licenses")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(
            self.calls(result),
            ["deny-checks=bans licenses", f"metadata:{root}", f"cooldown:{root}"],
        )

    def test_missing_cooldown_policy_fails_naming_the_file(self):
        result, _ = self.run_step(
            "", working_directory="ws", checks="cooldown", cooldown_policy=False,
        )
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertEqual(self.calls(result), [])
        self.assertIn(
            "::error file=ws/Cargo.toml::no ws/.cargo/cooldown.toml, "
            "so the cooldown policy cannot be checked",
            result.stdout.splitlines(),
        )

    def test_root_policy_is_named_from_the_root(self):
        result, _ = self.run_step("", checks="cooldown", cooldown_policy=False)
        self.assertIn(
            "::error file=Cargo.toml::no .cargo/cooldown.toml, "
            "so the cooldown policy cannot be checked",
            result.stdout.splitlines(),
        )

    def test_stale_lockfile_fails_before_cooldown_check_runs(self):
        result, root = self.run_step("", checks="cooldown", metadata_status=1)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertEqual(self.calls(result), [f"metadata:{root}"])
        self.assertIn(
            "::error file=Cargo.toml::dependency cooldown check failed",
            result.stdout.splitlines(),
        )

    def test_cooldown_failure_fails_the_run_after_every_workspace(self):
        result, root = self.run_step(
            "", "tool/Cargo.toml", checks="cooldown", cooldown_status=1,
        )
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertEqual(
            [c for c in self.calls(result) if c.startswith("cooldown:")],
            [f"cooldown:{root}", f"cooldown:{root / 'tool'}"],
        )

    def test_cargo_deny_failure_still_runs_cooldown(self):
        result, root = self.run_step("", cargo_status=1)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn(f"cooldown:{root}", self.calls(result))

    def test_cooldown_tooling_only_when_cooldown_runs(self):
        install = self.step("Install cargo-cooldown-check")
        self.assertEqual(
            install["if"], "inputs.checks == '' || contains(inputs.checks, 'cooldown')"
        )
        self.assertEqual(self.step("Install cargo-deny")["if"], "inputs.checks != 'cooldown'")

    def test_tool_versions_are_constants_not_inputs(self):
        inputs = self.workflow[True]["workflow_call"]["inputs"]
        self.assertEqual(
            [name for name in inputs if name.endswith(("-version", "-sha256"))], []
        )
        env = self.workflow["env"]
        for name in ("TOOL_CARGO_DENY_VERSION", "TOOL_COOLDOWN_CHECK_VERSION",
                     "TOOL_COOLDOWN_CHECK_SHA256"):
            with self.subTest(name=name):
                self.assertRegex(env[name], r"^[0-9a-f.]+$")
        self.assertEqual(
            self.step("Install cargo-deny")["with"]["tool"],
            "cargo-deny@${{ env.TOOL_CARGO_DENY_VERSION }}",
        )
        install = self.step("Install cargo-cooldown-check")["run"]
        self.assertIn("v${TOOL_COOLDOWN_CHECK_VERSION}/", install)
        self.assertIn("${TOOL_COOLDOWN_CHECK_SHA256}", install)

    def install_cooldown_check(self, tarball_sha256=None, arch="x86_64"):
        """Runs the install step against a local tarball served by a fake
        curl, and returns the process, the logged calls and HOME."""
        work = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: subprocess.run(["rm", "-rf", str(work)]))
        payload = work / "payload"
        payload.mkdir()
        (payload / "cargo-cooldown-check").write_text("#!/bin/sh\nexit 0\n")
        tarball = work / "release.tar.gz"
        subprocess.run(
            ["tar", "-czf", str(tarball), "-C", str(payload), "cargo-cooldown-check"],
            check=True,
        )
        digest = hashlib.sha256(tarball.read_bytes()).hexdigest()
        home = work / "home"
        (home / ".cargo" / "bin").mkdir(parents=True)
        result, calls = self.run_with_fakes(
            "Install cargo-cooldown-check",
            {
                "TOOL_COOLDOWN_CHECK_VERSION": "0.2.0",
                "TOOL_COOLDOWN_CHECK_SHA256": tarball_sha256 or digest,
                "HOME": str(home),
            },
            {
                # curl <options> -o <file> <url>
                "curl": (
                    'while [ $# -gt 0 ] && [ "$1" != -o ]; do shift; done\n'
                    f'cp "{tarball}" "$2"\n'
                ),
                "uname": f'[ "$1" = -s ] && echo Linux || echo {arch}\n',
                "cargo": "exit 0\n",
            },
        )
        return result, calls, home

    @LINUX_ONLY
    def test_cooldown_check_release_downloaded_verified_and_installed(self):
        result, calls, home = self.install_cooldown_check()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn(
            "https://github.com/NomicFoundation/cargo-cooldown-check/releases/download/"
            "v0.2.0/cargo-cooldown-check-v0.2.0-x86_64-unknown-linux-gnu.tar.gz",
            next(c for c in calls if c.startswith("curl ")),
        )
        installed = home / ".cargo" / "bin" / "cargo-cooldown-check"
        self.assertTrue(os.access(installed, os.X_OK))
        self.assertEqual(calls[-1], "cargo cooldown-check --help")

    @LINUX_ONLY
    def test_cooldown_check_download_retries_transient_failures(self):
        # GitHub's release downloads sometimes stall and then answer 504;
        # without a retry, one such answer fails the caller's CI. A value of
        # 0 turns each of these options off.
        result, calls, _ = self.install_cooldown_check()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        curl = next(c for c in calls if c.startswith("curl ")).split()
        for flag in ("--retry", "--connect-timeout", "--max-time"):
            with self.subTest(flag=flag):
                self.assertIn(flag, curl)
                self.assertGreater(int(curl[curl.index(flag) + 1]), 0)

    @LINUX_ONLY
    def test_cooldown_check_with_the_wrong_digest_is_not_installed(self):
        result, calls, home = self.install_cooldown_check(tarball_sha256="0" * 64)
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse((home / ".cargo" / "bin" / "cargo-cooldown-check").exists())
        self.assertFalse(any(c.startswith("cargo ") for c in calls))

    @LINUX_ONLY
    def test_cooldown_check_refuses_other_architectures(self):
        result, calls, _ = self.install_cooldown_check(arch="aarch64")
        self.assertEqual(result.returncode, 1)
        self.assertIn("not one for Linux/aarch64", result.stdout)
        self.assertFalse(any(c.startswith("curl ") for c in calls))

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
            [BASH, "-c", step["run"]],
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
            [BASH, "-c", guard["run"]], capture_output=True, text=True, timeout=60,
        )
        self.assertEqual(result.returncode, 1)
        self.assertIn("git-repositories is empty", result.stdout)


if __name__ == "__main__":
    unittest.main()
