"""Feishu OAuth provider adapter.

Only this module knows the Feishu HTTP contract.  Route tests can inject
``FakeFeishuProvider`` and therefore never need real app credentials or
network access.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from typing import Any, Protocol
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from app.core.config import Settings

logger = logging.getLogger(__name__)


class FeishuProviderError(Exception):
    """A safe, non-sensitive provider failure."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class FeishuIdentity:
    """The minimum identity claims needed by the platform."""

    feishu_user_id: str
    name: str
    tenant_key: str | None = None


class FeishuProvider(Protocol):
    def authorization_url(self, state: str) -> str:
        """Build the provider authorization URL without exposing credentials."""

    def authenticate(self, code: str) -> FeishuIdentity:
        """Exchange a one-time code and obtain the authenticated identity."""


class HttpFeishuProvider:
    """Small stdlib-based adapter for Feishu's current OAuth endpoints."""

    authorization_endpoint = "https://accounts.feishu.cn/open-apis/authen/v1/authorize"
    token_path = "/open-apis/authen/v2/oauth/token"
    user_info_path = "/open-apis/authen/v1/user_info"

    def __init__(self, settings: Settings, *, timeout_seconds: float = 8.0) -> None:
        self._settings = settings
        self._timeout_seconds = timeout_seconds

    def authorization_url(self, state: str) -> str:
        app_id = self._settings.feishu_app_id
        redirect_uri = self._settings.feishu_redirect_uri
        if not app_id or not redirect_uri:
            raise FeishuProviderError("provider_not_configured")
        query = urlencode(
            {"client_id": app_id, "redirect_uri": redirect_uri, "state": state},
            safe="",
        )
        return f"{self.authorization_endpoint}?{query}"

    def authenticate(self, code: str) -> FeishuIdentity:
        app_id = self._settings.feishu_app_id
        app_secret = self._settings.feishu_app_secret
        redirect_uri = self._settings.feishu_redirect_uri
        if not app_id or not app_secret or not redirect_uri:
            raise FeishuProviderError("provider_not_configured")
        if not code or len(code) > 4096:
            raise FeishuProviderError("invalid_authorization_code")

        token_payload = self._request_json(
            "POST",
            self.token_path,
            {
                "grant_type": "authorization_code",
                "client_id": app_id,
                "client_secret": app_secret.get_secret_value(),
                "code": code,
                "redirect_uri": redirect_uri,
            },
        )
        access_token = token_payload.get("access_token")
        if not isinstance(access_token, str) or not access_token:
            raise FeishuProviderError("invalid_provider_token_response")

        user_payload = self._request_json(
            "GET", self.user_info_path, None, authorization=access_token
        )
        data = user_payload.get("data")
        if not isinstance(data, dict):
            raise FeishuProviderError("invalid_provider_identity_response")
        user_id = data.get("open_id") or data.get("user_id")
        name = data.get("name") or data.get("en_name")
        tenant_key = data.get("tenant_key")
        if not isinstance(user_id, str) or not user_id:
            raise FeishuProviderError("missing_provider_user_id")
        if not isinstance(name, str) or not name.strip():
            raise FeishuProviderError("missing_provider_user_name")
        if tenant_key is not None and not isinstance(tenant_key, str):
            tenant_key = None
        return FeishuIdentity(user_id, name.strip(), tenant_key)

    def _request_json(
        self,
        method: str,
        path: str,
        payload: dict[str, Any] | None,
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
        request = Request(f"{base_url}{path}", data=body, headers=headers, method=method)
        try:
            with urlopen(request, timeout=self._timeout_seconds) as response:
                response_data = json.loads(response.read().decode("utf-8"))
        except (HTTPError, URLError, TimeoutError, json.JSONDecodeError, OSError) as exc:
            logger.warning("feishu provider request failed method=%s path=%s", method, path)
            raise FeishuProviderError("provider_unavailable") from exc
        if not isinstance(response_data, dict):
            raise FeishuProviderError("invalid_provider_response")
        if response_data.get("code", 0) not in (0, None):
            raise FeishuProviderError("provider_rejected_request")
        return response_data


class FakeFeishuProvider:
    """Deterministic, credential-free provider substitute for automated tests."""

    def __init__(
        self,
        identity: FeishuIdentity | None = None,
        *,
        authorization_base_url: str = "https://accounts.feishu.cn/open-apis/authen/v1/authorize",
        error: FeishuProviderError | None = None,
    ) -> None:
        self.identity = identity
        self.authorization_base_url = authorization_base_url
        self.error = error
        self.authenticated_codes: list[str] = []

    def authorization_url(self, state: str) -> str:
        return f"{self.authorization_base_url}?{urlencode({'state': state})}"

    def authenticate(self, code: str) -> FeishuIdentity:
        self.authenticated_codes.append(code)
        if self.error is not None:
            raise self.error
        if self.identity is None:
            raise FeishuProviderError("invalid_authorization_code")
        return self.identity
