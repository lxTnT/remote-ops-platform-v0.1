"""Run the pre-FE-012-10 Gateway identity collision against b7d1c0f.

This fixture is intentionally outside gateway/app and is copied into an old
checkout only for the documented RED run.  It uses the old test service seam;
it never contacts a company endpoint.
"""

from __future__ import annotations

import sys
from pathlib import Path
from uuid import uuid4


ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "gateway"))
sys.path.insert(0, str(ROOT / "gateway" / "tests"))

from app.errors import GatewayError  # noqa: E402
from app.schemas import ExtensionTransferEventRequest  # noqa: E402
import test_extension_contract as contract  # noqa: E402


def main() -> int:
    service, _store, _control, _lease_id, launch_reference = contract._issued_service()
    redirect = service.redeem(
        launch_reference=launch_reference,
        attempt_id=uuid4(),
        origin="https://ops.test",
    )
    service.consume_ticket(raw_ticket=redirect.ticket, browser_cookie=redirect.browser_session)

    def payload(session_id: str, digest: str) -> ExtensionTransferEventRequest:
        return ExtensionTransferEventRequest(
            browser_ticket=redirect.ticket,
            browser_session=redirect.browser_session,
            guacamole_session_id=session_id,
            transfer_id="0",
            direction="UPLOAD",
            status="STARTED",
            byte_count=0,
            extension="txt",
            reason_code="TRANSFER_STARTED",
            file_name_digest=digest,
        )

    service.extension_transfer_event(payload("tunnel-stream-zero-a", "a" * 64))
    try:
        service.extension_transfer_event(payload("tunnel-stream-zero-b", "b" * 64))
    except GatewayError as error:
        print(f"HTTP_STATUS={error.status_code}")
        print(f"ERROR_CODE={error.code}")
        return 0 if error.status_code == 409 and error.code == "EVENT_PAYLOAD_CONFLICT" else 1
    print("RED_NOT_REPRODUCED=Gateway accepted the legacy stream identity")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
