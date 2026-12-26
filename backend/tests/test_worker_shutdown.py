"""Real process signals around scheduler idle and owned-work boundaries."""

from __future__ import annotations

import os
import signal
import subprocess
import sys
from pathlib import Path

import pytest


def test_sync_redacts_failures_while_retrying_and_stopping(monkeypatch, caplog):
    from app.tasks import feishu_sync_scheduler as scheduler

    calls = []

    def fail(**kwargs):
        calls.append(True)
        if len(calls) == 2:
            signal.getsignal(signal.SIGTERM)(signal.SIGTERM, None)
        raise ValueError("synthetic-sync-marker")

    monkeypatch.setattr(scheduler, "POLL_SECONDS", 0)
    monkeypatch.setattr(scheduler, "poll_feishu_schedule", fail)
    assert scheduler.main() == 1
    assert len(calls) == 2
    assert caplog.text.count("scheduled Feishu sync failed") == 2
    assert "synthetic-sync-marker" not in caplog.text


CHILD = r'''
import contextlib,sys,time
from types import SimpleNamespace
from app.tasks import feishu_sync_scheduler as sync,guacamole_revoke as revoke
kind,phase=sys.argv[1:]
module=sync if kind=='sync' else revoke
original_wait=module.threading.Event.wait
calls=0
def wait(self,timeout=None):
    if phase=='idle': print('READY',flush=True)
    return original_wait(self,timeout)
module.threading.Event.wait=wait
def work(*args,stop_requested=None,**kwargs):
    global calls
    calls+=1
    assert calls==1
    print('READY',flush=True)
    deadline=time.monotonic()+5
    while not stop_requested() and time.monotonic()<deadline: time.sleep(.01)
    assert stop_requested()
    print('OWNED_WORK_FINISHED',flush=True)
settings=SimpleNamespace(feishu_sync_interval_seconds=.01 if phase=='active' else 3600,
    log_level='INFO',proxmox_refresh_budget_seconds=2,
    workspace_expiry_scan_interval_seconds=30,file_transfer_enabled=False)
module.get_settings=lambda:settings
if kind=='sync':
    sync.POLL_SECONDS=settings.feishu_sync_interval_seconds
    sync.poll_feishu_schedule=work
    result=sync.main()
    assert result==0
else:
    revoke.configure_logging=lambda _:None
    revoke.HttpGuacamoleGatewayProvider=lambda _:None
    revoke.HttpProxmoxProvider=lambda _:None
    revoke.SessionLocal=lambda:contextlib.nullcontext(None)
    revoke.expire_due_leases=lambda *a,**kw:None
    revoke.run_revoke_once=work if phase=='active' else lambda *a,**kw:None
    revoke.run_scheduled_revoke_worker()
assert calls==(1 if phase=='active' else 0)
print('NORMAL_EXIT',flush=True)
'''


@pytest.mark.skipif(os.name != "posix", reason="POSIX supervisor process signals")
@pytest.mark.parametrize("worker", ["sync", "revoke"])
@pytest.mark.parametrize("phase", ["idle", "active"])
@pytest.mark.parametrize("sig", [signal.SIGTERM, signal.SIGINT])
def test_worker_real_signal_exits_zero_after_owned_work(worker, phase, sig) -> None:
    environment = {**os.environ, "PYTHONPATH": str(Path(__file__).parents[1])}
    child = subprocess.Popen(
        [sys.executable, "-u", "-c", CHILD, worker, phase],
        env=environment, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )
    try:
        import select

        assert select.select([child.stdout], [], [], 10)[0], "child readiness timeout"
        assert child.stdout.readline().strip() == "READY"
        child.send_signal(sig)
        out, err = child.communicate(timeout=10)
        assert child.returncode == 0, err
        assert "NORMAL_EXIT" in out
        assert ("OWNED_WORK_FINISHED" in out) == (phase == "active")
    finally:
        if child.poll() is None:
            child.kill()
            child.communicate(timeout=5)
