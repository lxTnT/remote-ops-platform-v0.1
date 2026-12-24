"""The rollback entry point must refuse even valid command-line arguments."""

import runpy
import sys

import pytest


def test_retained_worker_refuses_dispatch_before_reading_configuration(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["vm_power", "--config", "not-opened"])
    with pytest.raises(SystemExit, match="POWER_DISABLED_RETAINED_0040"):
        runpy.run_module("app.tasks.vm_power", run_name="__main__")
