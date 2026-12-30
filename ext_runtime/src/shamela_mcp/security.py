"""Read-only database guard with zero-write ACID WAL snapshot support and path redaction."""
from contextlib import contextmanager
import os
from pathlib import Path
import re
import sqlite3
import struct
import time


class Fault(Exception):
    """Only stable error codes cross the transport."""


def check(ok, code='INVALID_ARGUMENT'):
    if not ok:
        raise Fault(code)


def stamp(p):
    try:
        s = p.stat()
        return s.st_ino, s.st_size, s.st_mtime_ns
    except FileNotFoundError:
        return None


def local(root, p):
    check(p.is_relative_to(root), 'POLICY_DENIED')
    for component in [p, *p.parents]:
        if component == root:
            break
        check(not component.is_symlink() and not component.is_junction(), 'POLICY_DENIED')
    check(p.resolve().is_relative_to(root), 'POLICY_DENIED')
    return p


def version(p):
    return tuple(stamp(p.with_name(p.name + suffix)) for suffix in ('', '-wal', '-journal'))


def _wal_cksum(data, s1, s2, big_endian):
    fmt = '>II' if big_endian else '<II'
    limit = len(data) - (len(data) % 8)
    for i in range(0, limit, 8):
        x1, x2 = struct.unpack_from(fmt, data, i)
        s1 = (s1 + x1 + s2) & 0xFFFFFFFF
        s2 = (s2 + x2 + s1) & 0xFFFFFFFF
    return s1, s2


def apply_wal(db_bytes, wal_bytes):
    """Overlay only checksum-verified committed WAL transactions onto an in-memory DB image.
    Uncommitted tail frames and stale post-reset frames are ignored per SQLite WAL specification.
    """
    if not wal_bytes or len(wal_bytes) < 32:
        return db_bytes
    magic, _ver, psize, _seq, salt1, salt2, h1, h2 = struct.unpack_from('>IIIIIIII', wal_bytes, 0)
    if magic not in (0x377F0682, 0x377F0683) or psize < 512 or (psize & (psize - 1)):
        return db_bytes
    big = magic == 0x377F0683
    if _wal_cksum(wal_bytes[:24], 0, 0, big) != (h1, h2):
        return db_bytes
    s1, s2 = h1, h2
    fsize = 24 + psize
    off = 32
    tx_pages = {}
    committed = {}
    committed_db_size = None
    while off + fsize <= len(wal_bytes):
        pgno, db_sz, fs1, fs2, fc1, fc2 = struct.unpack_from('>IIIIII', wal_bytes, off)
        if fs1 != salt1 or fs2 != salt2 or pgno == 0:
            break
        s1, s2 = _wal_cksum(wal_bytes[off:off + 8], s1, s2, big)
        s1, s2 = _wal_cksum(wal_bytes[off + 24:off + fsize], s1, s2, big)
        if (s1, s2) != (fc1, fc2):
            break
        tx_pages[pgno] = wal_bytes[off + 24:off + fsize]
        if db_sz > 0:
            committed.update(tx_pages)
            tx_pages.clear()
            committed_db_size = db_sz
        off += fsize
    if committed_db_size is None:
        return db_bytes
    out = bytearray(db_bytes)
    target_len = committed_db_size * psize
    if len(out) < target_len:
        out.extend(b'\x00' * (target_len - len(out)))
    elif len(out) > target_len:
        del out[target_len:]
    for pgno, pdata in committed.items():
        pos = (pgno - 1) * psize
        if pos + psize <= len(out):
            out[pos:pos + psize] = pdata
    if len(out) >= 32:
        struct.pack_into('>I', out, 28, committed_db_size)
    return bytes(out)


