"""Lokale Rechte für bereits serverseitig verifizierte TLS-Clients."""

import hashlib
import json
import os
import re
import ssl
import stat
import time
from dataclasses import dataclass
from types import MappingProxyType
from typing import Mapping, NamedTuple, Optional


_MAX_BYTES = 64 * 1024
_MAX_USERS = 64
_NAME = re.compile(r"[A-Za-z][A-Za-z0-9_.-]{0,47}")
_SHA256 = re.compile(r"[0-9a-f]{64}")
_ROLES = ("Beobachtung", "Bedienung", "Instandhaltung", "Leitung")
_JSON_STRING = re.compile(r'"((?:[^"\\]|\\.)*)"[ \t\r\n]*(:)?')
_POLICY_ERROR = "Ungültige lokale Benutzerkonfiguration."
_TLS_ERROR = "Ungültige TLS-Zugriffskonfiguration."


class AccessConfigError(ValueError):
    """Ungültige Zugriffskonfiguration; Meldung enthält keine Eingabedaten."""


class Principal(NamedTuple):
    name: str
    role: str
    not_before: Optional[int] = None
    not_after: Optional[int] = None

    def valid_at(self, now: float) -> bool:
        # Nur interne Zuordnungen/Test-Doubles haben kein Zertifikatsfenster.
        if self.not_before is None or self.not_after is None:
            return self.not_before is None and self.not_after is None
        return self.not_before <= now <= self.not_after

    @property
    def can_program(self) -> bool:
        return self.role in ("Bedienung", "Leitung")

    @property
    def can_reset(self) -> bool:
        return self.role in ("Instandhaltung", "Leitung")


def _unique_object(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise AccessConfigError(_POLICY_ERROR)
        obj[key] = value
    return obj


def _number(token):
    # Die einzige im Schema zulässige Zahl ist die JSON-Ganzzahl 1.
    if token != "1":
        raise AccessConfigError(_POLICY_ERROR)
    return 1


@dataclass(frozen=True, repr=False)
class AccessPolicy:
    _principals: Mapping[bytes, Principal]

    @classmethod
    def from_bytes(cls, raw: bytes) -> "AccessPolicy":
        if not isinstance(raw, bytes) or len(raw) > _MAX_BYTES:
            raise AccessConfigError(_POLICY_ERROR)
        try:
            text = raw.decode("utf-8")
            doc = json.loads(text, object_pairs_hook=_unique_object,
                             parse_int=_number, parse_float=_number, parse_constant=_number)
        except (ValueError, RecursionError):
            raise AccessConfigError(_POLICY_ERROR) from None
        # json.loads hat die Syntax geprüft. Nur Namen von Objektfeldern müssen
        # wörtlich sein; JSON-Escapes in Werten bleiben zulässig.
        if any(colon and "\\" in key for key, colon in _JSON_STRING.findall(text)):
            raise AccessConfigError(_POLICY_ERROR)
        if (not isinstance(doc, dict) or set(doc) != {"version", "users"}
                or type(doc["version"]) is not int or doc["version"] != 1):
            raise AccessConfigError(_POLICY_ERROR)
        users = doc["users"]
        if not isinstance(users, list) or not 1 <= len(users) <= _MAX_USERS:
            raise AccessConfigError(_POLICY_ERROR)

        names = set()
        principals = {}
        for entry in users:
            if not isinstance(entry, dict) or set(entry) != {"name", "role", "sha256"}:
                raise AccessConfigError(_POLICY_ERROR)
            name, role, fingerprint = entry["name"], entry["role"], entry["sha256"]
            if (not isinstance(name, str) or not _NAME.fullmatch(name)
                    or not isinstance(role, str) or role not in _ROLES
                    or not isinstance(fingerprint, str) or not _SHA256.fullmatch(fingerprint)):
                raise AccessConfigError(_POLICY_ERROR)
            digest = bytes.fromhex(fingerprint)
            normalized_name = name.lower()
            if normalized_name in names or digest in principals:
                raise AccessConfigError(_POLICY_ERROR)
            names.add(normalized_name)
            principals[digest] = Principal(name, role)
        return cls(MappingProxyType(principals))

    def identify(self, connection) -> Optional[Principal]:
        """Nur eine etablierte TLS-Verbindung aus dem lokalen Server verwenden."""
        try:
            if (not isinstance(connection, ssl.SSLSocket) or connection.server_side is not True
                    or connection.context.verify_mode not in (ssl.CERT_OPTIONAL, ssl.CERT_REQUIRED)):
                return None
            der = connection.getpeercert(binary_form=True)
            if not isinstance(der, bytes) or not der:
                return None
            cert = connection.getpeercert()
            if not isinstance(cert, dict):
                return None
            not_before = ssl.cert_time_to_seconds(cert["notBefore"])
            not_after = ssl.cert_time_to_seconds(cert["notAfter"])
            if not not_before <= time.time() <= not_after:
                return None
            principal = self._principals.get(hashlib.sha256(der).digest())
            if principal is None:
                return None
            return Principal(principal.name, principal.role, not_before, not_after)
        except Exception:
            # Fehlende/fehlerhafte TLS-Daten ergeben keine Identität.
            return None


def _check_policy_file(info):
    if (not stat.S_ISREG(info.st_mode) or info.st_mode & (stat.S_IWGRP | stat.S_IWOTH)
            or info.st_size > _MAX_BYTES):
        raise AccessConfigError(_POLICY_ERROR)


def load_policy(path) -> AccessPolicy:
    """Liest nur eine begrenzte, reguläre lokale Datei ohne Symlink-Endpunkt."""
    try:
        path = os.fspath(path)
        _check_policy_file(os.lstat(path))
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        try:
            _check_policy_file(os.fstat(fd))
            with os.fdopen(fd, "rb", closefd=False) as stream:
                raw = stream.read(_MAX_BYTES + 1)
        finally:
            os.close(fd)
    except (AttributeError, OSError, TypeError, ValueError, OverflowError):
        raise AccessConfigError(_POLICY_ERROR) from None
    return AccessPolicy.from_bytes(raw)


def configure_access(context, *, ca_path=None, users_path=None) -> Optional[AccessPolicy]:
    """Konfiguriert einen Serverkontext ohne vorab geladene Client-CAs vor Start."""
    if ca_path is None and users_path is None:
        return None
    if ca_path is None or users_path is None:
        raise AccessConfigError(_TLS_ERROR)
    policy = load_policy(users_path)
    try:
        if not os.fspath(ca_path):
            raise AccessConfigError(_TLS_ERROR)
        context.load_verify_locations(cafile=ca_path)
        context.verify_mode = ssl.CERT_OPTIONAL
    except (OSError, TypeError, ValueError, OverflowError):
        raise AccessConfigError(_TLS_ERROR) from None
    return policy
