import os
import re
import secrets
import sqlite3
from urllib.parse import urlparse

import uvicorn
from fastapi import FastAPI, Form, Request
from fastapi.responses import HTMLResponse, PlainTextResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

try:
    from app.db import get_db, init_db
except ImportError:
    from db import get_db, init_db

app = FastAPI()
init_db()

TEMPLATES_DIR = os.path.join(os.path.dirname(__file__), "template")
templates = Jinja2Templates(directory=TEMPLATES_DIR)
templates.env.autoescape = True

SLUG_PATTERN = re.compile(r"^[a-z0-9-]{1,50}$")


def is_valid_http_url(url: str) -> bool:
    """Verify the URL is syntactically valid and uses http or https."""
    parsed = urlparse(url)
    return parsed.scheme.lower() in ("http", "https") and bool(parsed.netloc)


def sanitize_slug(raw: str) -> str:
    """Keep only lowercase alphanumeric characters and hyphens."""
    return re.sub(r"[^a-z0-9-]", "", raw.lower())


def redirect_by_slug(raw_slug: str):
    """Atomically increment the click count and redirect to the target URL."""
    slug = sanitize_slug(raw_slug)
    if not slug:
        return PlainTextResponse(
            "404 — That short link does not exist.", status_code=404
        )

    db = get_db()
    try:
        row = db.execute(
            "UPDATE links SET clicks = clicks + 1 WHERE slug = ? RETURNING target_url",
            (slug,),
        ).fetchone()
        db.commit()
    finally:
        db.close()

    if row is None:
        return PlainTextResponse(
            "404 — That short link does not exist.", status_code=404
        )

    # 302 Found tells browsers not to permanently cache the redirect so every click gets counted.
    return RedirectResponse(url=row["target_url"], status_code=302)


def fetch_recent_links() -> list[sqlite3.Row]:
    """Return the latest 25 shortened links."""
    db = get_db()
    try:
        return db.execute(
            "SELECT id, slug, target_url, clicks, created_at FROM links ORDER BY id DESC LIMIT 25"
        ).fetchall()
    finally:
        db.close()


def render_home(
    request: Request,
    *,
    error: str = "",
    status_code: int = 200,
    url_value: str = "",
    alias_value: str = "",
) -> HTMLResponse:
    """Render the home page with recent links and optional form feedback."""
    links = fetch_recent_links()
    return templates.TemplateResponse(
        request=request,
        name="index.jinja2",
        context={
            "links": links,
            "error": error,
            "url_value": url_value,
            "alias_value": alias_value,
        },
        status_code=status_code,
    )


@app.get("/", response_class=HTMLResponse)
def index(request: Request, go: str | None = None):
    """Handle link redirection (?go=) and recent links listing."""
    if go is not None:
        return redirect_by_slug(go)
    return render_home(request)


@app.post("/", response_class=HTMLResponse)
def create_link(request: Request, url: str = Form(""), alias: str = Form("")):
    """Validate and store a shortened URL, then redirect via PRG (303)."""
    url_value = url.strip()
    alias_value = alias.strip().lower()

    if not is_valid_http_url(url_value):
        return render_home(
            request,
            error="Please enter a valid URL starting with http:// or https://",
            status_code=422,
            url_value=url_value,
            alias_value=alias_value,
        )

    if alias_value and not SLUG_PATTERN.fullmatch(alias_value):
        return render_home(
            request,
            error="Custom alias may only contain lowercase letters, numbers, and hyphens (max 50 chars).",
            status_code=422,
            url_value=url_value,
            alias_value=alias_value,
        )

    db = get_db()
    try:
        if alias_value:
            try:
                db.execute(
                    "INSERT INTO links (slug, target_url) VALUES (?, ?)",
                    (alias_value, url_value),
                )
                db.commit()
                # Post/Redirect/Get (PRG) prevents duplicate submissions on refresh.
                return RedirectResponse(url=request.url_for("index"), status_code=303)
            except sqlite3.IntegrityError:
                return render_home(
                    request,
                    error="That custom alias is already taken.",
                    status_code=422,
                    url_value=url_value,
                    alias_value=alias_value,
                )

        for _ in range(5):
            slug = secrets.token_hex(3)
            try:
                db.execute(
                    "INSERT INTO links (slug, target_url) VALUES (?, ?)",
                    (slug, url_value),
                )
                db.commit()
                return RedirectResponse(url=request.url_for("index"), status_code=303)
            except sqlite3.IntegrityError:
                continue

        return render_home(
            request,
            error="Could not generate a unique short link. Please try again.",
            status_code=500,
            url_value=url_value,
            alias_value=alias_value,
        )
    finally:
        db.close()


@app.get("/r/{slug}")
def redirect_short_path(slug: str):
    """Support clean /r/<slug> redirect URLs in addition to ?go=<slug>."""
    return redirect_by_slug(slug)


if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=8000)
