"""Public input text only. Do not apply to passwords, keys or historical responses."""

from typing import Annotated
from unicodedata import category

from pydantic import AfterValidator


def check_text(value: str, *, multiline: bool = False) -> str:
    for char in value:
        if multiline and char in "\r\n":
            continue
        if category(char) in {"Cc", "Cs", "Zl", "Zp"}:
            raise ValueError("Text contains invalid control characters")
    return value


SingleLine = Annotated[str, AfterValidator(check_text)]
FreeText = Annotated[str, AfterValidator(lambda value: check_text(value, multiline=True))]