def _open_snapshot_or_guard(p):
    import pywintypes
    import win32file as wf

    wal_path = p.with_name(p.name + '-wal')
    last_err = 'DB_BUSY'
    for attempt in range(4):
        start = version(p)
        if start[0] is None:
            raise Fault('BOOK_MAP_MISSING')
        # Active rollback journal indicates an in-flight classic rollback transaction.
        if start[2] and start[2][1] > 0:
            if attempt < 3:
                time.sleep(0.04 * (attempt + 1))
                continue
            raise Fault('DB_BUSY')
        has_wal_bytes = bool(start[1] and start[1][1] > 0)
        guard = None
        if not has_wal_bytes:
            try:
                guard = wf.CreateFile(
                    str(p), wf.GENERIC_READ, wf.FILE_SHARE_READ, None, wf.OPEN_EXISTING, 0, None
                )
            except pywintypes.error as exc:
                if exc.winerror != 32:
                    raise Fault('DB_BUSY') from None
        if guard is not None:
            if version(p) != start:
                guard.Close()
                if attempt < 3:
                    time.sleep(0.04 * (attempt + 1))
                    continue
                raise Fault('DB_BUSY')
            con = sqlite3.connect(p.as_uri() + '?mode=ro&immutable=1', uri=True, timeout=0.4)
            return con, guard, start

        # Live GUI writer holds handle or non-empty WAL exists: build an atomic zero-write memory image.
        check(start[0][1] <= 256 * 1024**2, 'DB_BUSY')
        if has_wal_bytes:
            check(start[1][1] <= 128 * 1024**2, 'DB_BUSY')
        try:
            buf = p.read_bytes()
            wal_buf = wal_path.read_bytes() if (has_wal_bytes and wal_path.is_file()) else b''
        except OSError:
            if attempt < 3:
                time.sleep(0.04 * (attempt + 1))
                continue
            raise Fault('DB_BUSY') from None
        if version(p) != start or buf[:16] != b'SQLite format 3\x00':
            if attempt < 3:
                time.sleep(0.04 * (attempt + 1))
                continue
            raise Fault('DB_BUSY')
        merged = apply_wal(buf, wal_buf) if wal_buf else buf
        con = sqlite3.connect(':memory:')
        con.deserialize(merged[:18] + b'\x01\x01' + merged[20:])
        return con, None, start
    raise Fault(last_err)


@contextmanager
def read_db(root, p, table, columns):
    """Read SQLite databases safely with zero disk writes (no -wal/-shm creation or mutation),
    even concurrently while shamela.exe holds live WAL connections.
    """
    local(root, p)
    check(p.is_file(), 'BOOK_MAP_MISSING')
    con = guard = None
    try:
        con, guard, start = _open_snapshot_or_guard(p)
        con.row_factory = sqlite3.Row
        con.execute('PRAGMA temp_store=MEMORY')
        con.execute('PRAGMA query_only=ON')
        con.execute('PRAGMA trusted_schema=OFF')
        if hasattr(con, 'enable_load_extension'):
            con.enable_load_extension(False)
        existing_cols = {r[1] for r in con.execute('PRAGMA table_info(' + table + ')')}
        check(set(columns.split()) <= existing_cols, 'DB_SCHEMA_UNSUPPORTED')
        allowed = {sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ, sqlite3.SQLITE_FUNCTION}
        con.set_authorizer(
            lambda op, a, b, *rest: sqlite3.SQLITE_OK
            if (
                op in allowed
                and (op != sqlite3.SQLITE_FUNCTION or b in ('sum', 'count', 'min', 'max', 'coalesce', 'length'))
            )
            or (op == sqlite3.SQLITE_PRAGMA and a == 'table_info')
            else sqlite3.SQLITE_DENY
        )
        yield con
        if guard is not None:
            check(version(p) == start, 'DB_BUSY')
    except sqlite3.Error as exc:
        raise Fault('DB_BUSY' if 'lock' in str(exc).lower() else 'DB_SCHEMA_UNSUPPORTED') from None
    finally:
        if con is not None:
            con.close()
        if guard is not None:
            guard.Close()


def safe_data(obj):
    if isinstance(obj, str):
        return re.sub(r'(?i)(?:[A-Z]:[\\/]|\\\\|file:/|/(?:home|users)/)[^\r\n]*', '[مسار محلي محجوب]', obj)
    if isinstance(obj, list):
        return [safe_data(x) for x in obj]
    if isinstance(obj, dict):
        return {k: safe_data(v) for k, v in obj.items()}
    return obj
