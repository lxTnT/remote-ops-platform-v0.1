"""Shared constraints for explicit POST search routes. Never synthesize a query URL."""

from typing import Annotated

from fastapi import Request, Response
from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.api.errors import AppError
from app.api.text_input import check_text


class PrivateFilters(BaseModel):
    model_config = ConfigDict(extra="forbid")

    @field_validator("*", mode="before")
    @classmethod
    def single_line(cls, value: object) -> object:
        return check_text(value) if isinstance(value, str) else value


class SearchPage(PrivateFilters):
    offset: int = Field(0, ge=0, le=100_000)
    limit: int = Field(20, ge=1, le=100)


class UserSearch(SearchPage):
    q: str = Field("", max_length=320)


SearchName = Annotated[str, Field(max_length=255)]


def body_only(request: Request, response: Response) -> None:
    response.headers["Cache-Control"] = "no-store"
    if request.query_params:
        raise AppError("VALIDATION_ERROR", "Use a JSON search body", 422)
