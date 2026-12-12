import os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))  # make `app` importable

import pytest


@pytest.fixture(autouse=True)
def _mediassist_on_for_integration_tests(monkeypatch):
    # Production ships with Kriya AI / MediAssist paused; the existing suite
    # tests the integration code itself, so it runs with it switched on.
    # tests/test_kriya_pause.py covers the paused behaviour.
    from app.config import settings
    monkeypatch.setattr(settings, "MEDIASSIST_ENABLED", True)
