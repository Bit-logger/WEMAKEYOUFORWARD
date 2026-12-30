"""No page may run code from another website, and the admin pages may not run inline code without this page's nonce."""
import re
from pathlib import Path

import pytest

import app as app_module

ROOT = Path(__file__).resolve().parent.parent
TEMPLATES = ROOT / "templates"
ADMIN = "/" + app_module.ADMIN_PATH
# Everything that can be shown under the admin address.
ADMIN_TEMPLATES = [TEMPLATES / "base.html", TEMPLATES / "admin.html", TEMPLATES / "404.html",
                   *sorted((TEMPLATES / "admin_auth").glob("*.html")), *sorted((TEMPLATES / "admin_manage").glob("*.html"))]


@pytest.fixture
def client():
    return app_module.app.test_client()


def script_src(response):
    policy = response.headers["Content-Security-Policy"]
    return next(p for p in policy.split("; ") if p.startswith("script-src "))


def test_no_template_loads_a_script_from_another_host():
    for path in TEMPLATES.rglob("*.html"):
        found = re.findall(r"<script[^>]*\ssrc=[\"'](?:https?:)?//[^\"']*", path.read_text(encoding="utf-8"))
        assert not found, f"{path.name}: {found}"


def test_local_files_are_served(client):
    html = client.get("/").get_data(as_text=True)
    for name in ("css/tailwind.css", "js/icons.js"):
        assert f"/static/{name}" in html
        assert client.get(f"/static/{name}").status_code == 200


def test_the_icon_file_has_every_icon_that_is_used():
    """The same search as tools/css/icons.mjs, which makes the file."""
    root = TEMPLATES.parent
    known = set((root / "tools/css/icon-names.txt").read_text("utf8").split())
    ours = set(re.findall(r'^"([a-z0-9-]+)":', (root / "static/js/icons.js").read_text("utf8"), re.M))
    files = [*root.glob("*.py"), *TEMPLATES.rglob("*.html"), *(p for p in (root / "static/js").glob("*.js") if p.name != "icons.js")]
    words = {w for f in files for w in re.findall(r"(?<=['\"`])[a-z][a-z0-9]*(?:-[a-z0-9]+)*(?=['\"`])", f.read_text("utf8"))}
    used = {w for w in words if re.sub(r"(?:^|-)(\w)", lambda m: m[1].upper(), w) in known}
    literal = {n for f in files for n in re.findall(r'data-lucide="([a-z0-9-]+)"', f.read_text("utf8"))}
    assert len(ours) > 100 and literal <= ours
    assert not used - ours, "run: cd tools/css && npm ci --ignore-scripts && npm run icons"


def test_public_policy_allows_only_stripe_as_other_host(client):
    assert re.fullmatch(r"script-src 'self' 'nonce-[\w-]{20,}' https://js.stripe.com", script_src(client.get("/")))


@pytest.mark.parametrize("path", ["/login", "/recover", "/setup", "/no-such-page"])
def test_admin_policy_needs_a_nonce(client, path):
    first, second = client.get(ADMIN + path), client.get(ADMIN + path)
    nonce = re.fullmatch(r"script-src 'self' 'nonce-([\w-]{20,})'", script_src(first)).group(1)
    assert script_src(first) != script_src(second)                 # a new value on every page
    html = first.get_data(as_text=True)
    inline = re.findall(r"<script(?![^>]*\ssrc=)([^>]*)>", html)
    assert inline and all(f'nonce="{nonce}"' in tag for tag in inline)


def test_admin_policy_is_not_used_for_lookalike_addresses(client):
    assert "https://js.stripe.com" in script_src(client.get(ADMIN + "x"))


SCRIPTS = [p for p in (TEMPLATES.parent / "static" / "js").glob("*.js") if p.name != "jobs.js"]        # jobs.js: no page uses it


@pytest.mark.parametrize("path", [*TEMPLATES.rglob("*.html"), *SCRIPTS], ids=lambda p: f"{p.parent.name}-{p.name}")
def test_no_page_has_inline_code(path):
    """The policy blocks onclick="..." and plain <script> blocks: use data-... attributes and static/js instead."""
    text = path.read_text(encoding="utf-8")
    assert not re.findall(r"\son[a-z]+\s*=\s*[\"']|javascript:", text)
    for tag in re.findall(r"<script(?![^>]*\ssrc=)([^>]*)>", text):
        assert "csp_nonce()" in tag or "application/json" in tag or "application/ld+json" in tag


def test_authenticator_qr_code_stays_on_white():
    """The dark theme repaints .bg-white dark blue, which made the black QR code nearly invisible."""
    text = (TEMPLATES / "admin_auth" / "enroll.html").read_text(encoding="utf-8")
    tag = re.search(r'<img src="{{ qr }}"[^>]*>', text).group(0)
    assert "background:#fff !important" in tag
