"""An explicit --hfss-module value is rejected before any run or scheduler call."""

from __future__ import annotations

import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PHRASE = "will not fall back to fake"


class RemovedHfssModuleTests(unittest.TestCase):
    def test_empty_module_flag_is_rejected_before_submission(self) -> None:
        with tempfile.TemporaryDirectory() as name:
            temp = Path(name)
            runs = temp / "runs"
            log = temp / "sbatch.log"
            sbatch = temp / "sbatch"
            sbatch.write_text(
                f"#!{sys.executable}\n"
                "import os\n"
                "import pathlib\n"
                "import sys\n"
                "pathlib.Path(os.environ['SBATCH_LOG']).write_text(' '.join(sys.argv))\n"
                "raise SystemExit(19)\n",
                encoding="utf-8",
            )
            sbatch.chmod(sbatch.stat().st_mode | stat.S_IEXEC)
            env = os.environ.copy()
            env.pop("PYTHONPATH", None)
            env["RYDBERG_SBATCH"] = str(sbatch)
            env["SBATCH_LOG"] = str(log)

            rejected = (
                ["smoke", "--mode", "fake", "--hfss-module", ""],
                ["smoke", "--mode", "fake", "--hfss-module="],
                ["smoke", "--mode", "fake", "--hfss-module", "removed"],
                ["smoke", "--mode", "fake", "--hfss-module", "removed", "--hfss-module", ""],
                ["smoke", "--mode", "fake", "--hfss-module=", "--dry-run"],
                ["benchmark", "--mode", "fake", "--caps", "1", "--hfss-module", ""],
                [
                    "benchmark",
                    "--mode",
                    "fake",
                    "--caps",
                    "1",
                    "--hfss-module",
                    "removed",
                    "--hfss-module=",
                    "--dry-run",
                ],
            )
            for extra in rejected:
                if log.exists():
                    log.unlink()
                result = self._run(
                    [
                        "scripts/sweep.py",
                        *extra,
                        "--partition",
                        "instruction",
                        "--time",
                        "00:30:00",
                        "--mem",
                        "2G",
                        "--runs-root",
                        str(runs),
                    ],
                    env,
                )
                with self.subTest(extra=extra):
                    self.assertEqual(result.returncode, 1)
                    self.assertIn(PHRASE, result.stderr)
                    self.assertIn("did not create a run directory", result.stderr)
                    self.assertIn("did not submit", result.stderr)
                    self.assertNotIn("submitted=no", result.stdout)
                    self.assertNotIn("DRY_RUN=1", result.stdout)
                    self.assertFalse(log.exists())
                    self.assertFalse(runs.exists())

            prepared = (
                ["--hfss-module", ""],
                ["--hfss-module="],
                ["--hfss-module", "removed"],
                ["--hfss-module", "removed", "--hfss-module", ""],
            )
            for module_args in prepared:
                result = self._run(
                    [
                        "scripts/prepare_run.py",
                        "--run-id",
                        "removed-empty",
                        "--mode",
                        "fake",
                        "--concurrency",
                        "1",
                        *module_args,
                        "--runs-root",
                        str(runs),
                    ],
                    env,
                )
                with self.subTest(module_args=module_args):
                    self.assertEqual(result.returncode, 1)
                    self.assertIn(PHRASE, result.stderr)
                    self.assertFalse((runs / "removed-empty").exists())
                    self.assertFalse(log.exists())

            allowed = self._run(
                [
                    "scripts/sweep.py",
                    "smoke",
                    "--mode",
                    "fake",
                    "--partition",
                    "instruction",
                    "--time",
                    "00:30:00",
                    "--mem",
                    "2G",
                    "--runs-root",
                    str(runs),
                    "--dry-run",
                ],
                env,
            )
            self.assertEqual(allowed.returncode, 0)
            self.assertIn("mode=fake", allowed.stdout)
            self.assertIn("submitted=no", allowed.stdout)
            self.assertFalse(log.exists())
            self.assertFalse(runs.exists())

            kept = self._run(
                [
                    "scripts/prepare_run.py",
                    "--run-id",
                    "kept-fake",
                    "--mode",
                    "fake",
                    "--concurrency",
                    "1",
                    "--runs-root",
                    str(runs),
                ],
                env,
            )
            self.assertEqual(kept.returncode, 0)
            self.assertTrue((runs / "kept-fake" / "manifest.json").is_file())
            self.assertFalse(log.exists())

    def _run(
        self,
        args: list[str],
        env: dict[str, str],
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, *args],
            cwd=ROOT,
            text=True,
            capture_output=True,
            check=False,
            env=env,
        )


if __name__ == "__main__":
    unittest.main()
