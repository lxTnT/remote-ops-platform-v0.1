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


def _optional_text(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    return text or None


def _field_type(value: Any) -> int | str | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    return _optional_text(value)


def _option_labels(property_value: dict[str, Any] | None) -> dict[str, str]:
    if not isinstance(property_value, dict):
        return {}
    options = property_value.get("options", [])
    if not isinstance(options, list):
        raise FeishuBaseProviderError("invalid_provider_field_options")
    labels: dict[str, str] = {}
    for option in options:
        if not isinstance(option, dict):
            raise FeishuBaseProviderError("invalid_provider_field_option")
        option_id = option.get("id")
        option_name = option.get("name", option.get("text"))
        if isinstance(option_id, str) and option_id and isinstance(option_name, str):
            label = option_name.strip()
            if label:
                labels[option_id] = label
    return labels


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


@dataclass(frozen=True)
class FeishuBaseFieldMetadata:
    """Safe metadata for one Base field.

    ``type``/``ui_type`` describe the field contract returned by Feishu.  The
    option map is populated only from explicit metadata options; a lookup
    field has no options of its own and must not be treated as a single-select
    field merely because a record value contains an opaque identifier.
    """

    field_name: str
    field_type: int | str | None
    ui_type: str | None
    option_labels: dict[str, str]

    @property
    def is_lookup(self) -> bool:
        return (
            self.field_type == 19
            or (
                isinstance(self.field_type, str)
                and self.field_type.strip().lower() in {"lookup", "查找引用"}
            )
            or (self.ui_type or "").strip().lower() == "lookup"
        )

    @property
    def is_option(self) -> bool:
        return (
            self.field_type in (3, 4)
            or (
                isinstance(self.field_type, str)
                and self.field_type.strip().lower()
                in {"singleselect", "multiselect", "单选", "多选"}
            )
            or (self.ui_type or "").strip().lower() in {"singleselect", "multiselect"}
        )


class FeishuBaseProvider(Protocol):
    def list_records(self, page_token: str | None = None) -> FeishuBaseRecordPage:
        """Read one page from the configured Base table."""

    def list_field_options(self, field_name: str) -> dict[str, str]:
        """Return user-facing labels for an option field, keyed by option ID."""

    def list_field_metadata(self, field_name: str) -> FeishuBaseFieldMetadata | None:
        """Return field type and option metadata without exposing raw values."""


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
        self._field_option_cache: dict[str, dict[str, str]] = {}
        self._field_metadata_cache: dict[str, FeishuBaseFieldMetadata | None] = {}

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

    def list_field_options(self, field_name: str) -> dict[str, str]:
        """Read option labels from the configured table's field metadata.

        Feishu record payloads may contain opaque option IDs rather than the
        display text.  The mapping is cached for the provider lifetime and no
        raw option ID is returned to callers as a display value.
        """

        cached = self._field_option_cache.get(field_name)
        if cached is not None:
            return dict(cached)
        metadata = self.list_field_metadata(field_name)
        labels = metadata.option_labels if metadata is not None else {}
        self._field_option_cache[field_name] = dict(labels)
        return dict(labels)

    def list_field_metadata(self, field_name: str) -> FeishuBaseFieldMetadata | None:
        """Read field type and option labels from the Base field metadata API.

        Lookup/reference fields have ``type=19`` and normally ``property``
        null.  They inherit the source field's value shape at record time, but
        they do not own a local ``options`` collection.  We therefore retain
        their type and expose an empty option map unless the API explicitly
        returns options.  This prevents an opaque lookup value from being
        mistaken for a display label.
        """

        if field_name in self._field_metadata_cache:
            return self._field_metadata_cache[field_name]
        app_token = self._settings.feishu_base_app_token
        table_id = self._settings.feishu_base_table_id
        app_id = self._settings.feishu_app_id
        app_secret = self._settings.feishu_app_secret
        if not app_token or not table_id or not app_id or not app_secret:
            raise FeishuBaseProviderError("provider_not_configured")
        found: FeishuBaseFieldMetadata | None = None
        page_token: str | None = None
        while True:
            query: dict[str, str | int] = {"page_size": self._settings.feishu_sync_page_size}
            if page_token:
                query["page_token"] = page_token
            path = (
                f"/open-apis/bitable/v1/apps/{app_token.get_secret_value()}"
                f"/tables/{table_id}/fields?{urlencode(query)}"
            )
            payload = self._request_json(
                "GET", path, authorization=self._get_tenant_access_token(app_id, app_secret)
            )
            data = payload.get("data")
            if not isinstance(data, dict):
                raise FeishuBaseProviderError("invalid_provider_response")
            raw_fields = data.get("items", data.get("fields", []))
            if not isinstance(raw_fields, list):
                raise FeishuBaseProviderError("invalid_provider_fields")
            for raw_field in raw_fields:
                if not isinstance(raw_field, dict):
                    raise FeishuBaseProviderError("invalid_provider_field")
                source_name = raw_field.get("field_name", raw_field.get("name"))
                if source_name != field_name:
                    continue
                property_value = raw_field.get("property")
                if property_value is not None and not isinstance(property_value, dict):
                    raise FeishuBaseProviderError("invalid_provider_field_property")
                found = FeishuBaseFieldMetadata(
                    field_name=field_name,
                    field_type=_field_type(raw_field.get("type")),
                    ui_type=_optional_text(raw_field.get("ui_type")),
                    option_labels=_option_labels(property_value),
                )
            next_page_token = data.get("page_token")
            has_more = data.get("has_more", False)
            if next_page_token is not None and not isinstance(next_page_token, str):
                raise FeishuBaseProviderError("invalid_provider_page_token")
            if not isinstance(has_more, bool):
                raise FeishuBaseProviderError("invalid_provider_page_metadata")
            if not has_more:
                break
            if not next_page_token or next_page_token == page_token:
                raise FeishuBaseProviderError("invalid_provider_page_token")
            page_token = next_page_token
        self._field_metadata_cache[field_name] = found
        if found is not None:
            self._field_option_cache[field_name] = dict(found.option_labels)
        return found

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
        field_options: dict[str, dict[str, str]] | None = None,
        field_metadata: dict[str, FeishuBaseFieldMetadata] | None = None,
    ) -> None:
        self.pages = pages
        self.error = error
        self.error_page = error_page
        self.calls: list[str | None] = []
        self.field_options = field_options or {}
        self.field_metadata = field_metadata or {}

    def list_records(self, page_token: str | None = None) -> FeishuBaseRecordPage:
        self.calls.append(page_token)
        index = 0 if page_token is None else int(page_token)
        if self.error is not None and (self.error_page is None or index == self.error_page):
            raise self.error
        if index < 0 or index >= len(self.pages):
            raise FeishuBaseProviderError("invalid_provider_page_token")
        return self.pages[index]

    def list_field_options(self, field_name: str) -> dict[str, str]:
        return dict(self.field_options.get(field_name, {}))

    def list_field_metadata(self, field_name: str) -> FeishuBaseFieldMetadata | None:
        metadata = self.field_metadata.get(field_name)
        if metadata is not None:
            return metadata
        labels = self.field_options.get(field_name)
        if labels is None:
            return None
        return FeishuBaseFieldMetadata(
            field_name=field_name,
            field_type=3,
            ui_type="SingleSelect",
            option_labels=dict(labels),
        )
