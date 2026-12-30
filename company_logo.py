"""Company logos: checked by content and stored in a public bucket (Supabase Storage, migration_015).

The name and the browser's MIME type are never trusted. SVG is refused: it can contain scripts. Files get a random name,
so a new logo is a new address and browsers may keep the old one for a year. db.logo_url gives the address.
"""
import logging
import secrets

import db

log = logging.getLogger(__name__)
MAX_BYTES = 1024 * 1024
MAX_SIDE = 4000                     # a small file can still unpack to an enormous picture
MIME = {"png": "image/png", "jpg": "image/jpeg", "webp": "image/webp"}
WRONG_TYPE = "Upload the logo as a PNG, JPG or WebP picture."


class LogoError(Exception):
    """Message is safe to show to the visitor."""


def _jpeg_size(raw):
    at = 2
    while at + 9 < len(raw) and raw[at] == 0xFF:
        kind, length = raw[at + 1], int.from_bytes(raw[at + 2:at + 4], "big")
        if 0xC0 <= kind <= 0xCF and kind not in (0xC4, 0xC8, 0xCC):         # the block that has the size
            return int.from_bytes(raw[at + 7:at + 9], "big"), int.from_bytes(raw[at + 5:at + 7], "big")
        at += 2 + length
    return 0, 0


def _webp_size(raw):
    kind = raw[12:16]
    if kind == b"VP8X":
        return 1 + int.from_bytes(raw[24:27], "little"), 1 + int.from_bytes(raw[27:30], "little")
    if kind == b"VP8L":
        bits = int.from_bytes(raw[21:25], "little")
        return 1 + (bits & 0x3FFF), 1 + (bits >> 14 & 0x3FFF)
    return int.from_bytes(raw[26:28], "little") & 0x3FFF, int.from_bytes(raw[28:30], "little") & 0x3FFF


def kind_of(raw):
    """'png' | 'jpg' | 'webp'; raises LogoError for anything else."""
    if len(raw) > MAX_BYTES:
        raise LogoError("The logo is larger than 1 MB. Choose a smaller picture.")
    if raw.startswith(b"\x89PNG\r\n\x1a\n") and raw[12:16] == b"IHDR":
        kind, size = "png", (int.from_bytes(raw[16:20], "big"), int.from_bytes(raw[20:24], "big"))
    elif raw.startswith(b"\xff\xd8\xff"):
        kind, size = "jpg", _jpeg_size(raw)
    elif raw[:4] == b"RIFF" and raw[8:12] == b"WEBP" and len(raw) >= 30:
        kind, size = "webp", _webp_size(raw)
    else:
        raise LogoError(WRONG_TYPE)
    if not 0 < min(size) <= max(size) <= MAX_SIDE:
        raise LogoError(f"This picture can't be used. Choose one of at most {MAX_SIDE} x {MAX_SIDE} pixels.")
    return kind


def save(raw):
    """Check and store a logo. Returns its path, for companies.logo_path."""
    kind = kind_of(raw)
    path = f"{secrets.token_hex(16)}.{kind}"
    try:
        db.get_db().storage.from_(db.LOGO_BUCKET).upload(
            path, raw, {"content-type": MIME[kind], "cache-control": "31536000", "upsert": "false"})
    except Exception as exc:
        log.error("Logo upload failed (%s)", type(exc).__name__)
        raise LogoError("Logos can't be saved right now. Save without the logo, or try again later.") from None
    return path


def remove(path):
    """Never raises: at worst a file stays that nothing points to."""
    if path:
        try:
            db.get_db().storage.from_(db.LOGO_BUCKET).remove([path])
        except Exception as exc:
            log.error("Logo file could not be deleted (%s)", type(exc).__name__)
