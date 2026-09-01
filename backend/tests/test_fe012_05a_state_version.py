from __future__ import annotations

import uuid

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.db.base import Base
from app.db.models import FileTransferSetting, User, UserRole, UserStatus
from app.workspaces.file_transfer import FileTransferService


def test_kill_switch_updates_are_monotonic_and_expose_state_version(tmp_path) -> None:
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    try:
        with Session(engine) as session:
            actor = User(
                id=uuid.uuid4(),
                name="脱敏管理员",
                role=UserRole.ADMIN,
                status=UserStatus.ACTIVE,
            )
            session.add(actor)
            session.add(
                FileTransferSetting(
                    id="global", kill_switch_enabled=True, state_version=9
                )
            )
            session.commit()

            service = FileTransferService(session, transfer_root=tmp_path)
            service.set_kill_switch(enabled=False, actor_user_id=actor.id)
            session.commit()
            setting = session.get(FileTransferSetting, "global")
            assert setting is not None
            assert setting.kill_switch_enabled is False
            assert setting.state_version == 10

            service.set_kill_switch(enabled=False, actor_user_id=actor.id)
            session.commit()
            setting = session.get(FileTransferSetting, "global")
            assert setting is not None
            assert setting.state_version == 11
    finally:
        Base.metadata.drop_all(engine)
        engine.dispose()
