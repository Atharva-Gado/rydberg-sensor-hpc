"""Errors for the adaptive-search controller.

These are visible campaign failures. A model error must not be replaced with an
unmarked random draw.
"""

from __future__ import annotations


class CampaignError(Exception):
    """The campaign request cannot be applied."""


class PreflightError(CampaignError):
    """Configuration is not runnable. No campaign directory is created."""


class ResumeError(CampaignError):
    """Stored campaign identity does not match this code or its journal."""


class ResultRejected(CampaignError):
    """The result envelope is not applicable. The pending slot stays reserved."""


class PoolError(CampaignError):
    """The declared domain cannot supply the requested unique pool."""


class MissingSearchDependencyError(CampaignError):
    """Torch/BoTorch is not installed. Random search is not a substitute."""


class ModelFitError(CampaignError):
    """Gaussian-process fitting or acquisition scoring failed."""


class RealExecutionDisabled(CampaignError):
    """Real openEMS execution is gated off."""


INSTALL_HINT = """\
Adaptive search requires the optional scientific stack (torch, botorch, gpytorch).
The legacy sweep workflow does not need it, and this failure is not a random search.
Install with Python 3.11 or newer, then use that same interpreter for every command:

  python3 -m venv .venv
  .venv/bin/python -m pip install -e . -r requirements.txt -r requirements-search.txt
  .venv/bin/python scripts/adaptive_search.py demo

On Euler, load the Python 3.11+ module your account provides before creating the venv.
Do not hard-code a minor version. A GPU is not required.
"""
