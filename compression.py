"""Sends pages, CSS, JavaScript and JSON compressed (gzip). Azure App Service does not do this by itself.

Every compressed answer that can hold a form token gets a random length ("Heal the BREACH"), so nobody who can only
watch the size of the traffic can work out the token. Admin pages are never compressed.
"""
import gzip
import io
import secrets
import threading

from flask import request

TYPES = {"text/html", "text/css", "text/plain", "text/javascript", "application/javascript", "application/json",
         "application/xml", "image/svg+xml"}
MIN_BYTES = 1000
MAX_FILES = 200
_files, _lock = {}, threading.Lock()        # (file, version) -> compressed bytes: each file is compressed once


def _pack(raw, level, padding=0):
    out = io.BytesIO()
    name = "x" * secrets.randbelow(padding) if padding else ""      # part of the gzip header; browsers ignore it
    with gzip.GzipFile(filename=name, mode="wb", compresslevel=level, fileobj=out, mtime=0) as gz:
        gz.write(raw)
    return out.getvalue()


def _static(resp):
    key = (request.path, resp.get_etag()[0])
    if key not in _files:
        packed = _pack(resp.get_data(), 9)
        with _lock:
            if len(_files) >= MAX_FILES:
                _files.clear()
            _files[key] = packed
    return _files[key]


def install(app, admin_prefix):
    """Call it before any other after_request function is added: Flask runs the first one last."""
    @app.after_request
    def compress(resp):
        if resp.mimetype not in TYPES or request.path.startswith((admin_prefix, "/api/admin/")):
            return resp
        resp.vary.add("Accept-Encoding")
        if (request.method == "HEAD" or resp.status_code in (204, 206, 304) or "Content-Encoding" in resp.headers
                or request.accept_encodings.quality("gzip") <= 0):
            return resp
        static = request.endpoint == "static"
        if resp.is_streamed and not static:
            return resp
        resp.direct_passthrough = False
        if len(resp.get_data()) < MIN_BYTES:
            return resp
        etag, _weak = resp.get_etag()
        resp.set_data(_static(resp) if static else _pack(resp.get_data(), 5, padding=100))
        resp.headers["Content-Encoding"] = "gzip"
        if etag:
            resp.set_etag(etag, weak=True)          # same content, other bytes
        resp.headers.pop("Accept-Ranges", None)
        return resp
