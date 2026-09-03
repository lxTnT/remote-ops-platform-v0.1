"""Run the pre-FE-012-10 backend identity collision against b7d1c0f.

This fixture is intentionally outside backend/app and is copied into an old
checkout only for the documented RED run.  It uses an in-memory SQLite
database and synthetic test entities only.
"""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path


ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT / "backend" / "tests"))

from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

from app.db.base import Base  # noqa: E402
from app.db.models import FileTransferSetting, TransferDirection  # noqa: E402
from app.workspaces.file_transfer import FileTransferService  # noqa: E402
import test_fe012_file_transfer as contract  # noqa: E402


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="fe012-10-red-") as directory:
        engine = create_engine("sqlite://")
        Base.metadata.create_all(engine)
        try:
            with Session(engine) as session:
                lease = contract._lease(session, upload=True)
                session.add(FileTransferSetting(id="global", kill_switch_enabled=False))
                session.commit()
                service = FileTransferService(
                    session,
                    transfer_root=Path(directory),
                    host_free_bytes=30 * 1024**3,
                )
                service.start(
                    lease=lease,
                    operator_id=lease.user_id,
                    transfer_id="0",
                    direction=TransferDirection.UPLOAD,
                    file_name_digest="a" * 64,
                    extension="txt",
                )
                try:
                    service.start(
                        lease=lease,
                        operator_id=lease.user_id,
                        transfer_id="0",
                        direction=TransferDirection.UPLOAD,
                        file_name_digest="b" * 64,
                        extension="txt",
                    )
                except ValueError as error:
                    print(f"ERROR_CODE={error}")
                    return 0 if str(error) == "TRANSFER_ID_REUSED" else 1
                print("OLD_BEHAVIOR=RETURNED_EXISTING")
                print("EXPECTED_ERROR=TRANSFER_ID_REUSED")
                return 0
        finally:
            Base.metadata.drop_all(engine)
            engine.dispose()


if __name__ == "__main__":
    raise SystemExit(main())
