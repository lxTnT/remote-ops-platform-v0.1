"""Bounded LDAP directory operations. Only safe values cross worker boundaries.

This module never raises a transport exception into an application traceback.
Configuration and employee secrets remain inside the bounded worker operation.
"""

from __future__ import annotations

import importlib.util
import re
import ssl
import stat
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from contextlib import suppress
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from uuid import UUID

from app.core.config import Settings


@dataclass(frozen=True)
class Subject:
    directory_id: str
    object_guid: str
    login_name: str
    display_name: str
    active: bool

    @property
    def key(self) -> str:
        return self.directory_id + ":" + self.object_guid


@dataclass(frozen=True)
class Outcome:
    code: str
    subject: Subject | None = None
    directory_id: str | None = None
    credential_attempted: bool = False


@dataclass(frozen=True)
class DirectoryConfig:
    host: str
    port: int
    base_dn: str
    expected_id: str
    query_user: str
    password_file: str
    ca_file: str
    connect_timeout: int
    receive_timeout: int
    budget: int
    transport: str = "starttls"
    netbios_domain: str = ""


def configuration(settings: Settings, *, discover: bool = False) -> DirectoryConfig | None:
    """Validate private settings without reading a password or contacting a host."""
    try:
        if not settings.ldap_enabled or importlib.util.find_spec("ldap3") is None:
            return None
        host = settings.ldap_host
        dns = r"(?=.{1,253}\Z)[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?"
        if not re.fullmatch(dns, host):
            return None
        if (
            not 1 <= settings.ldap_port <= 65535
            or not settings.ldap_base_dn.strip()
            or any(c in settings.ldap_base_dn for c in "\x00\r\n")
        ):
            return None
        domain = settings.ldap_netbios_domain
        if domain:
            if (
                not re.fullmatch(r"[A-Za-z0-9_-]{1,15}", domain)
                or settings.ldap_query_username
                or settings.ldap_query_password_file
                or settings.ldap_recheck_seconds != 0
            ):
                return None
        elif not settings.ldap_query_username.strip() or any(
            c in settings.ldap_query_username for c in "\x00\r\n"
        ):
            return None
        for value in (settings.ldap_connect_timeout_seconds, settings.ldap_receive_timeout_seconds):
            if not 1 <= value <= 30:
                return None
        if not 1 <= settings.ldap_request_timeout_seconds <= 20:
            return None
        if not domain and not 30 <= settings.ldap_recheck_seconds <= 900:
            return None
        if (
            not 1 <= settings.ldap_login_max_attempts <= 20
            or not 60 <= settings.ldap_login_lock_seconds <= 3600
        ):
            return None
        expected = settings.ldap_directory_id
        if expected:
            if str(UUID(expected)) != expected:
                return None
        elif not discover:
            return None
        files = () if domain else (settings.ldap_query_password_file,)
        if settings.ldap_transport == "starttls":
            files += (settings.ldap_ca_file,)
        elif settings.ldap_transport != "plain" or settings.ldap_ca_file:
            return None
        for name in files:
            path = Path(name)
            if not path.is_absolute() or path.is_symlink() or not path.is_file():
                return None
        return DirectoryConfig(
            host,
            settings.ldap_port,
            settings.ldap_base_dn,
            expected,
            settings.ldap_query_username,
            settings.ldap_query_password_file,
            settings.ldap_ca_file,
            settings.ldap_connect_timeout_seconds,
            settings.ldap_receive_timeout_seconds,
            settings.ldap_request_timeout_seconds,
            transport=settings.ldap_transport,
            netbios_domain=domain,
        )
    except (OSError, TypeError, ValueError):
        return None


def normalize_login(value: str) -> str | None:
    """Accept a short AD logon name or a full UPN. Neither determines the LDAP host."""
    if not isinstance(value, str) or len(value) > 320:
        return None
    value = value.strip()
    if value.count("@") > 1 or "\\" in value:
        return None
    local, separator, domain = value.partition("@")
    if (
        not local
        or len(local) > 128
        or any(c.isspace() or ord(c) < 32 or ord(c) == 127 or c in "@\\/" for c in local)
    ):
        return None
    try:
        local.encode("utf-8")
        if separator:
            dns = domain.encode("idna").decode("ascii")
            if len(dns) > 253 or not all(
                re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?", label)
                for label in dns.split(".")
            ):
                return None
    except UnicodeError:
        return None
    return value


