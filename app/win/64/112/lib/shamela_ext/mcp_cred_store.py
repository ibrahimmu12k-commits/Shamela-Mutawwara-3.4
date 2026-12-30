# -*- coding: utf-8 -*-
"""Shamela 3.4 Credential Manager Compatibility Layer (Python 3.7.9 & 3.12 compatible).

Strictly isolated per installation under:
    ShamelaMutawwara:MCP:<installation_id>:local
    ShamelaMutawwara:MCP:<installation_id>:tunnel

Never accesses legacy 3.3 'ShamelaOriginalMCP:*' targets and never overwrites secrets
when CredReadW fails with an access or session error.
"""
from __future__ import print_function

import base64
import ctypes
from ctypes import wintypes
import hashlib
import json
import os
import re


CRED_TYPE_GENERIC = 1
CRED_PERSIST_LOCAL_MACHINE = 2
MAX_CREDENTIAL_BLOB_BYTES = 2560

_TUNNEL_ID_RE = re.compile(r"^tunnel_([a-z0-9]{4}_)?[a-z0-9]{32}$")
_TOKEN_RE = re.compile(r"^[A-Za-z0-9_\-]{40,100}$")
_ASCII_KEY_RE = re.compile(r"^[!-~]{16,2200}$")


class CredentialStoreError(RuntimeError):
    def __init__(self, code):
        super(CredentialStoreError, self).__init__(code)
        self.code = code


class _FILETIME(ctypes.Structure):
    _fields_ = [("dwLowDateTime", wintypes.DWORD), ("dwHighDateTime", wintypes.DWORD)]


class _CREDENTIALW(ctypes.Structure):
    _fields_ = [
        ("Flags", wintypes.DWORD),
        ("Type", wintypes.DWORD),
        ("TargetName", wintypes.LPWSTR),
        ("Comment", wintypes.LPWSTR),
        ("LastWritten", _FILETIME),
        ("CredentialBlobSize", wintypes.DWORD),
        ("CredentialBlob", ctypes.POINTER(ctypes.c_ubyte)),
        ("Persist", wintypes.DWORD),
        ("AttributeCount", wintypes.DWORD),
        ("Attributes", ctypes.c_void_p),
        ("TargetAlias", wintypes.LPWSTR),
        ("UserName", wintypes.LPWSTR),
    ]


_PCREDENTIALW = ctypes.POINTER(_CREDENTIALW)
_advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)

_CredWriteW = _advapi32.CredWriteW
_CredWriteW.argtypes = [_PCREDENTIALW, wintypes.DWORD]
_CredWriteW.restype = wintypes.BOOL

_CredReadW = _advapi32.CredReadW
_CredReadW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(_PCREDENTIALW)]
_CredReadW.restype = wintypes.BOOL

_CredDeleteW = _advapi32.CredDeleteW
_CredDeleteW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD]
_CredDeleteW.restype = wintypes.BOOL

_CredFree = _advapi32.CredFree
_CredFree.argtypes = [ctypes.c_void_p]
_CredFree.restype = None


def _default_home():
    here = os.path.abspath(__file__)
    # app/win/64/112/lib/shamela_ext/mcp_cred_store.py -> 7 levels up to Shamela root
    return os.path.abspath(os.path.join(os.path.dirname(here), "..", "..", "..", "..", "..", ".."))


