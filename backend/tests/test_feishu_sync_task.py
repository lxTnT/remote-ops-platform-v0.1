from __future__ import annotations

from app.sync.service import SyncAlreadyRunning, SyncSourceUnavailable
from app.tasks import feishu_sync


def test_controlled_manual_sync_reports_the_exact_persisted_run_id(
    monkeypatch, capsys
) -> None:
    run_id = "11111111-1111-1111-1111-111111111111"
    monkeypatch.setattr(feishu_sync, "run_controlled_manual_feishu_sync", lambda: run_id)

    assert feishu_sync.main() == 0

    output = capsys.readouterr().out
    assert f"SYNC_RUN_ID: {run_id}" in output
    assert "RESULT: PASS" in output
    assert "controlled-manual-feishu-sync" in output


def test_controlled_manual_sync_reports_the_failed_run_without_source_details(
    monkeypatch, capsys
) -> None:
    run_id = "22222222-2222-2222-2222-222222222222"

    def unavailable() -> str:
        raise SyncSourceUnavailable(run_id)

    monkeypatch.setattr(feishu_sync, "run_controlled_manual_feishu_sync", unavailable)
    assert feishu_sync.main() == 2
    output = capsys.readouterr().out
    assert f"SYNC_RUN_ID: {run_id}" in output
    assert "SYNC_SOURCE_UNAVAILABLE" in output
    assert "http" not in output.lower()


def test_controlled_manual_sync_rejects_a_concurrent_run(monkeypatch, capsys) -> None:
    def already_running() -> str:
        raise SyncAlreadyRunning()

    monkeypatch.setattr(feishu_sync, "run_controlled_manual_feishu_sync", already_running)
    assert feishu_sync.main() == 1
    output = capsys.readouterr().out
    assert "SYNC_ALREADY_RUNNING" in output
    assert "SYNC_RUN_ID" not in output


def test_scheduled_and_controlled_triggers_keep_their_existing_contract(monkeypatch) -> None:
    triggers: list[str] = []

    def fake_run(*, trigger: str) -> str:
        triggers.append(trigger)
        return "run-redacted"

    monkeypatch.setattr(feishu_sync, "_run_feishu_sync", fake_run)

    assert feishu_sync.run_scheduled_feishu_sync() == "run-redacted"
    assert feishu_sync.run_controlled_manual_feishu_sync() == "run-redacted"
    assert triggers == ["scheduled", "controlled_manual"]
