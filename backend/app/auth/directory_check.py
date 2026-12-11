"""API-role configuration preflight or explicitly authorized identity discovery.

--check-config never opens a socket. --discover requires the private directory
target and read-only query identity; it returns only the verified directory ID.
No database engine or application is imported.
"""

import argparse
import importlib.metadata
import json
import re
import ssl
from contextlib import suppress

from app.auth.directory import Directory, _private_bytes, configuration, password_valid
from app.core.config import Settings


def check_config(settings, *, discover=False):
    if not settings.ldap_enabled:
        return True
    config = configuration(settings, discover=discover)
    if config is None:
        return False
    passed = False
    try:
        if (
            importlib.metadata.version("ldap3") != "2.9.1"
            or importlib.metadata.version("pyasn1") != "0.6.5"
        ):
            return False
        if not config.netbios_domain:
            password = _private_bytes(config.password_file).decode("utf-8")
            if not password_valid(password):
                return False
        if config.transport == "starttls":
            raw = _private_bytes(config.ca_file)
            pattern = rb"-----BEGIN CERTIFICATE-----\s+[A-Za-z0-9+/=\r\n]+-----END CERTIFICATE-----"
            if not re.findall(pattern, raw) or re.sub(pattern, b"", raw).strip():
                return False
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            context.minimum_version = ssl.TLSVersion.TLSv1_2
            context.load_verify_locations(cadata=raw.decode("ascii"))
        passed = True
    except Exception:
        passed = False
    finally:
        password = ""
    return passed


def main():
    parser = argparse.ArgumentParser()
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--check-config", action="store_true")
    group.add_argument("--discover", action="store_true")
    args = parser.parse_args()
    # The directory check needs no application/database credentials.
    settings = None
    with suppress(Exception):
        settings = Settings(database_url="sqlite://", _env_file=None)
    result = {"status": "FAIL", "code": "LDAP_CONFIGURATION_INVALID"}
    if settings is not None and check_config(settings, discover=args.discover):
        if args.check_config:
            result = {
                "status": "PASS",
                "code": "LDAP_CONFIGURATION_VALID",
                "directory_contacted": False,
            }
        elif settings.ldap_enabled:
            outcome = Directory().perform(settings, "discover")
            if outcome.code == "OK" and outcome.directory_id:
                result = {"status": "PASS", "directory_id": outcome.directory_id}
            else:
                result = {"status": "FAIL", "code": "DIRECTORY_UNAVAILABLE"}
    print(json.dumps(result))
    return 0 if result["status"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