def password_valid(value: str) -> bool:
    try:
        return isinstance(value, str) and bool(value) and len(value.encode("utf-8")) <= 4096
    except UnicodeError:
        return False


def bind_failure(result: object) -> str:
    """AD data codes are meaningful only in a confirmed LDAP result 49."""
    if (
        not isinstance(result, dict)
        or type(result.get("result")) is not int
        or result["result"] != 49
    ):
        return "UNAVAILABLE"
    message = result.get("message", "")
    match = (
        re.search(r"\bdata\s+([0-9a-f]{3,8})(?=\s|,|$)", message, re.I)
        if isinstance(message, str)
        else None
    )
    return (
        {
            "701": "ACCOUNT_EXPIRED",
            "532": "PASSWORD_EXPIRED",
            "773": "PASSWORD_MUST_CHANGE",
            "533": "ACCOUNT_DISABLED",
            "775": "ACCOUNT_LOCKED",
        }.get(match[1].lower(), "INVALID_CREDENTIALS")
        if match
        else "INVALID_CREDENTIALS"
    )


class _Stop(Exception):
    pass


class _Missing(_Stop):
    pass


class _Ambiguous(_Stop):
    pass


class _IdentityChanged(_Stop):
    pass


def _private_bytes(name: str) -> bytes:
    import os

    path = Path(name)
    if path.resolve(strict=True) != path:
        raise _Stop()
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    with os.fdopen(fd, "rb") as handle:
        info = os.fstat(handle.fileno())
        if (
            path.is_symlink()
            or not stat.S_ISREG(info.st_mode)
            or info.st_nlink != 1
            or (os.name == "posix" and (info.st_uid != 0 or stat.S_IMODE(info.st_mode) & 0o077))
        ):
            raise _Stop()
        raw = handle.read(65537)
        after = os.fstat(handle.fileno())
        if (info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns) != (
            after.st_ino,
            after.st_size,
            after.st_mtime_ns,
            after.st_ctime_ns,
        ):
            raise _Stop()
    if not raw or len(raw) > 65536:
        raise _Stop()
    return raw


