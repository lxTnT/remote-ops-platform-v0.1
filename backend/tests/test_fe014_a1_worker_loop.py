import json
from datetime import timedelta
from types import SimpleNamespace

import pytest
import sqlalchemy
import sqlalchemy.orm
from test_proxmox_adapter import proxmox_db as _proxmox_db

from app.core.config import ProxmoxRefreshSettings
from app.db.models import ProxmoxRefreshControl
from app.tasks import proxmox_refresh_scheduler as worker

proxmox_db = _proxmox_db


@pytest.mark.parametrize(
    "mode",
    [
        "normal",
        "report_failure",
        "health",
        "settle",
        "known_failure",
        "unknown_commit",
        "clock_failure",
    ],
)
def test_worker_writes_only_after_cancel_and_outside_old_session(
    proxmox_db,
    monkeypatch,
    tmp_path,
    capsys,
    caplog,
    mode,
):
    events = []
    owned = []
    config = ProxmoxRefreshSettings(
        database_url="sqlite://", proxmox_background_refresh_enabled=False
    )
    with proxmox_db() as session:
        session.add(ProxmoxRefreshControl(id=1, enabled=False))
        session.commit()

    def sessions():
        session = proxmox_db()
        owned.append(session)
        return session

    class Event:
        done = False
        waits = 0

        def is_set(self):
            return self.done

        def set(self):
            self.done = True

        def wait(self, _seconds):
            self.waits += 1
            if self.waits > 1:
                self.done = True
            return self.done

    class Timer:
        def __init__(self, *_args):
            pass

        def start(self):
            events.append("start")

        def cancel(self):
            events.append("cancel")

    class Provider:
        def __init__(self, *_args, **_kwargs):
            pass

        def hard_exit_guaranteed(self):
            return False

    monkeypatch.setattr(worker.threading, "Event", Event)
    monkeypatch.setattr(worker.threading, "Timer", Timer)
    monkeypatch.setattr(worker.signal, "signal", lambda *_a: None)
    monkeypatch.setattr(worker, "IsolatedProxmoxProvider", Provider)
    monkeypatch.setattr(worker, "HEALTH_PATH", tmp_path / "health.json")
    monkeypatch.setattr(worker, "health_status", lambda **_k: True)
    failures = {"known_failure", "unknown_commit", "clock_failure"}
    if mode in failures:

        def failed_tick(_session, _provider, **kwargs):
            if mode != "clock_failure":
                # SQLite's database clock has millisecond precision. Keep the
                # synthetic sample behind that clock instead of racing truncation.
                kwargs["observation"].freeze(worker.utcnow() - timedelta(milliseconds=10))
                kwargs["observation"].outcome_known = mode == "known_failure"
            raise RuntimeError("SYNTHETIC_BUSINESS_SECRET")

        monkeypatch.setattr(worker, "run_refresh_tick", failed_tick)
    monkeypatch.setattr(worker, "_settle_only_settings", lambda: config)
    import app.core.config as settings

    monkeypatch.setattr(settings, "get_proxmox_refresh_settings", lambda: config)
    engine = SimpleNamespace(
        dialect=SimpleNamespace(name="mysql"), dispose=lambda: events.append("dispose")
    )
    monkeypatch.setattr(sqlalchemy, "create_engine", lambda *_a, **_k: engine)
    monkeypatch.setattr(sqlalchemy.event, "listens_for", lambda *_a, **_k: lambda f: f)
    monkeypatch.setattr(sqlalchemy.orm, "sessionmaker", lambda *_a, **_k: sessions)
    monkeypatch.setattr(
        worker.sys,
        "argv",
        ["worker"]
        + (["--health"] if mode == "health" else ["--settle-only"] if mode == "settle" else []),
    )
    original = worker.write_report

    def report(session, *args):
        events.append("write")
        assert events.index("cancel") < events.index("write")
        assert session is not owned[0]
        if mode == "report_failure":
            raise RuntimeError("SYNTHETIC_REPORT_SECRET")
        return original(session, *args)

    monkeypatch.setattr(worker, "write_report", report)
    assert worker.main() == 0
    output = capsys.readouterr().out
    if mode in {"health", "settle", "unknown_commit", "clock_failure"}:
        assert "write" not in events
    else:
        payload = json.loads((tmp_path / "health.json").read_text())
        assert payload["mode"] == ("DATABASE_OR_WORKER_FAILURE" if mode in failures else "DISABLED")
        assert "sample_at" not in payload and "runtime_report" not in payload
        if mode not in failures:
            assert "DATABASE_OR_WORKER_FAILURE" not in output
        assert "SYNTHETIC_BUSINESS_SECRET" not in output + caplog.text
        assert "SYNTHETIC_REPORT_SECRET" not in output + caplog.text
        if mode == "report_failure":
            assert "RUNTIME_REPORT_WRITE_FAILED" in caplog.text
        with proxmox_db() as session:
            value = session.get(ProxmoxRefreshControl, 1).runtime_report
            assert (value is not None) is (mode in {"normal", "known_failure"})
            if mode == "known_failure":
                assert value["mode"] == "ERROR" and value["eligible_count"] is None
