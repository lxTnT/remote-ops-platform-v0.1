"""Pytest startup guard for every Profile B MySQL URL, including the unchanged M1 test."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pytest
from fixtures.fe01220_isolated.guard import (
    PROFILE_B_MYSQL_PORT,
    IsolationGuardError,
    load_authorized_profile,
    validate_profile_b_database_urls,
    verify_proof_hashes,
)
from sqlalchemy import create_engine
from sqlalchemy.engine import URL, make_url
from sqlalchemy.pool import NullPool

ROOT = Path(__file__).resolve().parents[3]
FIXTURE_MANIFEST = ROOT / "tests" / "fixtures" / "fe01220_isolated" / "source_sha256.json"


def _probe_peer(
    raw_url: str,
    *,
    schema: str,
    target: dict[str, object],
) -> None:
    try:
        url: URL = make_url(raw_url)
        engine = create_engine(
            url,
            poolclass=NullPool,
            connect_args={"connect_timeout": 3},
        )
    except Exception:
        raise IsolationGuardError("PROFILE_B_MYSQL_PREFLIGHT_UNAVAILABLE") from None
    try:
        with engine.connect() as connection:
            row = tuple(
                connection.exec_driver_sql("SELECT @@server_uuid, DATABASE(), @@port").one()
            )
            version = str(connection.exec_driver_sql("SELECT VERSION()").scalar_one())
    except Exception:
        raise IsolationGuardError("PROFILE_B_MYSQL_PREFLIGHT_UNAVAILABLE") from None
    finally:
        engine.dispose()
    if (
        len(row) != 3
        or row[0] != target.get("server_uuid")
        or row[1] != schema
        or row[2] != PROFILE_B_MYSQL_PORT
        or not version.startswith("8.4.")
    ):
        raise IsolationGuardError("PROFILE_B_MYSQL_PREFLIGHT_MISMATCH")


def _run_profile_b_target_gate(
    environ: dict[str, str],
    target: dict[str, object],
    probe: Any,
) -> None:
    """Parse every peer first; only then perform read-only identity probes."""
    validated = validate_profile_b_database_urls(environ, target)
    for variable, (schema, _username) in validated.items():
        raw_url = environ[variable]
        probe(raw_url, schema=schema, target=target)


def pytest_sessionstart(session: pytest.Session) -> None:
    if os.environ.get("FE01220_R1_PROFILE") != "B":
        return
    if session.config.option.collectonly:
        return
    if (
        os.environ.get("RUN_FE01220_MYSQL") != "1"
        or os.environ.get("FE01220_MYSQL_DISPOSABLE") != "1"
    ):
        pytest.exit("isolated database guard: PROFILE_B_MYSQL_OPT_IN_MISSING", returncode=2)
    try:
        context = load_authorized_profile("B")
        verify_proof_hashes(context, fixture_manifest=FIXTURE_MANIFEST)
        target = context.proof.get("mysql_target")
        if not isinstance(target, dict):
            raise IsolationGuardError("PROFILE_B_MYSQL_TARGET_INVALID")
        _run_profile_b_target_gate(os.environ, target, _probe_peer)
    except IsolationGuardError as error:
        pytest.exit(f"isolated database guard: {error.code}", returncode=2)
