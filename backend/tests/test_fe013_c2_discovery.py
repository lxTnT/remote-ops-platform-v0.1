import io
import json
import ssl
from urllib.error import HTTPError

import pytest

from app.core.config import Settings
from app.proxmox.provider import HttpProxmoxProvider, ProxmoxProviderError, ProxmoxFailureReason


def provider(body, calls):
    settings = Settings(
        database_url="sqlite://",
        proxmox_api_base_url="https://synthetic.invalid/api2/json",
        proxmox_api_token="synthetic-only",
        proxmox_ca_cert_file="/synthetic/ca",
        proxmox_timeout_seconds=8,
    )

    def open_request(request, **kwargs):
        calls.append((request, kwargs))
        if isinstance(body, Exception):
            raise body
        return io.BytesIO(body)

    result = HttpProxmoxProvider(settings, opener=open_request)
    # This injected transport does not perform TLS. Avoid consulting the
    # Windows machine certificate store in an isolated byte-parser test.
    result._ssl_context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    return result


def row(node="z", vmid=901, **kwargs):
    return {
        "type": "qemu",
        "node": node,
        "vmid": vmid,
        "name": "Synthetic",
        "status": "running",
        **kwargs,
    }


def test_discovery_get_sorted_whitelist_template_and_lxc_excluded():
    calls = []
    client = provider(
        json.dumps(
            {"data": [row(), row("a", 902), row("a", 903, template=1), row("a", 904, type="lxc")]}
        ).encode(),
        calls,
    )
    values = client.discover_vms()
    assert [(x.node, x.vm_id) for x in values] == [("a", 902), ("z", 901)]
    req, kwargs = calls[0]
    assert (
        req.get_method() == "GET"
        and req.full_url == "https://synthetic.invalid/api2/json/cluster/resources?type=vm"
    )
    assert (
        kwargs["timeout"] == 8
        and kwargs["context"].check_hostname
        and kwargs["context"].verify_mode == ssl.CERT_REQUIRED
    )
    assert len(calls) == 1


@pytest.mark.parametrize(
    "body",
    [
        b'{"data":[],"data":[]}',
        b'{"data":NaN}',
        b"not-json",
        b'{"data":{}}',
        json.dumps({"data": [row(), row()]}).encode(),
        json.dumps({"data": [row(vmid=True)]}).encode(),
        json.dumps({"data": [row(node="bad/node")]}).encode(),
        json.dumps({"data": [{"type": "qemu"}]}).encode(),
        json.dumps({"data": [row("n", x) for x in range(1001)]}).encode(),
        b" " * (2 * 1024 * 1024 + 1),
    ],
    ids=[
        "duplicate-json",
        "non-finite",
        "invalid-json",
        "wrong-envelope",
        "duplicate-vm",
        "bool-vmid",
        "bad-node",
        "missing-fields",
        "too-many-records",
        "too-many-bytes",
    ],
)
def test_incomplete_oversized_or_malformed_is_not_a_missing_inventory(body):
    with pytest.raises(ProxmoxProviderError) as error:
        provider(body, []).discover_vms()
    assert error.value.reason == ProxmoxFailureReason.MALFORMED_RESPONSE
    assert error.value.args == (ProxmoxFailureReason.MALFORMED_RESPONSE.value,)


@pytest.mark.parametrize(
    "status,reason", [(301, "provider_unavailable"), (401, "unauthorized"), (403, "forbidden")]
)
def test_failed_read_keeps_fixed_reason_and_does_not_follow_redirect(status, reason):
    calls = []
    with pytest.raises(ProxmoxProviderError) as error:
        provider(
            HTTPError("https://sensitive.invalid/", status, "private body", {}, None), calls
        ).discover_vms()
    assert error.value.reason.value == reason and len(calls) == 1
    assert "sensitive" not in str(error.value) and "private" not in str(error.value)


def test_discovery_deadline_reduces_remaining_budget(monkeypatch):
    times = iter([0, 9])
    monkeypatch.setattr("app.proxmox.provider.time.monotonic", lambda: next(times))
    with pytest.raises(ProxmoxProviderError) as error:
        provider(b'{"data":[]}', []).discover_vms()
    assert error.value.reason == ProxmoxFailureReason.TIMEOUT
