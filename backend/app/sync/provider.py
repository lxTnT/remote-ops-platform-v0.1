"""Feishu Base adapter.

The rest of the application sees pages of record IDs and field dictionaries only.
HTTP details, authentication, pagination tokens, retries, and provider failures
are deliberately kept in this module.
"""

from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass
from typing import Any, Protocol
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from app.core.config import Settings

logger = logging.getLogger(__name__)


class FeishuBaseProviderError(Exception):
    """Safe provider error; it never contains a token or raw source payload."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class FeishuBaseRecord:
    record_id: str
    fields: dict[str, Any]


@dataclass(frozen=True)
class FeishuBaseRecordPage:
    records: list[FeishuBaseRecord]
    page_token: str | None = None
    has_more: bool = False


class FeishuBaseProvider(Protocol):
    def list_records(self, page_token: str | None = None) -> FeishuBaseRecordPage:
        """Read one page from the configured Base table."""


class HttpFeishuBaseProvider:
    """Minimal stdlib adapter for the Feishu Base records API."""

    token_path = "/open-apis/auth/v3/tenant_access_token/internal"

    def __init__(
        self,
        settings: Settings,
        *,
        timeout_seconds: float | None = None,
        max_retries: int | None = None,
    ) -> None:
        self._settings = settings
        self._timeout_seconds = timeout_seconds or settings.feishu_sync_timeout_seconds
        self._max_retries = settings.feishu_sync_max_retries if max_retries is None else max_retries
        self._tenant_access_token: str | None = None
        self._tenant_access_token_expires_at = 0.0

    def list_records(self, page_token: str | None = None) -> FeishuBaseRecordPage:
        app_token = self._settings.feishu_base_app_token
        table_id = self._settings.feishu_base_table_id
        app_id = self._settings.feishu_app_id
        app_secret = self._settings.feishu_app_secret
        if not app_token or not table_id or not app_id or not app_secret:
            raise FeishuBaseProviderError("provider_not_configured")

        query: dict[str, str | int] = {"page_size": self._settings.feishu_sync_page_size}
        if page_token:
            query["page_token"] = page_token
        if self._settings.feishu_base_view_id:
            query["view_id"] = self._settings.feishu_base_view_id
        path = (
            f"/open-apis/bitable/v1/apps/{app_token.get_secret_value()}"
            f"/tables/{table_id}/records?{urlencode(query)}"
        )
        payload = self._request_json(
            "GET", path, authorization=self._get_tenant_access_token(app_id, app_secret)
        )
        data = payload.get("data")
        if not isinstance(data, dict):
            raise FeishuBaseProviderError("invalid_provider_response")
        raw_records = data.get("items", data.get("records", []))
        if not isinstance(raw_records, list):
            raise FeishuBaseProviderError("invalid_provider_records")
        records: list[FeishuBaseRecord] = []
        for raw_record in raw_records:
            if not isinstance(raw_record, dict):
                raise FeishuBaseProviderError("invalid_provider_record")
            record_id = raw_record.get("record_id")
            fields = raw_record.get("fields", {})
            if not isinstance(record_id, str) or not record_id or not isinstance(fields, dict):
                raise FeishuBaseProviderError("invalid_provider_record")
            records.append(FeishuBaseRecord(record_id=record_id, fields=fields))
        next_page_token = data.get("page_token")
        has_more = data.get("has_more", False)
        if next_page_token is not None and not isinstance(next_page_token, str):
            raise FeishuBaseProviderError("invalid_provider_page_token")
        if not isinstance(has_more, bool):
            raise FeishuBaseProviderError("invalid_provider_page_metadata")
        return FeishuBaseRecordPage(records, next_page_token, has_more)

    def _get_tenant_access_token(self, app_id: str, app_secret: Any) -> str:
        if self._tenant_access_token and time.monotonic() < self._tenant_access_token_expires_at:
            return self._tenant_access_token
        payload = self._request_json(
            "POST",
            self.token_path,
            {"app_id": app_id, "app_secret": app_secret.get_secret_value()},
        )
        token = payload.get("tenant_access_token")
        expires_in = payload.get("expire", 3600)
        if not isinstance(token, str) or not token:
            raise FeishuBaseProviderError("invalid_provider_token_response")
        if not isinstance(expires_in, (int, float)):
            expires_in = 3600
        self._tenant_access_token = token
        self._tenant_access_token_expires_at = time.monotonic() + max(1, float(expires_in) - 30)
        return token

    def _request_json(
        self,
        method: str,
        path: str,
        payload: dict[str, Any] | None = None,
        *,
        authorization: str | None = None,
    ) -> dict[str, Any]:
        base_url = str(self._settings.feishu_api_base_url).rstrip("/")
        body = json.dumps(payload).encode("utf-8") if payload is not None else None
        headers = {"Accept": "application/json"}
        if body is not None:
            headers["Content-Type"] = "application/json; charset=utf-8"
        if authorization is not None:
            headers["Authorization"] = f"Bearer {authorization}"
        for attempt in range(self._max_retries + 1):
            request = Request(f"{base_url}{path}", data=body, headers=headers, method=method)
            try:
                with urlopen(request, timeout=self._timeout_seconds) as response:
                    response_data = json.loads(response.read().decode("utf-8"))
                if not isinstance(response_data, dict):
                    raise FeishuBaseProviderError("invalid_provider_response")
                if response_data.get("code", 0) not in (0, None):
                    raise FeishuBaseProviderError("provider_rejected_request")
                return response_data
            except FeishuBaseProviderError:
                raise
            except HTTPError as exc:
                if exc.code < 500 or attempt >= self._max_retries:
                    logger.warning("feishu base request rejected method=%s", method)
                    raise FeishuBaseProviderError("provider_unavailable") from exc
            except (URLError, TimeoutError, json.JSONDecodeError, OSError) as exc:
                if attempt >= self._max_retries:
                    logger.warning("feishu base request unavailable method=%s", method)
                    raise FeishuBaseProviderError("provider_unavailable") from exc
            time.sleep(min(0.25 * (2**attempt), 2.0))
        raise FeishuBaseProviderError("provider_unavailable")


class FakeFeishuBaseProvider:
    """Credential-free paginated provider for tests and local development."""

    def __init__(
        self,
        pages: list[FeishuBaseRecordPage],
        *,
        error: FeishuBaseProviderError | None = None,
        error_page: int | None = None,
    ) -> None:
        self.pages = pages
        self.error = error
        self.error_page = error_page
        self.calls: list[str | None] = []

    def list_records(self, page_token: str | None = None) -> FeishuBaseRecordPage:
        self.calls.append(page_token)
        index = 0 if page_token is None else int(page_token)
        if self.error is not None and (self.error_page is None or index == self.error_page):
            raise self.error
        if index < 0 or index >= len(self.pages):
            raise FeishuBaseProviderError("invalid_provider_page_token")
        return self.pages[index]
