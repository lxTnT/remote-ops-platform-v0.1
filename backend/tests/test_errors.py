import logging

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.errors import AppError, register_error_handlers

error_app = FastAPI()
register_error_handlers(error_app)


@error_app.get("/business-error")
def business_error() -> None:
    raise AppError("FOUNDATION_PROBE", "Expected test error", status_code=409)


@error_app.get("/validation")
def validation(value: int) -> dict[str, int]:
    return {"value": value}


@error_app.get("/unexpected")
def unexpected() -> None:
    raise RuntimeError("sensitive internal detail")


client = TestClient(error_app, raise_server_exceptions=False)


def test_business_error_uses_stable_envelope() -> None:
    response = client.get("/business-error")
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "FOUNDATION_PROBE"


def test_validation_error_uses_stable_envelope() -> None:
    response = client.get("/validation", params={"value": "not-an-integer"})
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "VALIDATION_ERROR"


def test_unexpected_error_does_not_expose_internal_detail(caplog) -> None:
    caplog.set_level(logging.ERROR)
    response = client.get("/unexpected")
    assert response.status_code == 500
    assert response.json() == {
        "error": {
            "code": "INTERNAL_ERROR",
            "message": "An unexpected error occurred",
            "details": None,
        }
    }
    assert "sensitive internal detail" not in response.text
    assert "sensitive internal detail" not in caplog.text