class LdapTransport:
    """One operation, one deadline, no automatic bind/referral retries."""

    def __init__(self, config: DirectoryConfig, deadline: float):
        self.config, self.deadline = config, deadline

    def remaining(self) -> float:
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise _Stop()
        return remaining

    def connect(self, user: str):
        from ldap3 import NONE, SIMPLE, SYNC, Connection, Server, Tls
        from ldap3.utils.log import OFF, set_library_log_detail_level

        set_library_log_detail_level(
            OFF
        )  # Never emit wire/connection diagnostics with credentials.
        config = self.config
        tls = None
        if config.transport == "starttls":
            # StartTLS uses a dedicated CA for the configured directory host.
            ca = _private_bytes(config.ca_file).decode("ascii")
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            context.minimum_version = ssl.TLSVersion.TLSv1_2
            context.load_verify_locations(cadata=ca)
            tls = Tls(
                validate=ssl.CERT_REQUIRED,
                version=ssl.PROTOCOL_TLS_CLIENT,
                ca_certs_data=ca,
                valid_names=[config.host],
                ssl_options=[ssl.OP_NO_TLSv1, ssl.OP_NO_TLSv1_1],
            )
        elif config.transport != "plain" or config.ca_file:
            raise _Stop()
        server = Server(
            config.host,
            port=config.port,
            use_ssl=False,
            tls=tls,
            get_info=NONE,
            connect_timeout=min(config.connect_timeout, self.remaining()),
            allowed_referral_hosts=[],
        )
        connection = Connection(
            server,
            user=user,
            password=None,
            authentication=SIMPLE,
            client_strategy=SYNC,
            auto_bind=False,
            auto_referrals=False,
            read_only=True,
            lazy=False,
            raise_exceptions=False,
            receive_timeout=min(config.receive_timeout, self.remaining()),
        )
        try:
            connection.open(read_server_info=False)
            self.remaining()
            if connection.closed:
                raise _Stop()
            if config.transport == "starttls" and (
                not connection.start_tls() or not connection.tls_started
            ):
                raise _Stop()
            self.remaining()
            return connection
        except BaseException:
            self.close(connection)
            raise

    @staticmethod
    def close(connection) -> None:
        if connection is None:
            return
        try:
            connection.unbind()
        except Exception:
            pass
        finally:
            try:
                if not connection.closed:
                    connection.strategy.close()
            except Exception:
                with suppress(Exception):
                    connection.socket.close()
            sock = getattr(connection, "socket", None)
            socket_closed = sock is None
            if sock is not None:
                try:
                    sock.close()
                    socket_closed = sock.fileno() < 0
                except Exception:
                    socket_closed = False
            connection.password = None
            if not connection.closed or not socket_closed:
                raise _Stop()

    def search(
        self,
        connection,
        base: str,
        query: str,
        attributes: list[str],
        *,
        base_scope: bool = False,
        allow_missing: bool = False,
    ):
        from ldap3 import BASE, SUBTREE

        connection.receive_timeout = min(self.config.receive_timeout, self.remaining())
        ok = connection.search(
            base,
            query,
            search_scope=BASE if base_scope else SUBTREE,
            attributes=attributes,
            size_limit=2,
            time_limit=max(1, int(self.remaining())),
        )
        self.remaining()
        result = connection.result.get("result")
        if allow_missing and (result == 4 or (result == 0 and len(connection.entries) > 1)):
            raise _Ambiguous()
        if allow_missing and result == 0 and not connection.entries:
            raise _Missing()
        if not ok or result != 0 or len(connection.entries) != 1:
            raise _Stop()
        return connection.entries[0]

    @staticmethod
    def guid(entry) -> str:
        values = entry.entry_raw_attributes.get("objectGUID", [])
        if len(values) != 1 or not isinstance(values[0], bytes) or len(values[0]) != 16:
            raise _Stop()
        return str(UUID(bytes_le=values[0]))

    def directory_id(self, connection) -> str:
        root = self.search(
            connection, "", "(objectClass=*)", ["defaultNamingContext"], base_scope=True
        )
        naming = root.entry_attributes_as_dict.get("defaultNamingContext", [])
        if len(naming) != 1 or not isinstance(naming[0], str) or not naming[0]:
            raise _Stop()
        domain = self.search(
            connection, naming[0], "(objectClass=domainDNS)", ["objectGUID"], base_scope=True
        )
        identity = self.guid(domain)
        if self.config.expected_id and identity != self.config.expected_id:
            raise _Stop()
        return identity

    def subject(self, connection, clause: str, directory_id: str) -> Subject:
        entry = self.search(
            connection,
            self.config.base_dn,
            f"(&(objectCategory=person)(objectClass=user){clause})",
            [
                "objectGUID",
                "userPrincipalName",
                "displayName",
                "userAccountControl",
                "accountExpires",
                *(["objectSid"] if self.config.netbios_domain else []),
            ],
            allow_missing=True,
        )
        if self.config.netbios_domain:
            # RootDSE tokenGroups describes the authenticated connection. A name
            # reassigned between bind and search must not confer its new owner's role.
            token = self.search(connection, "", "(objectClass=*)", ["tokenGroups"], base_scope=True)
            sids = token.entry_raw_attributes.get("tokenGroups", [])
            user_sids = entry.entry_raw_attributes.get("objectSid", [])
            if (
                len(user_sids) != 1
                or not isinstance(user_sids[0], bytes)
                or not user_sids[0]
                or user_sids[0] not in sids
            ):
                raise _IdentityChanged()
        values = entry.entry_attributes_as_dict

        def single(key):
            items = values.get(key, [])
            if len(items) != 1:
                raise _Stop()
            return items[0]

        login = single("userPrincipalName")
        normalized = normalize_login(login)
        if normalized is None or normalized != login or "@" not in normalized:
            raise _Stop()

        def raw_integer(key):
            items = entry.entry_raw_attributes.get(key, [])
            if len(items) != 1 or not isinstance(items[0], bytes):
                raise _Stop()
            return int(items[0].decode("ascii"))

        flags = raw_integer("userAccountControl")
        expires = raw_integer("accountExpires")
        if not 0 <= expires <= 9223372036854775807 or not 0 <= flags <= 0xFFFFFFFF:
            raise _Stop()
        now_filetime = int((datetime.now(timezone.utc).timestamp() + 11644473600) * 10000000)
        active = not flags & 2 and (expires in (0, 9223372036854775807) or expires > now_filetime)
        display = values.get("displayName", [])
        return Subject(
            directory_id,
            self.guid(entry),
            normalized,
            str(display[0])[:255] if display else normalized,
            active,
        )

    def _direct_login(self, login: str, password: str) -> Outcome:
        from ldap3.utils.conv import escape_filter_chars

        domain = self.config.netbios_domain
        principal = login if "@" in login else f"{domain}\\{login}"
        connection = None
        stage = "CONNECT"
        attempted = False
        try:
            connection = self.connect(principal)
            connection.password = password
            self.remaining()
            stage = "BIND"
            attempted = True
            event = getattr(self, "credential_event", None)
            if event is not None:
                event.set()
            if not connection.bind() or not connection.bound:
                reason = bind_failure(connection.result)
                if reason == "UNAVAILABLE":
                    reason = "DIRECTORY_BIND_FAILED"
                return Outcome(reason, credential_attempted=True)
            connection.password = None
            stage = "IDENTITY"
            directory_id = self.directory_id(connection)
            # Resolve the principal actually bound by AD. A successful bind by
            # itself does not prove the caller owns the submitted directory name.
            self.remaining()
            identity = connection.extend.standard.who_am_i()
            prefix = f"u:{domain}\\"
            if not isinstance(identity, str) or not identity.casefold().startswith(
                prefix.casefold()
            ):
                return Outcome("IDENTITY_CHANGED", credential_attempted=True)
            sam = identity[len(prefix) :]
            if not sam or "\\" in sam or ("@" not in login and sam.casefold() != login.casefold()):
                return Outcome("IDENTITY_CHANGED", credential_attempted=True)
            clause = "(sAMAccountName=" + escape_filter_chars(sam) + ")"
            if "@" in login:
                clause += "(userPrincipalName=" + escape_filter_chars(login) + ")"
            stage = "PROFILE"
            subject = self.subject(connection, clause, directory_id)
            if not subject.active:
                return Outcome("ACCOUNT_DISABLED", credential_attempted=True)
            return Outcome("OK", subject, credential_attempted=True)
        except _IdentityChanged:
            return Outcome("IDENTITY_CHANGED", credential_attempted=True)
        except _Missing:
            return Outcome("NOT_FOUND", credential_attempted=True)
        except _Ambiguous:
            return Outcome("AMBIGUOUS", credential_attempted=True)
        except Exception:
            return Outcome(f"DIRECTORY_{stage}_FAILED", credential_attempted=attempted)
        finally:
            self.close(connection)

    def _probe(self) -> Outcome:
        connection = None
        try:
            connection = self.connect("")
            root = self.search(
                connection,
                "",
                "(objectClass=*)",
                ["defaultNamingContext", "supportedExtension"],
                base_scope=True,
            ).entry_attributes_as_dict
            if not root.get("defaultNamingContext"):
                return Outcome("DIRECTORY_PROFILE_FAILED")
            if self.config.netbios_domain and "1.3.6.1.4.1.4203.1.11.3" not in root.get(
                "supportedExtension", []
            ):
                return Outcome("DIRECTORY_IDENTITY_FAILED")
            return Outcome("OK")
        except Exception:
            return Outcome("DIRECTORY_CONNECT_FAILED")
        finally:
            self.close(connection)

    def execute(
        self, mode: str, identifier: str, password: str, *, expected_key: str | None = None
    ) -> Outcome:
        from ldap3.utils.conv import escape_filter_chars

        login = normalize_login(identifier)
        if mode in {"login", "lookup"} and login is None:
            return Outcome("INVALID_INPUT")
        if mode == "login" and not password_valid(password):
            return Outcome("INVALID_INPUT")
        if mode == "probe":
            return self._probe()
        if self.config.netbios_domain:
            if mode != "login" or login is None:
                return Outcome("UNAVAILABLE")
            verified = self._direct_login(login, password)
            if (
                expected_key is not None
                and verified.subject
                and verified.subject.key != expected_key
            ):
                return Outcome("IDENTITY_CHANGED", credential_attempted=True)
            return verified

        service = user = None
        attempted = False
        outcome = Outcome("UNAVAILABLE")
        try:
            service = self.connect(self.config.query_user)
            service.password = _private_bytes(self.config.password_file).decode(
                "utf-8"
            )  # preserve all whitespace
            self.remaining()
            if not service.bind() or not service.bound:
                raise _Stop()
            service.password = None
            directory_id = self.directory_id(service)
            if mode == "discover":
                return Outcome("OK", directory_id=directory_id)
            if mode == "guid":
                guid = UUID(identifier)
                clause = "(objectGUID=" + "".join(f"\\{b:02x}" for b in guid.bytes_le) + ")"
            else:
                if login is None:
                    return Outcome("INVALID_INPUT")
                attribute = "userPrincipalName" if "@" in login else "sAMAccountName"
                clause = f"({attribute}={escape_filter_chars(login)})"
            subject = self.subject(service, clause, directory_id)
            if mode != "login":
                return Outcome("OK", subject)
            if expected_key is not None and subject.key != expected_key:
                return Outcome("IDENTITY_CHANGED")
            if not subject.active:
                return Outcome("ACCOUNT_DISABLED")
            canonical_clause = "(userPrincipalName=" + escape_filter_chars(subject.login_name) + ")"
            if clause != canonical_clause:
                # Before using the password, the resolved UPN must still identify
                # exactly the GUID selected by the original logon name.
                binding = self.subject(service, canonical_clause, directory_id)
                if binding.key != subject.key:
                    return Outcome("IDENTITY_CHANGED")
                if not binding.active:
                    return Outcome("ACCOUNT_DISABLED")
            self.close(service)
            service = None
            user = self.connect(subject.login_name)
            user.password = password
            attempted = True
            event = getattr(self, "credential_event", None)
            if event is not None:
                event.set()
            self.remaining()
            if not user.bind() or not user.bound:
                return Outcome(bind_failure(user.result), credential_attempted=True)
            user.password = None
            self.remaining()
            if self.directory_id(user) != subject.directory_id:
                raise _Stop()
            # Re-read the exact server-canonical UPN after the successful UPN
            # bind, not just the old GUID. A rename/recreate race must not
            # authenticate a new same-name object into the old object's role.
            verified = self.subject(user, canonical_clause, directory_id)
            if verified.key != subject.key:
                return Outcome("IDENTITY_CHANGED", credential_attempted=True)
            if not verified.active:
                return Outcome("ACCOUNT_DISABLED", credential_attempted=True)
            outcome = Outcome("OK", verified, credential_attempted=True)
        except _Missing:
            outcome = Outcome("NOT_FOUND", credential_attempted=attempted)
        except _Ambiguous:
            outcome = Outcome("AMBIGUOUS", credential_attempted=attempted)
        except Exception:
            # No original exception/cause/connection object crosses this worker boundary.
            outcome = Outcome("UNAVAILABLE", credential_attempted=attempted)
        finally:
            try:
                self.close(service)
            finally:
                try:
                    self.close(user)
                finally:
                    password = ""
        return outcome


