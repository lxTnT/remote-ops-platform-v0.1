from __future__ import annotations

import json
import os
import stat
import sys
import tempfile
import time
from collections import OrderedDict
from pathlib import Path
from typing import Any, Mapping

from .contracts import NativeBuildError, canonical_json, require_run_id


PHASES = ("PLAN", "SOURCE", "JAR", "IMAGES", "EXPORT_VALIDATE", "PUBLISH")
STATES = {
    "PENDING",
    "RUNNING",
    "COMPLETE",
    "FAILED",
    "UNKNOWN",
    "SKIPPED",
    "BUILT_WITH_CLEANUP_PENDING",
}


class ReceiptJournal:
    """Small JSON journal used for bounded resume and honest completion state."""

    def __init__(
        self,
        path: Path,
        *,
        run_id: str,
        source_commit: str,
        input_digest: str | None = None,
        input_snapshot: Mapping[str, Any] | None = None,
    ) -> None:
        self.path = path
        self.run_id = require_run_id(run_id)
        self.source_commit = source_commit
        self.data: dict[str, Any] = {
            "schema_version": 1,
            "run_id": self.run_id,
            "source_commit": source_commit,
            "input_digest": input_digest,
            "input_snapshot": dict(input_snapshot or {}),
            "status": "RUNNING",
            "phase_results": OrderedDict(
                (phase, {"state": "PENDING"}) for phase in PHASES
            ),
            "artifacts": [],
            "owned_objects": [],
            "cleanup_state": "NOT_STARTED",
            "primary_failure": None,
            "supplemental_evidence_state": "NOT_RUN",
            "updated_at": time.time(),
        }

    @classmethod
    def load(cls, path: Path) -> "ReceiptJournal":
        if not path.is_absolute() or path.is_symlink():
            raise NativeBuildError("RESUME_JOURNAL_INVALID", "resume journal path is not an owned absolute file")
        try:
            info = path.lstat()
            if not stat.S_ISREG(info.st_mode):
                raise NativeBuildError("RESUME_JOURNAL_INVALID", "resume journal is not a regular file")
            document = json.loads(path.read_text(encoding="utf-8"))
        except NativeBuildError:
            raise
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise NativeBuildError("RESUME_JOURNAL_INVALID", "resume journal is unreadable") from exc
        if not isinstance(document, dict):
            raise NativeBuildError("RESUME_JOURNAL_INVALID", "resume journal is not an object")
        run_id = document.get("run_id")
        source_commit = document.get("source_commit")
        if not isinstance(run_id, str) or not isinstance(source_commit, str):
            raise NativeBuildError("RESUME_JOURNAL_INVALID", "resume journal identity is incomplete")
        journal = cls(path, run_id=run_id, source_commit=source_commit)
        journal.data = document
        return journal

    @property
    def status(self) -> str:
        return str(self.data.get("status", "UNKNOWN"))

    def record_phase(self, phase: str, state: str, **values: Any) -> None:
        if phase not in PHASES:
            raise NativeBuildError("RECEIPT_PHASE_INVALID", f"unknown phase: {phase}")
        if state not in STATES:
            raise NativeBuildError("RECEIPT_STATE_INVALID", f"unknown phase state: {state}")
        previous = self.data.setdefault("phase_results", {}).get(phase)
        previous_state = str(previous.get("state")) if isinstance(previous, dict) else None
        # UNKNOWN is an evidence state.  No outer cleanup or exception path may
        # turn it into FAILED/COMPLETE and make an unreviewed side effect look
        # safely retryable.
        if previous_state == "UNKNOWN" and state != "UNKNOWN":
            row = dict(previous)
            row.setdefault("supplemental", []).append(dict(values))
            row["updated_at"] = time.time()
            self.data["phase_results"][phase] = row
            self._recompute_status()
            self.write()
            return
        now = time.time()
        row = {"state": state, **values}
        if state == "RUNNING":
            row["start"] = now
        elif previous_state == "RUNNING" and isinstance(previous, dict):
            row.setdefault("start", previous.get("start", now))
            row["end"] = now
            row["elapsed"] = max(0.0, now - float(row["start"]))
        elif state in {"COMPLETE", "FAILED", "UNKNOWN", "SKIPPED", "BUILT_WITH_CLEANUP_PENDING"}:
            row.setdefault("start", now)
            row["end"] = now
            row["elapsed"] = 0.0
        row["updated_at"] = now
        self.data.setdefault("phase_results", {})[phase] = row
        if state in {"FAILED", "UNKNOWN"} and values.get("primary_failure"):
            self.data["primary_failure"] = values["primary_failure"]
        self._recompute_status()
        self.write()

    def record_owned(self, kind: str, identity: str, **values: Any) -> None:
        objects = self.data.setdefault("owned_objects", [])
        entry = {"kind": kind, "identity": identity, **values}
        if entry not in objects:
            objects.append(entry)
        self.data["updated_at"] = time.time()
        self.write()

    def resolve_publication(self, *, output: str, evidence: Mapping[str, Any]) -> None:
        """Only an already-published, fully verified output can resolve UNKNOWN.

        Ordinary record_phase calls deliberately cannot change UNKNOWN. The
        caller must first bind the transferred directory and all artifacts to
        the private pre-publication receipt, and close owned cleanup.
        """
        row = self.data.get("phase_results", {}).get("PUBLISH", {})
        required = {"directory_verified", "artifacts_verified", "final_tags_verified", "owned_cleanup_complete"}
        if (row.get("state") != "UNKNOWN" or self.data.get("publication_state") not in {"published", "unknown"}
                or set(evidence) != required or any(value is not True for value in evidence.values())
                or self.data.get("cleanup_state") != "COMPLETE"
                or any(self.data.get("phase_results", {}).get(phase, {}).get("state") != "COMPLETE" for phase in PHASES if phase != "PUBLISH")):
            raise NativeBuildError("RESUME_UNKNOWN", "publication resolution evidence is incomplete")
        self.data.setdefault("resolutions", []).append({"phase": "PUBLISH", "previous": dict(row), "evidence": dict(evidence), "at": time.time()})
        self.data["phase_results"]["PUBLISH"] = {**row, "state": "COMPLETE", "output": output, "resolved_at": time.time()}
        self.data["publication_state"] = "published"
        self.data["output_published"] = True
        self._recompute_status()
        self.write()

    def record_artifact(self, **values: Any) -> None:
        self.data.setdefault("artifacts", []).append(dict(values))
        self.data["updated_at"] = time.time()
        self.write()

    def set_cleanup(self, state: str, *, failures: list[str] | None = None) -> None:
        self.data["cleanup_state"] = state
        if failures:
            self.data["cleanup_failures"] = list(failures)
        self._recompute_status()
        self.write()

    def _recompute_status(self) -> None:
        phase_results = self.data.get("phase_results", {})
        states = [str(row.get("state")) for row in phase_results.values() if isinstance(row, dict)]
        if "UNKNOWN" in states:
            status = "UNKNOWN"
        elif self.data.get("cleanup_state") in {"PENDING", "FAILED"} and self.data.get("output_published"):
            status = "BUILT_WITH_CLEANUP_PENDING"
        elif "FAILED" in states:
            status = "FAILED"
        elif self.data.get("cleanup_state") in {"PENDING", "FAILED"}:
            status = "BUILT_WITH_CLEANUP_PENDING"
        elif phase_results and all(state in {"COMPLETE", "SKIPPED"} for state in states):
            status = "COMPLETE"
        else:
            status = "RUNNING"
        self.data["status"] = status
        self.data["updated_at"] = time.time()

    def assert_resume_inputs(
        self,
        *,
        run_id: str,
        source_commit: str,
        input_digest: str,
        input_snapshot: Mapping[str, Any],
    ) -> None:
        if self.run_id != require_run_id(run_id):
            raise NativeBuildError("RESUME_RUN_MISMATCH", "resume journal run ID does not match")
        if self.source_commit != source_commit:
            raise NativeBuildError("RESUME_SOURCE_MISMATCH", "resume journal source commit differs")
        if self.data.get("input_digest") != input_digest:
            raise NativeBuildError("RESUME_INPUT_CHANGED", "resume inputs differ from the original run")
        if self.data.get("input_snapshot") != dict(input_snapshot):
            raise NativeBuildError("RESUME_INPUT_CHANGED", "resume input snapshot differs from the original run")
        if self.status == "UNKNOWN" and not (
            self.data.get("publication_state") in {"published", "unknown"}
            and isinstance(self.data.get("phase_results", {}).get("PUBLISH"), dict)
            and self.data["phase_results"]["PUBLISH"].get("state") == "UNKNOWN"
        ):
            raise NativeBuildError("RESUME_UNKNOWN", "unknown run state cannot be retried blindly")

    def phase_complete(self, phase: str) -> bool:
        row = self.data.get("phase_results", {}).get(phase)
        return isinstance(row, dict) and row.get("state") == "COMPLETE"

    def write(self) -> None:
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        payload = canonical_json(self.data)
        temporary: Path | None = None
        try:
            fd, name = tempfile.mkstemp(prefix=f".{self.path.name}.", dir=self.path.parent)
            temporary = Path(name)
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, "wb") as stream:
                stream.write(payload)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, self.path)
            temporary = None
            _fsync_parent(self.path.parent)
        except OSError as exc:
            raise NativeBuildError("RECEIPT_WRITE_FAILED", "unable to atomically update native build journal") from exc
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
    def write_result(self, output_directory: Path) -> Path:
        result_path = output_directory / "result.json"
        payload = canonical_json(self.data)
        temporary: Path | None = None
        try:
            fd, name = tempfile.mkstemp(prefix=".result.", dir=output_directory)
            temporary = Path(name)
            os.fchmod(fd, 0o644)
            with os.fdopen(fd, "wb") as stream:
                stream.write(payload)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, result_path)
            temporary = None
            _fsync_parent(output_directory)
            return result_path
        except OSError as exc:
            raise NativeBuildError("RESULT_WRITE_FAILED", "unable to write final result receipt") from exc
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)


def _fsync_parent(path: Path) -> None:
    """Persist a journal/result directory on Linux without weakening Windows tests."""

    if not sys.platform.startswith("linux"):
        return
    flags = getattr(os, "O_RDONLY", 0) | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
    fd: int | None = None
    try:
        fd = os.open(path, flags)
        os.fsync(fd)
    except OSError as exc:
        raise NativeBuildError("RECEIPT_PARENT_FSYNC_FAILED", "receipt parent directory could not be fsynced") from exc
    finally:
        if fd is not None:
            os.close(fd)
