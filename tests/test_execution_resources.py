import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from execution_resources import validate_resources


class ResourceTests(unittest.TestCase):
    def test_slurm_requires_allocation(self):
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaisesRegex(ValueError, "Slurm allocation"):
                validate_resources("slurm", 2)

    def test_slurm_enforces_allocated_cpus(self):
        with patch.dict(os.environ, {"SLURM_JOB_ID": "123", "SLURM_CPUS_PER_TASK": "2"}, clear=True):
            self.assertEqual(validate_resources("slurm", 2), 2)
            with self.assertRaises(ValueError):
                validate_resources("slurm", 3)

    def test_local_does_not_bypass_slurm_limits(self):
        with patch.dict(os.environ, {"SLURM_JOB_ID": "123"}, clear=True):
            with self.assertRaisesRegex(ValueError, "Slurm execution mode"):
                validate_resources("local", 2)

    def test_local_respects_affinity(self):
        with patch.dict(os.environ, {}, clear=True), patch.object(os, "sched_getaffinity", return_value={0, 1}, create=True):
            self.assertEqual(validate_resources("local", 2), 2)
            with self.assertRaises(ValueError):
                validate_resources("local", 3)

    def test_invalid_threads(self):
        for value in (True, 0, -1, 1.5, "2"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                validate_resources("local", value)


if __name__ == "__main__":
    unittest.main()