class Directory:
    def __init__(self, *, transport_factory=LdapTransport):
        self._pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="directory")
        self._slots = threading.BoundedSemaphore(8)  # four running and at most four waiting
        self._factory = transport_factory

    def perform(
        self,
        settings: Settings,
        mode: str,
        identifier: str = "",
        password: str = "",
        *,
        deadline: float | None = None,
        expected_key: str | None = None,
    ) -> Outcome:
        config = configuration(settings, discover=mode == "discover")
        if config is None:
            return Outcome("UNAVAILABLE")
        if mode in {"login", "lookup"} and normalize_login(identifier) is None:
            return Outcome("INVALID_INPUT")
        if mode == "login" and not password_valid(password):
            return Outcome("INVALID_INPUT")
        if not self._slots.acquire(blocking=False):
            return Outcome("UNAVAILABLE")
        deadline = (
            min(deadline, time.monotonic() + config.budget)
            if deadline is not None
            else time.monotonic() + config.budget
        )
        credential_event = threading.Event()

        def work():
            try:
                if time.monotonic() >= deadline:
                    return Outcome("UNAVAILABLE")
                transport = self._factory(config, deadline)
                transport.credential_event = credential_event
                return transport.execute(mode, identifier, password, expected_key=expected_key)
            except Exception:
                return Outcome("UNAVAILABLE", credential_attempted=credential_event.is_set())

        try:
            future = self._pool.submit(work)
        except RuntimeError:
            self._slots.release()
            return Outcome("UNAVAILABLE", credential_attempted=credential_event.is_set())
        # A timed-out response never releases a running worker's capacity early.
        future.add_done_callback(lambda _: self._slots.release())
        try:
            return future.result(timeout=max(0, deadline - time.monotonic()))
        except FutureTimeout:
            # Keep even an expired queued item's capacity until a worker
            # consumes it; canceled items must not grow an unbounded queue.
            return Outcome("UNAVAILABLE", credential_attempted=credential_event.is_set())


directory = Directory()


def get_directory() -> Directory:
    return directory
