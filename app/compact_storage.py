"""Lossless, versioned storage for sync evidence. Legacy fields remain readable."""
import sqlite3
import zlib

MAGIC = b'\x00SC14\xffz1'
FIELDS = {
    'actual_refresh_stages': {'payload', 'before_payload'},
    'raw_export_responses': {'request', 'response'},
    'debtor_ageing_sources': {'payload'},
    'ageing_incremental_checks': {'payload'},
    'season_sources': {'payload'},
}


def pack(value):
    if value is None:
        return None
    text = isinstance(value, str)
    raw = value.encode('utf-8') if text else value
    if not isinstance(raw, bytes):
        raise ValueError('Unexpected evidence storage type')
    if len(raw) < 128 and not raw.startswith(MAGIC):
        return value
    compressed = MAGIC + (b'T' if text else b'B') + zlib.compress(raw, 3)
    return compressed if len(compressed) < len(raw) or raw.startswith(MAGIC) else value


def unpack(value):
    if not isinstance(value, bytes) or not value.startswith(MAGIC):
        return value
    kind = value[len(MAGIC):len(MAGIC)+1]
    decoder = zlib.decompressobj()
    raw = decoder.decompress(value[len(MAGIC)+1:], 128*1024*1024 + 1)
    if not decoder.eof or decoder.unused_data or kind not in (b'T', b'B') or len(raw)>128*1024*1024:
        raise ValueError('Invalid compressed evidence')
    return raw.decode('utf-8') if kind == b'T' else raw


def decoded_row(cursor, row):
    if any(isinstance(v, bytes) for v in row):
        row = tuple(unpack(v) for v in row)
    return sqlite3.Row(cursor, row)
