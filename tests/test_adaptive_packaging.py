"""The installed adaptive package is this checkout, not a second copy."""

from __future__ import annotations

import hashlib
import unittest
from pathlib import Path

import adaptive
from adaptive.serialize import ALGORITHM_FILES, algorithm_source_digest

ROOT = Path(__file__).resolve().parents[1]
HISTORICAL_DIGEST = "b89b5f86640ebbed1c1a5b4e9438e2da6d711e51f422813aea61a53d17af0ec8"
BO_BYTES = "dbebf7bdf79bb9bdc3a21cd785357e24cba47fb97bff82e758bd8742e39467aa"


def _file_digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


class PackagingTests(unittest.TestCase):
    def test_import_is_this_checkout(self) -> None:
        location = Path(adaptive.__file__).resolve()
        self.assertEqual(location, (ROOT / "optimization" / "adaptive" / "__init__.py").resolve())
        self.assertFalse((ROOT / "scripts" / "adaptive").exists())
        digest = algorithm_source_digest()
        recomputed = hashlib.sha256()
        for name in ALGORITHM_FILES:
            path = location.parent / name
            recomputed.update(name.encode())
            recomputed.update(b"\0")
            recomputed.update(path.read_bytes())
        self.assertEqual(digest, recomputed.hexdigest())
        self.assertEqual(_file_digest(location.parent / "bo.py"), BO_BYTES)
        summary = (ROOT / "results" / "README.md").read_text(encoding="utf-8")
        self.assertIn(HISTORICAL_DIGEST, summary)
        self.assertNotEqual(digest, HISTORICAL_DIGEST)


if __name__ == "__main__":
    unittest.main()
