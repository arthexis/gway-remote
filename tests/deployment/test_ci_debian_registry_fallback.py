"""Exercise the real Debian CI steps with a deterministic Docker CLI fixture."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[2]
ECR = "public.ecr.aws/docker/library/debian:"
HUB = "docker.io/library/debian:"
IMAGES = (
    "bookworm@sha256:1d04200c2ece1d4d75a2a6f8e11ebce7d86a2ae28b34bb2c9cbb3ee9f4953e75",
    "trixie@sha256:3cda3ca472ce45507a5109c6a3907093e24d9ae67d55954c9a07a45665dafba2",
)
NM_IMAGE = "12-slim@sha256:e67eeead736ff7bbe258ef088bff683635c561b1fcfefad0806c1df4ab49ce0e"


class DebianCIRegistryFallbackTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # PyYAML is installed for deployment tests, not test discovery.
        import yaml

        workflow = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
        cls.steps = {
            job: next(step["run"] for step in workflow["jobs"][job]["steps"] if "run" in step)
            for job in ("ssh-config", "networkmanager-uplink")
        }

    def run_step(self, *, job="ssh-config", ecr_fail=False, hub_fail=False, run_fail=False):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            docker = root / "docker"
            docker.write_text(
                '#!/usr/bin/env bash\n'
                'printf "%s\\n" "${*//$\'\\n\'/ }" >> "$DOCKER_LOG"\n'
                'if [[ "$1" == pull ]]; then echo "simulated pull progress"; fi\n'
                'case "$1:$2" in\n'
                '  pull:public.ecr.aws/*) exit "$ECR_FAIL" ;;\n'
                '  pull:docker.io/*) exit "$HUB_FAIL" ;;\n'
                '  run:--pull=never) exit "$RUN_FAIL" ;;\n'
                '  *) exit 99 ;;\n'
                'esac\n'
            )
            docker.chmod(0o755)
            for utility, body in (("sudo", '[[ "$*" == "modprobe wireguard" ]]'),
                                  ("sleep", '[[ "$1" == 15 || "$1" == 30 ]]')):
                path = root / utility
                path.write_text("#!/usr/bin/env bash\n" + body + "\n")
                path.chmod(0o755)
            log = root / "docker.log"
            result = subprocess.run(
                ["bash", "-ec", self.steps[job]],
                cwd=ROOT,
                env={
                    **os.environ,
                    "PATH": f"{root}:{os.environ['PATH']}",
                    "DOCKER_LOG": str(log),
                    "GITHUB_WORKSPACE": str(ROOT),
                    "ECR_FAIL": str(int(ecr_fail)),
                    "HUB_FAIL": str(int(hub_fail)),
                    "RUN_FAIL": str(int(run_fail)),
                },
                capture_output=True, text=True,
            )
            return result, log.read_text().splitlines()

    def assert_validates(self, command, ref):
        self.assertTrue(command.startswith("run --pull=never --rm --network=bridge "))
        self.assertIn(f" {ref} sh -ec ", command)
        self.assertIn("python3 scripts/validate-ssh-relay.py", command)
        self.assertIn("openssh-server", command)

    def test_primary_success_uses_both_pinned_images(self):
        result, calls = self.run_step()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(calls), 4)
        for index, image in enumerate(IMAGES):
            self.assertEqual(calls[index * 2], f"pull {ECR}{image}")
            self.assert_validates(calls[index * 2 + 1], ECR + image)

    def test_pull_failure_switches_registry_without_changing_digest(self):
        result, calls = self.run_step(ecr_fail=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(calls), 6)
        for index, image in enumerate(IMAGES):
            self.assertEqual(calls[index * 3], f"pull {ECR}{image}")
            self.assertEqual(calls[index * 3 + 1], f"pull {HUB}{image}")
            self.assert_validates(calls[index * 3 + 2], HUB + image)

    def test_both_pull_failures_are_fatal(self):
        result, calls = self.run_step(ecr_fail=True, hub_fail=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(calls, [f"pull {ECR}{IMAGES[0]}", f"pull {HUB}{IMAGES[0]}"])

    def test_validation_failure_is_fatal_without_retry(self):
        for fallback in (False, True):
            with self.subTest(fallback=fallback):
                result, calls = self.run_step(ecr_fail=fallback, run_fail=True)
                self.assertNotEqual(result.returncode, 0)
                expected = [f"pull {ECR}{IMAGES[0]}"]
                if fallback:
                    expected.append(f"pull {HUB}{IMAGES[0]}")
                self.assertEqual(calls[:-1], expected)
                self.assert_validates(calls[-1], (HUB if fallback else ECR) + IMAGES[0])

    def test_networkmanager_fallback_preserves_pinned_image_and_fixture(self):
        for fallback in (False, True):
            with self.subTest(fallback=fallback):
                result, calls = self.run_step(job="networkmanager-uplink", ecr_fail=fallback)
                self.assertEqual(result.returncode, 0, result.stderr)
                expected = [f"pull {ECR}{NM_IMAGE}"]
                if fallback:
                    expected.append(f"pull {HUB}{NM_IMAGE}")
                self.assertEqual(calls[:-1], expected)
                ref = (HUB if fallback else ECR) + NM_IMAGE
                self.assertTrue(calls[-1].startswith("run --pull=never --rm --privileged "))
                self.assertIn(f" {ref} bash -ec ", calls[-1])
                self.assertIn("bash scripts/test-nm-uplink-isolated.sh", calls[-1])

    def test_networkmanager_exhausts_all_three_bounded_attempts(self):
        result, calls = self.run_step(job="networkmanager-uplink", ecr_fail=True, hub_fail=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(calls, [f"pull {ECR}{NM_IMAGE}", f"pull {HUB}{NM_IMAGE}"] * 3)

    def test_networkmanager_validation_failure_does_not_retry_the_container(self):
        result, calls = self.run_step(job="networkmanager-uplink", ecr_fail=True, run_fail=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(calls[:-1], [f"pull {ECR}{NM_IMAGE}", f"pull {HUB}{NM_IMAGE}"])
        self.assertIn("bash scripts/test-nm-uplink-isolated.sh", calls[-1])


if __name__ == "__main__":
    unittest.main()
