"""
Maestro: Training Roster + Credentials Roster -> Onboarding file.

The rules are written once the reference files (both inputs and a real
Onboarding file) have been checked. Until then build_onboarding raises
NotImplementedError and the page only shows what it read.

The transformation is plain, deterministic code (no LLM): the same inputs
always give the same file, and nothing in the rosters leaves this server.
"""
from datetime import datetime

RULES_READY = False


class MaestroError(Exception):
    """A problem with the inputs that the admin can fix (shown on the page)."""


def output_filename():
    return f"Onboarding_{datetime.now():%Y-%m-%d}.xlsx"


def build_onboarding(training_path, credentials_path, output_path):
    """Write the Onboarding file to output_path; return a one-line summary."""
    raise NotImplementedError
