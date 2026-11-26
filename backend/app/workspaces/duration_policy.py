"""Runtime lease duration policy, including unconfigured deployment defaults."""

from __future__ import annotations

from typing import Annotated

from pydantic import ConfigDict, Field, model_validator
from sqlalchemy.orm import Session

from app.api.schema import ApiModel
from app.core.config import get_settings
from app.db.models import WorkspaceDurationPolicy

Minutes = Annotated[int, Field(strict=True, ge=1, le=2880)]


class DurationPolicy(ApiModel):
    model_config = ConfigDict(extra="forbid", from_attributes=True)

    options_minutes: list[Minutes] = Field(min_length=1, max_length=16)
    default_request_minutes: Minutes
    default_renew_minutes: Minutes
    max_minutes: Minutes
    revision: int = Field(strict=True, ge=0, lt=2**31 - 1)

    @model_validator(mode="after")
    def check_choices(self) -> DurationPolicy:
        options = self.options_minutes
        if len(options) != len(set(options)) or max(options) > self.max_minutes:
            raise ValueError("Duration choices must be distinct and within the maximum")
        if self.default_request_minutes not in options or self.default_renew_minutes not in options:
            raise ValueError("Both defaults must be included in duration choices")
        self.options_minutes = sorted(options)
        return self


def read_duration_policy(session: Session) -> DurationPolicy:
    row = session.get(WorkspaceDurationPolicy, 1, populate_existing=True)
    if row is not None:
        return DurationPolicy.model_validate(row)
    settings = get_settings()
    maximum = settings.workspace_renewal_max_seconds // 60
    initial = min(settings.workspace_lease_ttl_seconds // 60, maximum)
    renewal = min(240, maximum)
    return DurationPolicy(
        options_minutes=sorted(
            {v for v in (30, 60, 120, 240, 480, initial, renewal) if v <= maximum}
        ),
        default_request_minutes=initial,
        default_renew_minutes=renewal,
        max_minutes=maximum,
        revision=0,
    )
