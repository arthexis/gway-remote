"""Exercise the real SSH CI step with a deterministic Docker CLI fixture."""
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


class SSHCIRegistryFallbackTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # PyYAML is installed for deployment tests, not test discovery.
        import yaml

        workflow = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
        cls.step = next(
            step["run"] for step in workflow["jobs"]["ssh-config"]["steps"]
            if "run" in step
        )

    def run_step(self, *, ecr_fail=False, hub_fail=False, run_fail=False):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            docker = root / "docker"
            docker.write_text(
                '#!/usr/bin/env bash\n'
                'printf "%s\\n" "$*" >> "$DOCKER_LOG"\n'
                'case "$1:$2" in\n'
                '  pull:public.ecr.aws/*) exit "$ECR_FAIL" ;;\n'
                '  pull:docker.io/*) exit "$HUB_FAIL" ;;\n'
                '  run:--pull=never) exit "$RUN_FAIL" ;;\n'
                '  *) exit 99 ;;\n'
                'esac\n'
            )
            docker.chmod(0o755)
            log = root / "docker.log"
            result = subprocess.run(
                ["bash", "-c", self.step],
                cwd=ROOT,
                env={
                    **os.environ,
                    "PATH": f"{root}:{os.environ['PATH']}",
                    "DOCKER_LOG": str(log),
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


if __name__ == "__main__":
    unittest.main()
