"""Test the proposed Python copy through the real backend on local HTTP."""
import os
from pathlib import Path
import sys

import pytest

LAB = Path(os.environ["W3_LAB"])
sys.path.insert(0, str(LAB / "w3-sharing"))
sys.path.insert(0, str(LAB / "w3-workspace"))
from pair import load_pair

DATA = Path(__file__).parent / "fixtures" / "opensandbox"
CASE, RECORDING = load_pair(DATA)


@pytest.mark.parametrize("variant", CASE["cases"])
def test_workspace(variant, monkeypatch):
    monkeypatch.chdir(DATA)
    import replay

    assert (replay.CASE, replay.WIRE) == (CASE, RECORDING)
    replay.exercise("python", variant)
