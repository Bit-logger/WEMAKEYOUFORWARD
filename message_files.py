"""Files sent with messages: checked by content, kept in a private bucket (supabase/migration_018), one per message.

A file is only opened through a link that works for a minute, after the caller has checked who is asking.
"""
import logging
import secrets

import cv_files
from db import get_db, schema_missing

log = logging.getLogger(__name__)
BUCKET = "message-files"
MAX_BYTES = 5 * 1024 * 1024
IMAGES = {"png": ((b"\x89PNG\r\n\x1a\n",), "image/png"), "jpg": ((b"\xff\xd8\xff",), "image/jpeg")}
TYPES = "PDF, Word (.docx), text, PNG or JPG file up to 5 MB"
ACCEPT = ".pdf,.docx,.txt,.png,.jpg,.jpeg"


class FileError(Exception):
    """Message is safe to show."""


def _check(raw, filename):
    """(kind, mime type) decided from the content; the name must agree."""
    if len(raw) > MAX_BYTES:
        raise FileError("The file is larger than 5 MB.")
    ending = (filename or "").lower().rsplit(".", 1)[-1].replace("jpeg", "jpg")
    if ending in IMAGES:
        starts, mime = IMAGES[ending]
        if not raw.startswith(starts):
            raise FileError("This file is not a real picture.")
        return ending, mime
    if ending not in ("pdf", "docx", "txt"):
        raise FileError(f"Send a {TYPES}.")
    try:
        kind = cv_files.kind_of(raw, filename)
    except cv_files.CVError as exc:
        raise FileError(str(exc)) from None
    return kind, cv_files.MIME[kind]


def _bucket():
    return get_db().storage.from_(BUCKET)


def save(application_id, upload):
    """Check and store an uploaded file. Returns the message columns that describe it."""
    raw = upload.stream.read(MAX_BYTES + 1)
    kind, mime = _check(raw, upload.filename)
    path = f"applications/{int(application_id)}/{secrets.token_hex(16)}.{kind}"
    try:
        _bucket().upload(path, raw, {"content-type": mime, "upsert": "false"})
    except Exception as exc:
        log.error("Message file not stored (%s). Has supabase/migration_018 been run?", type(exc).__name__)
        raise FileError("Files can't be sent right now. Please try again later.") from None
    return {"file_path": path, "file_name": cv_files._clean_name(upload.filename, kind), "file_size": len(raw)}


def link(message):
    """Temporary download address of a (decrypted) message row. The caller has checked who is asking."""
    return _bucket().create_signed_url(message["file_path"], cv_files.LINK_SECONDS,
                                       {"download": message.get("file_name") or "file"})["signedURL"]


def paths(application_ids):
    """The stored files of these applications. Ask before the rows are deleted, remove() afterwards."""
    ids, found = list(application_ids), []
    try:
        for start in range(0, len(ids), 200):
            rows = get_db().table("messages").select("id,file_path").in_("application_id", ids[start:start + 200]).execute().data
            found += [r["file_path"] for r in rows or [] if r.get("file_path")]
    except Exception as exc:
        if not schema_missing(exc):                 # not there yet: then there are no files either
            raise
    return found


def remove(found):
    """Best effort: the messages are gone already, so a problem is written to the log."""
    try:
        for start in range(0, len(found), 100):
            _bucket().remove(found[start:start + 100])
    except Exception as exc:
        log.error("%s message files could not be deleted (%s). Delete them in Supabase > Storage > %s: %s", len(found), type(exc).__name__,
                  BUCKET, ", ".join(found[:50]))
