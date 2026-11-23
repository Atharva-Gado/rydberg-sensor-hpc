"""The installed adaptive package is this checkout, not a second copy."""

from __future__ import annotations

import unittest
from pathlib import Path

import adaptive
from adaptive.serialize import algorithm_source_digest

ROOT = Path(__file__).resolve().parents[1]
EXPECTED_DIGEST = "b89b5f86640ebbed1c1a5b4e9438e2da6d711e51f422813aea61a53d17af0ec8"


class PackagingTests(unittest.TestCase):
    def test_import_is_this_checkout(self) -> None:
        location = Path(adaptive.__file__).resolve()
        self.assertEqual(location, (ROOT / "optimization" / "adaptive" / "__init__.py").resolve())
        self.assertFalse((ROOT / "scripts" / "adaptive").exists())
        self.assertEqual(algorithm_source_digest(), EXPECTED_DIGEST)


if __name__ == "__main__":
    unittest.main()