def get_installation_id(shamela_home=None):
    home = os.path.realpath(os.path.abspath(shamela_home or _default_home()))
    local_app = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~\\AppData\\Local")
    base_dir = os.path.join(local_app, "ShamelaMutawwara", "3.4", "MCP")
    digest = hashlib.sha256(home.lower().encode("utf-8")).hexdigest()[:24]
    ref_path = os.path.join(base_dir, "installation-{}.json".format(digest))
    if not os.path.isfile(ref_path):
        if not os.path.isdir(base_dir):
            os.makedirs(base_dir)
        inst_id = hashlib.sha256(os.urandom(32)).hexdigest()[:32]
        try:
            fd = os.open(ref_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            try:
                os.write(fd, json.dumps({"installation_id": inst_id}).encode("utf-8"))
            finally:
                os.close(fd)
        except OSError:
            pass
    with open(ref_path, "rb") as f:
        data = json.loads(f.read().decode("utf-8"))
    val = str(data.get("installation_id") or "")
    if not re.match(r"^[0-9a-f]{32}$", val):
        raise CredentialStoreError("CREDENTIAL_INVALID_FORMAT")
    return val


def target_name_for(kind, shamela_home=None):
    if kind not in ("local", "tunnel"):
        raise CredentialStoreError("CREDENTIAL_INVALID_FORMAT")
    return "ShamelaMutawwara:MCP:{}:{}".format(get_installation_id(shamela_home), kind)


def _map_winerror(err_code, default_code):
    if err_code == 1168:
        return "CREDENTIAL_NOT_FOUND"
    if err_code == 5:
        return "CREDENTIAL_ACCESS_DENIED"
    if err_code == 1312:
        return "CREDENTIAL_SESSION_UNAVAILABLE"
    return default_code


def _validate_payload(kind, payload):
    if not isinstance(payload, dict) or payload.get("version") != 1:
        raise CredentialStoreError("CREDENTIAL_INVALID_FORMAT")
    if kind == "local":
        tok = str(payload.get("token") or "")
        if set(payload.keys()) != {"version", "token"} or not _TOKEN_RE.match(tok):
            raise CredentialStoreError("CREDENTIAL_INVALID_FORMAT")
    elif kind == "tunnel":
        tid = str(payload.get("id") or "")
        key = payload.get("key")
        if (
            set(payload.keys()) != {"version", "id", "key"}
            or not _TUNNEL_ID_RE.match(tid)
            or not isinstance(key, str)
            or not _ASCII_KEY_RE.match(key)
        ):
            raise CredentialStoreError("CREDENTIAL_INVALID_FORMAT")
    else:
        raise CredentialStoreError("CREDENTIAL_INVALID_FORMAT")
    return payload


def _read_entry(kind, shamela_home=None):
    tname = target_name_for(kind, shamela_home)
    pcred = _PCREDENTIALW()
    ok = _CredReadW(tname, CRED_TYPE_GENERIC, 0, ctypes.byref(pcred))
    if not ok:
        err = ctypes.get_last_error()
        raise CredentialStoreError(_map_winerror(err, "CREDENTIAL_ERROR"))
    try:
        cred = pcred.contents
        size = int(cred.CredentialBlobSize)
        if size <= 0 or size > MAX_CREDENTIAL_BLOB_BYTES or not cred.CredentialBlob:
            raise CredentialStoreError("CREDENTIAL_INVALID_FORMAT")
        raw = bytes(bytearray(cred.CredentialBlob[i] for i in range(size)))
        parsed = json.loads(raw.decode("utf-16-le"))
    except CredentialStoreError:
        raise
    except Exception:
        raise CredentialStoreError("CREDENTIAL_INVALID_FORMAT")
    finally:
        _CredFree(pcred)
    return _validate_payload(kind, parsed)


def _write_entry(kind, shamela_home=None, **fields):
    payload = dict(version=1)
    payload.update(fields)
    _validate_payload(kind, payload)
    blob_text = json.dumps(payload, separators=(",", ":"))
    raw = blob_text.encode("utf-16-le")
    if len(raw) > MAX_CREDENTIAL_BLOB_BYTES:
        raise CredentialStoreError("CREDENTIAL_INVALID_FORMAT")
    tname = target_name_for(kind, shamela_home)
    buf = (ctypes.c_ubyte * max(1, len(raw)))()
    for i, b in enumerate(bytearray(raw)):
        buf[i] = b
    cred = _CREDENTIALW()
    cred.Flags = 0
    cred.Type = CRED_TYPE_GENERIC
    cred.TargetName = tname
    cred.Comment = "Shamela Mutawwara 3.4 MCP Credential"
    cred.CredentialBlobSize = len(raw)
    cred.CredentialBlob = ctypes.cast(buf, ctypes.POINTER(ctypes.c_ubyte))
    cred.Persist = CRED_PERSIST_LOCAL_MACHINE
    cred.AttributeCount = 0
    cred.Attributes = None
    cred.UserName = "Shamela 3.4"
    ok = _CredWriteW(ctypes.byref(cred), 0)
    if not ok:
        err = ctypes.get_last_error()
        raise CredentialStoreError(_map_winerror(err, "CREDENTIAL_WRITE_FAILED"))
    if _read_entry(kind, shamela_home) != payload:
        raise CredentialStoreError("CREDENTIAL_WRITE_FAILED")
    return True


def _delete_entry(kind, shamela_home=None):
    tname = target_name_for(kind, shamela_home)
    ok = _CredDeleteW(tname, CRED_TYPE_GENERIC, 0)
    if not ok:
        err = ctypes.get_last_error()
        raise CredentialStoreError(_map_winerror(err, "CREDENTIAL_DELETE_FAILED"))
    try:
        _read_entry(kind, shamela_home)
    except CredentialStoreError as exc:
        if exc.code == "CREDENTIAL_NOT_FOUND":
            return True
        raise
    raise CredentialStoreError("CREDENTIAL_DELETE_FAILED")


def ensure_local_bearer_token(rotate=False, shamela_home=None):
    if not rotate:
        try:
            return _read_entry("local", shamela_home)["token"]
        except CredentialStoreError as exc:
            if exc.code != "CREDENTIAL_NOT_FOUND":
                raise
    token = base64.urlsafe_b64encode(os.urandom(36)).decode("ascii").rstrip("=")
    _write_entry("local", shamela_home, token=token)
    return token


def get_tunnel_credentials(shamela_home=None):
    item = _read_entry("tunnel", shamela_home)
    return item["id"], item["key"]


def save_tunnel_credentials(tunnel_id, api_key, shamela_home=None):
    _write_entry("tunnel", shamela_home, id=tunnel_id, key=api_key)
    return True


def delete_tunnel_credentials(shamela_home=None):
    return _delete_entry("tunnel", shamela_home)


_REDACT_PATTERNS = [
    re.compile(r"sk-[A-Za-z0-9_\-]{10,}"),
    re.compile(r"Bearer\s+[A-Za-z0-9_\-\.=]{12,}", re.IGNORECASE),
    re.compile(r"(control_plane_api_key|api[_-]?key|authorization|token)\s*[:=]\s*[\"']?[^\s\"',}]+", re.IGNORECASE),
    re.compile(r"\b[0-9a-fA-F]{64}\b"),
]


def redact_secrets(text):
    out = str(text or "")
    for pat in _REDACT_PATTERNS:
        out = pat.sub("[REDACTED_SECRET]", out)
    return out
