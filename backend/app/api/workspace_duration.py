from typing import Annotated

from fastapi import APIRouter, Depends, Response
from sqlalchemy import update
from sqlalchemy.exc import IntegrityError

from app.api.admin_access import AccessWriter
from app.api.auth import DBSession, get_current_user
from app.api.errors import AppError
from app.db.models import AuditLog, User, WorkspaceDurationPolicy
from app.workspaces.duration_policy import DurationPolicy, read_duration_policy

router = APIRouter(prefix="/api/v1", tags=["workspaces"])
CurrentUser = Annotated[User, Depends(get_current_user)]


@router.get("/workspace-duration-policy")
def duration_policy(session: DBSession, response: Response, _user: CurrentUser) -> DurationPolicy:
    response.headers["Cache-Control"] = "no-store"
    return read_duration_policy(session)


@router.put("/admin/workspace-duration-policy")
def update_duration_policy(
    payload: DurationPolicy, session: DBSession, response: Response, admin: AccessWriter
) -> DurationPolicy:
    response.headers["Cache-Control"] = "no-store"
    conflict = AppError("DURATION_POLICY_CONFLICT", "Reload the current duration policy", 409)
    before = read_duration_policy(session)
    if before.revision != payload.revision:
        raise conflict
    values = payload.model_dump()
    values["revision"] += 1
    if before.revision == 0:
        session.add(WorkspaceDurationPolicy(id=1, **values))
        try:
            session.flush()
        except IntegrityError as exc:
            session.rollback()
            raise conflict from exc
    else:
        result = session.connection().execute(
            update(WorkspaceDurationPolicy)
            .where(
                WorkspaceDurationPolicy.id == 1,
                WorkspaceDurationPolicy.revision == payload.revision,
            )
            .values(**values)
        )
        if result.rowcount != 1:
            session.rollback()
            raise conflict
    session.add(
        AuditLog(
            actor_user_id=admin.id,
            action="WORKSPACE_DURATION_POLICY_UPDATED",
            object_type="WORKSPACE_DURATION_POLICY",
            result="SUCCESS",
            change_summary={"previous": before.model_dump(), "current": values},
        )
    )
    session.commit()
    return DurationPolicy.model_validate(values)
