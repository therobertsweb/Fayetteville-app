"""Independent shared storage and API for app podcasts.

The news API is used only to verify an existing app session and ownership of a
related article. Episodes, covers, and uploaded MP3s live in this service.
"""

import os
import re
import logging
import sqlite3
import uuid
import json
import hmac
import hashlib
import time
from contextlib import closing
from datetime import datetime, timezone, timedelta
from ipaddress import ip_address
from pathlib import Path
from urllib.parse import urlparse

import httpx
from fastapi import FastAPI, File, Form, Header, HTTPException, UploadFile, Request
from fastapi.responses import FileResponse, HTMLResponse
from pydantic import BaseModel
from typing import Literal


DATA_DIR = Path(os.environ.get("PODCAST_DATA_DIR", "./podcast_data")).resolve()
PUBLIC_BASE = os.environ.get("PODCAST_PUBLIC_BASE_URL", "https://podcasts.example.invalid").rstrip("/")
NEWS_API = os.environ.get("NEWS_API_BASE_URL", "https://fayettevillethepeoplevoice.com/api/v1").rstrip("/")
NEWS_ORIGIN = NEWS_API.split("/api/", 1)[0]
MAX_AUDIO = 85 * 1024 * 1024
MAX_COVER = 5 * 1024 * 1024
PAGE_SIZE = 20


def env_integer(name, default):
    try:
        return int(os.environ.get(name, default))
    except ValueError:
        return 0


PROMOTION_PRICE_CENTS = env_integer("PROMOTION_PRICE_CENTS", "500")
PROMOTION_CURRENCY = os.environ.get("PROMOTION_CURRENCY", "usd").lower()
PROMOTION_DAYS = env_integer("PROMOTION_DAYS", "7")
STRIPE_SECRET_KEY = os.environ.get("STRIPE_SECRET_KEY", "")
STRIPE_WEBHOOK_SECRET = os.environ.get("STRIPE_WEBHOOK_SECRET", "")
app = FastAPI(title="The People Voice Podcasts", version="1.0.0")


def db_connection():
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(DATA_DIR / "episodes.sqlite3", timeout=30)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA journal_mode=WAL")
    connection.execute("""CREATE TABLE IF NOT EXISTS episodes (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        title TEXT NOT NULL,
        author_id INTEGER NOT NULL,
        author TEXT NOT NULL,
        audio_url TEXT NOT NULL,
        cover_file TEXT NOT NULL,
        created_at TEXT NOT NULL,
        article_id INTEGER,
        article_title TEXT
    )""")
    connection.execute("""CREATE TABLE IF NOT EXISTS reactions (
        episode_id INTEGER NOT NULL,
        user_id INTEGER NOT NULL,
        value TEXT NOT NULL CHECK(value IN ('like','dislike')),
        PRIMARY KEY (episode_id, user_id)
    )""")
    connection.execute("""CREATE TABLE IF NOT EXISTS comments (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        episode_id INTEGER NOT NULL,
        user_id INTEGER NOT NULL,
        author TEXT NOT NULL,
        body TEXT NOT NULL,
        created_at TEXT NOT NULL
    )""")
    connection.execute("CREATE INDEX IF NOT EXISTS comments_episode_idx ON comments(episode_id,id)")
    connection.execute("""CREATE TABLE IF NOT EXISTS promotions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        buyer_id INTEGER NOT NULL,
        buyer_username TEXT NOT NULL,
        article_id INTEGER NOT NULL,
        article_title TEXT NOT NULL,
        article_image TEXT,
        operation_id TEXT NOT NULL,
        stripe_session_id TEXT UNIQUE,
        checkout_url TEXT,
        amount_cents INTEGER NOT NULL,
        currency TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'checkout',
        payment_status TEXT NOT NULL DEFAULT 'unpaid',
        created_at TEXT NOT NULL,
        paid_at TEXT,
        decided_at TEXT,
        decided_by INTEGER,
        decision_reason TEXT,
        starts_at TEXT,
        ends_at TEXT,
        version INTEGER NOT NULL DEFAULT 1,
        UNIQUE(buyer_id, operation_id)
    )""")
    connection.execute("CREATE INDEX IF NOT EXISTS promotions_status_idx ON promotions(status,paid_at)")
    connection.execute("""CREATE TABLE IF NOT EXISTS promotion_events (
        event_id TEXT PRIMARY KEY,
        promotion_id INTEGER NOT NULL,
        processed_at TEXT NOT NULL
    )""")
    return connection


def episode_json(row):
    return {
        "id": row["id"],
        "title": row["title"],
        "author_id": row["author_id"],
        "author": row["author"],
        "audio_url": row["audio_url"],
        "cover_url": row["cover_file"] if row["cover_file"].startswith("https://")
        else f"{PUBLIC_BASE}/media/{row['cover_file']}",
        "created_at": row["created_at"],
        "article": None if row["article_id"] is None else {
            "id": row["article_id"], "title": row["article_title"]
        },
        "likes": row["likes"],
        "dislikes": row["dislikes"],
        "comment_count": row["comment_count"],
    }


EPISODE_SELECT = """SELECT episodes.*,
    (SELECT COUNT(*) FROM reactions WHERE episode_id=episodes.id AND value='like') AS likes,
    (SELECT COUNT(*) FROM reactions WHERE episode_id=episodes.id AND value='dislike') AS dislikes,
    (SELECT COUNT(*) FROM comments WHERE episode_id=episodes.id) AS comment_count
    FROM episodes"""


def existing_episode(db, episode_id):
    row = db.execute(f"{EPISODE_SELECT} WHERE episodes.id=?", (episode_id,)).fetchone()
    if row is None:
        raise HTTPException(404, "Podcast not found.")
    return row


async def authenticate(authorization: str | None, require_admin: bool = False):
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(401, "Sign in to publish a podcast.")
    token = authorization[7:]
    if not token or len(token) > 4096:
        raise HTTPException(401, "Invalid session.")
    try:
        async with httpx.AsyncClient(timeout=10, follow_redirects=False) as client:
            response = await client.get(
                f"{NEWS_API}/mobile/capabilities",
                headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
            )
    except httpx.HTTPError:
        raise HTTPException(503, "Could not verify your session right now.")
    if response.status_code in (401, 403):
        raise HTTPException(401, "Sign in again to publish a podcast.")
    if response.status_code != 200:
        raise HTTPException(503, "Could not verify your session right now.")
    try:
        data = response.json()["data"]
        user_id = data["user_id"]
        if not isinstance(user_id, int) or user_id < 1:
            raise ValueError("Missing user ID")
        if require_admin and data.get("role") != "admin":
            raise HTTPException(403, "Only administrators can delete podcasts.")
        author = data.get("username") or data.get("display_name")
        if not isinstance(author, str) or not author.strip():
            author = "Community member"
        return user_id, author.strip()[:120], token
    except (KeyError, TypeError, ValueError):
        raise HTTPException(503, "Could not verify your session right now.")


async def related_article(article_id: int | None, token: str):
    if article_id is None:
        return None
    if article_id < 1:
        raise HTTPException(400, "Invalid article.")
    cursor = None
    seen = set()
    try:
        async with httpx.AsyncClient(timeout=10, follow_redirects=False) as client:
            for _ in range(100):
                response = await client.get(
                    f"{NEWS_API}/me/posts",
                    params={} if cursor is None else {"cursor": cursor},
                    headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
                )
                if response.status_code in (401, 403):
                    raise HTTPException(401, "Sign in again to publish a podcast.")
                if response.status_code != 200:
                    raise HTTPException(503, "Could not verify your article right now.")
                body = response.json()
                for post in body["data"]:
                    if post.get("id") == article_id and post.get("published") is True:
                        image = post.get("photo_link")
                        if isinstance(image, str) and image.startswith("/static/"):
                            image = NEWS_ORIGIN + image
                        if isinstance(image, str):
                            parsed = urlparse(image)
                            if parsed.scheme != "https" or not parsed.hostname or parsed.username:
                                image = None
                        else:
                            image = None
                        return str(post.get("title") or "Related article")[:200], image
                cursor = body.get("next_cursor")
                if cursor is None:
                    raise HTTPException(400, "Choose one of your published articles.")
                if cursor in seen:
                    break
                seen.add(cursor)
    except httpx.HTTPError:
        raise HTTPException(503, "Could not verify your article right now.")
    except (KeyError, TypeError, ValueError):
        raise HTTPException(503, "Could not verify your article right now.")
    raise HTTPException(503, "Could not verify your article right now.")


def valid_title(title):
    title = title.strip()
    if not title or len(title) > 120:
        raise HTTPException(400, "Enter a title up to 120 characters.")
    return title


def valid_audio_link(value):
    value = value.strip()
    parsed = urlparse(value)
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
        raise HTTPException(400, "Enter a direct HTTPS link to an MP3 file.")
    if not parsed.path.lower().endswith(".mp3") or len(value) > 2048:
        raise HTTPException(400, "Enter a direct HTTPS link to an MP3 file.")
    if parsed.hostname.lower() in ("youtube.com", "youtu.be", "youtube-nocookie.com") or any(
        parsed.hostname.lower().endswith("." + domain)
        for domain in ("youtube.com", "youtu.be", "youtube-nocookie.com")
    ):
        raise HTTPException(400, "YouTube links cannot play as audio-only podcasts.")
    try:
        address = ip_address(parsed.hostname)
    except ValueError:
        if parsed.hostname.lower() in ("localhost",) or parsed.hostname.lower().endswith(".local"):
            raise HTTPException(400, "Use a public MP3 link.")
    else:
        if not address.is_global:
            raise HTTPException(400, "Use a public MP3 link.")
    return value


async def save_upload(upload: UploadFile, kind: str):
    name = (upload.filename or "").lower()
    allowed = (".mp3",) if kind == "audio" else (".jpg", ".jpeg", ".png", ".webp")
    limit = MAX_AUDIO if kind == "audio" else MAX_COVER
    if not name.endswith(allowed):
        raise HTTPException(400, "Choose an MP3 audio file." if kind == "audio" else "Choose a JPG, PNG or WebP cover.")
    extension = Path(name).suffix
    key = f"{uuid.uuid4().hex}{extension}"
    media = DATA_DIR / "media"
    media.mkdir(parents=True, exist_ok=True)
    target = media / key
    size = 0
    try:
        with target.open("xb") as output:
            first = await upload.read(65536)
            if kind == "audio":
                valid = first.startswith(b"ID3") or (len(first) > 1 and first[0] == 0xff and first[1] & 0xe0 == 0xe0)
            else:
                valid = (first.startswith(b"\xff\xd8\xff") or
                         first.startswith(b"\x89PNG\r\n\x1a\n") or
                         (first.startswith(b"RIFF") and first[8:12] == b"WEBP"))
            if not valid:
                raise HTTPException(400, "The selected file format is invalid.")
            while first:
                size += len(first)
                if size > limit:
                    raise HTTPException(413, "The selected file is too large.")
                output.write(first)
                first = await upload.read(65536)
        if size == 0:
            raise HTTPException(400, "The selected file is empty.")
        return key
    except Exception:
        target.unlink(missing_ok=True)
        raise


def create_episode(title, user_id, author, audio_url, cover_file, article_id, article_title):
    with closing(db_connection()) as db:
        cursor = db.execute(
            "INSERT INTO episodes (title,author_id,author,audio_url,cover_file,created_at,article_id,article_title) VALUES (?,?,?,?,?,?,?,?)",
            (title, user_id, author, audio_url, cover_file,
             datetime.now(timezone.utc).isoformat(), article_id, article_title),
        )
        db.commit()
        row = existing_episode(db, cursor.lastrowid)
    return {"data": episode_json(row)}


@app.get("/episodes")
def list_episodes(page: int = 1):
    if page < 1 or page > 1000000:
        raise HTTPException(400, "Invalid page.")
    with closing(db_connection()) as db:
        rows = db.execute(
            f"{EPISODE_SELECT} ORDER BY episodes.id DESC LIMIT ? OFFSET ?",
            (PAGE_SIZE + 1, (page - 1) * PAGE_SIZE),
        ).fetchall()
    return {
        "data": [episode_json(row) for row in rows[:PAGE_SIZE]],
        "next_page": page + 1 if len(rows) > PAGE_SIZE else None,
    }


def local_media_file(source: str):
    name = source.removeprefix(f"{PUBLIC_BASE}/media/")
    if name == source and not source.startswith("https://"):
        name = source
    if re.fullmatch(r"[0-9a-f]{32}\.(mp3|jpg|jpeg|png|webp)", name):
        return name
    return None


@app.delete("/episodes/{episode_id}", status_code=204)
async def delete_episode(episode_id: int, authorization: str | None = Header(None)):
    await authenticate(authorization, require_admin=True)
    with closing(db_connection()) as db:
        db.execute("BEGIN IMMEDIATE")
        row = existing_episode(db, episode_id)
        files = (row["audio_url"], row["cover_file"])
        db.execute("DELETE FROM comments WHERE episode_id=?", (episode_id,))
        db.execute("DELETE FROM reactions WHERE episode_id=?", (episode_id,))
        db.execute("DELETE FROM episodes WHERE id=?", (episode_id,))
        db.commit()
        for source in files:
            file_name = local_media_file(source)
            if file_name and db.execute(
                "SELECT 1 FROM episodes WHERE audio_url=? OR cover_file=? LIMIT 1",
                (source, source),
            ).fetchone() is None:
                try:
                    (DATA_DIR / "media" / file_name).unlink(missing_ok=True)
                except OSError:
                    logging.getLogger(__name__).warning(
                        "Podcast %s was deleted, but media %s needs cleanup",
                        episode_id, file_name,
                    )


@app.get("/episodes/{episode_id}/comments")
def list_comments(episode_id: int, page: int = 1):
    if page < 1 or page > 1000000:
        raise HTTPException(400, "Invalid page.")
    with closing(db_connection()) as db:
        existing_episode(db, episode_id)
        rows = db.execute(
            "SELECT id,user_id AS author_id,author,body,created_at FROM comments WHERE episode_id=? "
            "ORDER BY id DESC LIMIT ? OFFSET ?",
            (episode_id, PAGE_SIZE + 1, (page - 1) * PAGE_SIZE),
        ).fetchall()
    return {"data": [dict(row) for row in rows[:PAGE_SIZE]],
            "next_page": page + 1 if len(rows) > PAGE_SIZE else None}


class ReactionInput(BaseModel):
    value: Literal["like", "dislike", "none"]


def reaction_summary(db, episode_id: int, user_id: int):
    episode = existing_episode(db, episode_id)
    own = db.execute("SELECT value FROM reactions WHERE episode_id=? AND user_id=?",
                     (episode_id, user_id)).fetchone()
    return {"likes": episode["likes"], "dislikes": episode["dislikes"],
            "my_reaction": own["value"] if own else None}


@app.get("/episodes/{episode_id}/reaction")
async def get_reaction(episode_id: int, authorization: str | None = Header(None)):
    user_id, _, _ = await authenticate(authorization)
    with closing(db_connection()) as db:
        return {"data": reaction_summary(db, episode_id, user_id)}


@app.put("/episodes/{episode_id}/reaction")
async def put_reaction(episode_id: int, body: ReactionInput,
                       authorization: str | None = Header(None)):
    user_id, _, _ = await authenticate(authorization)
    with closing(db_connection()) as db:
        existing_episode(db, episode_id)
        if body.value == "none":
            db.execute("DELETE FROM reactions WHERE episode_id=? AND user_id=?",
                       (episode_id, user_id))
        else:
            db.execute("INSERT INTO reactions (episode_id,user_id,value) VALUES (?,?,?) "
                       "ON CONFLICT(episode_id,user_id) DO UPDATE SET value=excluded.value",
                       (episode_id, user_id, body.value))
        db.commit()
        return {"data": reaction_summary(db, episode_id, user_id)}


class CommentInput(BaseModel):
    body: str


@app.post("/episodes/{episode_id}/comments", status_code=201)
async def add_comment(episode_id: int, body: CommentInput,
                      authorization: str | None = Header(None)):
    text = body.body.strip()
    if not text or len(text) > 1000:
        raise HTTPException(400, "Write a comment up to 1000 characters.")
    user_id, author, _ = await authenticate(authorization)
    with closing(db_connection()) as db:
        existing_episode(db, episode_id)
        cursor = db.execute(
            "INSERT INTO comments (episode_id,user_id,author,body,created_at) "
            "VALUES (?,?,?,?,?)",
            (episode_id, user_id, author, text, datetime.now(timezone.utc).isoformat()),
        )
        db.commit()
        row = db.execute("SELECT id,user_id AS author_id,author,body,created_at FROM comments WHERE id=?",
                         (cursor.lastrowid,)).fetchone()
        return {"data": dict(row)}


@app.post("/episodes", status_code=201)
async def upload_episode(
    title: str = Form(...),
    audio: UploadFile = File(...),
    cover: UploadFile | None = File(None),
    article_id: int | None = Form(None),
    authorization: str | None = Header(None),
):
    title = valid_title(title)
    user_id, author, token = await authenticate(authorization)
    article = await related_article(article_id, token)
    article_title = article[0] if article else None
    article_cover = article[1] if article else None
    if not article_cover and cover is None:
        raise HTTPException(400, "Choose a cover image for this podcast.")
    audio_file = await save_upload(audio, "audio")
    try:
        cover_file = article_cover or await save_upload(cover, "cover")
        try:
            return create_episode(title, user_id, author,
                                  f"{PUBLIC_BASE}/media/{audio_file}", cover_file,
                                  article_id, article_title)
        except Exception:
            if not article_cover:
                (DATA_DIR / "media" / cover_file).unlink(missing_ok=True)
            raise
    except Exception:
        (DATA_DIR / "media" / audio_file).unlink(missing_ok=True)
        raise


@app.post("/episodes/links", status_code=201)
async def link_episode(
    title: str = Form(...),
    audio_url: str = Form(...),
    cover: UploadFile | None = File(None),
    article_id: int | None = Form(None),
    authorization: str | None = Header(None),
):
    title = valid_title(title)
    audio_url = valid_audio_link(audio_url)
    user_id, author, token = await authenticate(authorization)
    article = await related_article(article_id, token)
    article_title = article[0] if article else None
    article_cover = article[1] if article else None
    if not article_cover and cover is None:
        raise HTTPException(400, "Choose a cover image for this podcast.")
    cover_file = article_cover or await save_upload(cover, "cover")
    try:
        return create_episode(title, user_id, author, audio_url, cover_file,
                              article_id, article_title)
    except Exception:
        if not article_cover:
            (DATA_DIR / "media" / cover_file).unlink(missing_ok=True)
        raise


@app.get("/media/{file_name}")
def media(file_name: str):
    if not re.fullmatch(r"[0-9a-f]{32}\.(mp3|jpg|jpeg|png|webp)", file_name):
        raise HTTPException(404)
    target = DATA_DIR / "media" / file_name
    if not target.is_file():
        raise HTTPException(404)
    suffix = target.suffix.lower()
    mime = {".mp3": "audio/mpeg", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
            ".png": "image/png", ".webp": "image/webp"}.get(suffix)
    if mime is None:
        raise HTTPException(404)
    return FileResponse(target, media_type=mime)


def promotion_ready():
    return (STRIPE_SECRET_KEY.startswith(("sk_live_", "sk_test_"))
            and STRIPE_WEBHOOK_SECRET.startswith("whsec_")
            and PROMOTION_PRICE_CENTS > 0 and PROMOTION_DAYS > 0
            and re.fullmatch(r"[a-z]{3}", PROMOTION_CURRENCY) is not None)


def stripe_mode():
    return "live" if STRIPE_SECRET_KEY.startswith("sk_live_") else "test"


@app.get("/promotions/pricing")
def promotion_pricing():
    return {"data": {"amount_cents": PROMOTION_PRICE_CENTS,
                     "currency": PROMOTION_CURRENCY, "days": PROMOTION_DAYS,
                     "available": promotion_ready(), "review_enabled": promotion_ready()}}


class PromotionCheckoutInput(BaseModel):
    article_id: int
    operation_id: str


async def public_article(article_id: int):
    try:
        async with httpx.AsyncClient(timeout=10, follow_redirects=False) as client:
            response = await client.get(f"{NEWS_API}/posts/{article_id}",
                                        headers={"Accept": "application/json"})
    except httpx.HTTPError:
        raise HTTPException(503, "Could not verify the published article.")
    if response.status_code != 200:
        raise HTTPException(409, "The article is not publicly available.")
    try:
        article = response.json()["data"]
        if article["id"] != article_id or article.get("published") is not True:
            raise ValueError("Article is not published")
        return article
    except (KeyError, TypeError, ValueError):
        raise HTTPException(409, "The article is not publicly available.")


def promotion_json(row):
    return {"id": row["id"], "version": row["version"],
            "status": row["status"], "payment_status": row["payment_status"],
            "paid_at": row["paid_at"], "created_at": row["created_at"],
            "starts_at": row["starts_at"], "ends_at": row["ends_at"],
            "amount_cents": row["amount_cents"], "currency": row["currency"],
            "article": {"id": row["article_id"], "title": row["article_title"],
                        "photo_link": row["article_image"]},
            "user": {"id": row["buyer_id"], "username": row["buyer_username"]}}


def stripe_checkout_failure(response: httpx.Response) -> HTTPException:
    """Keep Stripe's diagnostic identifiers without exposing credentials to buyers."""
    try:
        error = response.json().get("error", {})
        if not isinstance(error, dict):
            error = {}
    except (ValueError, AttributeError):
        error = {}
    code = error.get("code")
    if not isinstance(code, str) or not re.fullmatch(r"[a-z0-9_]{1,80}", code):
        code = "unknown"
    parameter = error.get("param")
    if (not isinstance(parameter, str)
            or not re.fullmatch(r"[A-Za-z0-9_\[\].]{1,120}", parameter)):
        parameter = None
    request_id = response.headers.get("Request-Id", "")
    if not re.fullmatch(r"req_[A-Za-z0-9]{1,100}", request_id):
        request_id = None
    stripe_message = error.get("message") if response.status_code != 401 else None
    logging.getLogger(__name__).error(
        "Stripe Checkout rejected: status=%s code=%s param=%s request_id=%s message=%s",
        response.status_code, code, parameter, request_id,
        stripe_message[:500] if isinstance(stripe_message, str) else None,
    )
    if response.status_code == 401:
        reason = "Stripe rejected the server API key. Ask an administrator to check it."
    elif response.status_code == 403:
        reason = "Stripe denied Checkout access for this account. Ask an administrator to check its permissions."
    elif response.status_code == 409 or code == "idempotency_error":
        reason = "This Checkout attempt conflicts with a previous request. Start a new checkout."
    elif response.status_code == 400:
        reason = f"Stripe rejected the Checkout configuration (code: {code}"
        if parameter:
            reason += f", parameter: {parameter}"
        reason += "). Ask an administrator to check it."
    else:
        reason = f"Stripe could not start Checkout (HTTP {response.status_code}, code: {code}). Retry later."
    if request_id:
        reason += f" Stripe request: {request_id}."
    return HTTPException(503, reason)


@app.post("/promotions/requests", status_code=201)
async def request_promotion(body: PromotionCheckoutInput,
                            authorization: str | None = Header(None)):
    buyer_id, buyer_name, token = await authenticate(authorization)
    if body.article_id < 1 or not re.fullmatch(r"[0-9a-f]{32}", body.operation_id):
        raise HTTPException(400, "Invalid promotion request.")
    owned = await related_article(body.article_id, token)
    article = await public_article(body.article_id)
    if not owned or (article.get("author") or {}).get("id") != buyer_id:
        raise HTTPException(403, "Choose your own published article.")
    with closing(db_connection()) as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT * FROM promotions WHERE buyer_id=? AND operation_id=?",
                         (buyer_id, body.operation_id)).fetchone()
        if row and row["article_id"] != body.article_id:
            raise HTTPException(409, "Request belongs to another article.")
        if row is None:
            row = db.execute("SELECT * FROM promotions WHERE buyer_id=? AND article_id=? "
                             "AND (status='pending' OR (status='approved' AND ends_at>?)) "
                             "ORDER BY id DESC LIMIT 1",
                             (buyer_id, body.article_id, datetime.now(timezone.utc).isoformat())).fetchone()
        if row is None:
            cursor = db.execute("""INSERT INTO promotions
                (buyer_id,buyer_username,article_id,article_title,article_image,
                 operation_id,amount_cents,currency,created_at,status,payment_status)
                VALUES (?,?,?,?,?,?,?,?,?,'pending','unverified')""",
                (buyer_id,buyer_name,body.article_id,owned[0],owned[1],body.operation_id,
                 PROMOTION_PRICE_CENTS,PROMOTION_CURRENCY,datetime.now(timezone.utc).isoformat()))
            row = db.execute("SELECT * FROM promotions WHERE id=?", (cursor.lastrowid,)).fetchone()
        db.commit()
    return {"data": promotion_json(row)}


@app.post("/promotions/checkout", status_code=201)
async def promotion_checkout(body: PromotionCheckoutInput,
                             authorization: str | None = Header(None)):
    if not promotion_ready():
        raise HTTPException(503, "Promotion payments are not configured yet.")
    if body.article_id < 1 or not re.fullmatch(r"[0-9a-f]{32}", body.operation_id):
        raise HTTPException(400, "Choose a published article and a new checkout ID.")
    buyer_id, buyer_name, token = await authenticate(authorization)
    owned = await related_article(body.article_id, token)
    if owned is None:
        raise HTTPException(400, "Choose one of your published articles.")
    article = await public_article(body.article_id)
    public_author = article.get("author")
    if not isinstance(public_author, dict) or public_author.get("id") != buyer_id:
        raise HTTPException(409, "The article author does not match your account.")
    public_name = public_author.get("username")
    if isinstance(public_name, str) and public_name.strip():
        buyer_name = public_name.strip()[:120]
    title = str(article.get("title") or owned[0])[:200]
    image = article.get("photo_link")
    if not isinstance(image, str):
        image = None
    with closing(db_connection()) as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT * FROM promotions WHERE buyer_id=? AND operation_id=?",
                         (buyer_id, body.operation_id)).fetchone()
        if row is not None:
            if row["article_id"] != body.article_id:
                raise HTTPException(409, "This checkout ID belongs to another article.")
            if row["payment_status"] == "paid" or row["status"] == "failed":
                raise HTTPException(409, "This checkout has finished. Start a new one.")
            if (row["checkout_url"] and isinstance(row["stripe_session_id"], str)
                    and row["stripe_session_id"].startswith(f"cs_{stripe_mode()}_")):
                db.commit()
                return {"data": {"checkout_url": row["checkout_url"],
                                 "promotion_id": row["id"]}}
            promotion_id = row["id"]
        else:
            cursor = db.execute("""INSERT INTO promotions
                (buyer_id,buyer_username,article_id,article_title,article_image,
                 operation_id,amount_cents,currency,created_at)
                VALUES (?,?,?,?,?,?,?,?,?)""",
                (buyer_id, buyer_name, body.article_id, title, image,
                 body.operation_id, PROMOTION_PRICE_CENTS, PROMOTION_CURRENCY,
                 datetime.now(timezone.utc).isoformat()))
            promotion_id = cursor.lastrowid
        db.commit()

    form = {
        "mode": "payment",
        "payment_method_types[0]": "card",
        "success_url": f"{PUBLIC_BASE}/promotions/return?result=success",
        "cancel_url": f"{PUBLIC_BASE}/promotions/return?result=cancel",
        "client_reference_id": str(promotion_id),
        "line_items[0][price_data][currency]": PROMOTION_CURRENCY,
        "line_items[0][price_data][unit_amount]": str(PROMOTION_PRICE_CENTS),
        "line_items[0][price_data][product_data][name]": f"Article promotion: {title}"[:250],
        "line_items[0][quantity]": "1",
        "metadata[promotion_id]": str(promotion_id),
        "metadata[buyer_id]": str(buyer_id),
        "metadata[article_id]": str(body.article_id),
    }
    try:
        async with httpx.AsyncClient(timeout=20, follow_redirects=False) as client:
            stripe_response = await client.post(
                "https://api.stripe.com/v1/checkout/sessions", data=form,
                headers={"Authorization": f"Bearer {STRIPE_SECRET_KEY}",
                         "Idempotency-Key": f"people-voice-promotion-{promotion_id}"})
    except httpx.HTTPError as error:
        error_type = type(error).__name__
        logging.getLogger(__name__).error(
            "Stripe Checkout transport failed: type=%s promotion_id=%s",
            error_type, promotion_id,
        )
        raise HTTPException(
            503, f"Stripe Checkout connection failed ({error_type}). Ask an administrator to check the server.",
        )
    if stripe_response.status_code != 200:
        raise stripe_checkout_failure(stripe_response)
    try:
        session = stripe_response.json()
        session_id = session["id"]
        checkout_url = session["url"]
        parsed = urlparse(checkout_url)
        if (not isinstance(session_id, str)
                or not re.fullmatch(r"cs_(test|live)_[A-Za-z0-9]+", session_id)
                or parsed.scheme != "https" or parsed.hostname != "checkout.stripe.com"
                or not isinstance(checkout_url, str)):
            raise ValueError("Invalid Stripe Checkout session")
    except (KeyError, TypeError, ValueError):
        raise HTTPException(503, "Stripe returned an invalid Checkout session.")
    with closing(db_connection()) as db:
        db.execute("UPDATE promotions SET stripe_session_id=?,checkout_url=? WHERE id=?",
                   (session_id, checkout_url, promotion_id))
        db.commit()
    return {"data": {"checkout_url": checkout_url,
                     "promotion_id": promotion_id}}


@app.get("/promotions/return", response_class=HTMLResponse)
def promotion_return(result: str = "success"):
    message = ("Your payment is being confirmed. Return to The People Voice "
               "to see its review status." if result == "success" else
               "Checkout was canceled. You can return to The People Voice.")
    return f"<!doctype html><html lang='en'><meta name='viewport' content='width=device-width,initial-scale=1'><title>The People Voice</title><body><h1>The People Voice</h1><p>{message}</p></body></html>"


def verified_stripe_event(payload: bytes, signature: str | None):
    if not promotion_ready() or not signature or len(payload) > 256 * 1024:
        raise HTTPException(400, "Invalid Stripe webhook.")
    parts = [tuple(piece.strip().split("=", 1)) for piece in signature.split(",")
             if "=" in piece]
    try:
        timestamp = int(next(value for key, value in parts if key == "t"))
        supplied = [value for key, value in parts if key == "v1"]
        if not supplied:
            raise ValueError("Missing signature")
    except (StopIteration, ValueError):
        raise HTTPException(400, "Invalid Stripe webhook signature.")
    if abs(time.time() - timestamp) > 300:
        raise HTTPException(400, "Expired Stripe webhook signature.")
    expected = hmac.new(STRIPE_WEBHOOK_SECRET.encode(),
                        str(timestamp).encode() + b"." + payload,
                        hashlib.sha256).hexdigest()
    if not any(hmac.compare_digest(value, expected) for value in supplied):
        raise HTTPException(400, "Invalid Stripe webhook signature.")
    try:
        event = json.loads(payload)
        if not isinstance(event["id"], str) or not isinstance(event["data"]["object"], dict):
            raise ValueError("Invalid event")
        return event
    except (KeyError, TypeError, ValueError):
        raise HTTPException(400, "Invalid Stripe webhook event.")


@app.post("/promotions/stripe/webhook")
async def promotion_stripe_webhook(request: Request):
    event = verified_stripe_event(await request.body(),
                                  request.headers.get("stripe-signature"))
    kind = event.get("type")
    if kind not in ("checkout.session.completed",
                    "checkout.session.async_payment_succeeded",
                    "checkout.session.async_payment_failed", "checkout.session.expired"):
        return {"received": True}
    session = event["data"]["object"]
    metadata = session.get("metadata") or {}
    try:
        promotion_id = int(metadata["promotion_id"])
        buyer_id = int(metadata["buyer_id"])
        article_id = int(metadata["article_id"])
    except (KeyError, TypeError, ValueError):
        raise HTTPException(400, "Stripe event is missing promotion metadata.")
    with closing(db_connection()) as db:
        db.execute("BEGIN IMMEDIATE")
        if db.execute("SELECT 1 FROM promotion_events WHERE event_id=?",
                      (event["id"],)).fetchone():
            db.commit()
            return {"received": True}
        row = db.execute("SELECT * FROM promotions WHERE id=?",
                         (promotion_id,)).fetchone()
        if (row is None or row["buyer_id"] != buyer_id
                or row["article_id"] != article_id
                or row["stripe_session_id"] not in (None, session.get("id"))
                or session.get("mode") != "payment"
                or session.get("amount_total") != row["amount_cents"]
                or session.get("currency") != row["currency"]
                or bool(event.get("livemode")) != STRIPE_SECRET_KEY.startswith("sk_live_")):
            raise HTTPException(400, "Stripe event does not match the checkout.")
        if kind in ("checkout.session.completed",
                    "checkout.session.async_payment_succeeded") and session.get("payment_status") == "paid":
            db.execute("""UPDATE promotions SET stripe_session_id=?,payment_status='paid',
                status=CASE WHEN status='checkout' THEN 'pending' ELSE status END,
                paid_at=COALESCE(paid_at,?),version=version+1 WHERE id=? AND payment_status!='paid'""",
                (session["id"], datetime.now(timezone.utc).isoformat(), promotion_id))
        elif kind in ("checkout.session.async_payment_failed", "checkout.session.expired"):
            db.execute("UPDATE promotions SET status='failed',version=version+1 "
                       "WHERE id=? AND payment_status!='paid' AND status='checkout'",
                       (promotion_id,))
        db.execute("INSERT INTO promotion_events (event_id,promotion_id,processed_at) VALUES (?,?,?)",
                   (event["id"], promotion_id, datetime.now(timezone.utc).isoformat()))
        db.commit()
    return {"received": True}


@app.get("/promotions/admin/pending")
async def pending_promotions(authorization: str | None = Header(None)):
    await authenticate(authorization, require_admin=True)
    with closing(db_connection()) as db:
        rows = db.execute("SELECT * FROM promotions WHERE status='pending' "
                          "ORDER BY created_at DESC,id DESC").fetchall()
    return {"data": [promotion_json(row) for row in rows]}


@app.get("/promotions/admin/notifications")
async def promotion_notifications(authorization: str | None = Header(None)):
    await authenticate(authorization, require_admin=True)
    with closing(db_connection()) as db:
        rows = db.execute("SELECT * FROM promotions WHERE status='pending' "
                          "ORDER BY created_at DESC,id DESC").fetchall()
    return {"data": [{"id": f"promotion:{row['id']}",
                      "kind": "promotion_review",
                      "promotion_id": row["id"],
                      "article_id": row["article_id"],
                      "title": "Promotion request under review",
                      "message": f"{row['buyer_username']} wants to promote “{row['article_title']}”. Review the article and verify payment in Stripe.",
                      "created": row["created_at"], "read": False}
                     for row in rows]}


class PromotionDecisionInput(BaseModel):
    payment_verified: bool = False
    decision: Literal["approve", "reject"]
    version: int
    reason: str | None = None


class PromotionRemovalInput(BaseModel):
    version: int


@app.post("/promotions/admin/{promotion_id}/decision")
async def decide_promotion(promotion_id: int, body: PromotionDecisionInput,
                           authorization: str | None = Header(None)):
    admin_id, _, _ = await authenticate(authorization, require_admin=True)
    if body.decision == "reject" and not (body.reason or "").strip():
        raise HTTPException(400, "Enter a reason for rejecting the paid request.")
    if body.decision == "approve":
        with closing(db_connection()) as db:
            row = db.execute("SELECT article_id FROM promotions WHERE id=?",
                             (promotion_id,)).fetchone()
        if row is None:
            raise HTTPException(404, "Promotion not found.")
        await public_article(row["article_id"])
    now = datetime.now(timezone.utc)
    with closing(db_connection()) as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT * FROM promotions WHERE id=?",
                         (promotion_id,)).fetchone()
        if row is None:
            raise HTTPException(404, "Promotion not found.")
        if (row["status"] != "pending" or row["version"] != body.version):
            raise HTTPException(409, "This paid request changed. Refresh before deciding.")
        if body.decision == "approve" and row["payment_status"] != "paid":
            if not body.payment_verified:
                raise HTTPException(409, "Verify receipt of payment in Stripe before approving.")
            db.execute("UPDATE promotions SET payment_status='paid',paid_at=? WHERE id=?",
                       (now.isoformat(),promotion_id))
        status = "approved" if body.decision == "approve" else "rejected"
        db.execute("""UPDATE promotions SET status=?,decided_at=?,decided_by=?,
            decision_reason=?,starts_at=?,ends_at=?,version=version+1 WHERE id=?""",
            (status, now.isoformat(), admin_id,
             (body.reason or "").strip()[:500] or None,
             now.isoformat() if status == "approved" else None,
             (now + timedelta(days=PROMOTION_DAYS)).isoformat()
             if status == "approved" else None, promotion_id))
        result = db.execute("SELECT * FROM promotions WHERE id=?",
                            (promotion_id,)).fetchone()
        db.commit()
    return {"data": promotion_json(result)}


@app.get("/promotions/admin/active")
async def active_promotions(authorization: str | None = Header(None)):
    await authenticate(authorization, require_admin=True)
    now = datetime.now(timezone.utc).isoformat()
    with closing(db_connection()) as db:
        rows = db.execute(
            "SELECT * FROM promotions WHERE status='approved' "
            "AND payment_status='paid' AND ends_at>? "
            "ORDER BY starts_at DESC,id DESC",
            (now,),
        ).fetchall()
    return {"data": [promotion_json(row) for row in rows]}


@app.post("/promotions/admin/{promotion_id}/remove")
async def remove_promotion(
    promotion_id: int,
    body: PromotionRemovalInput,
    authorization: str | None = Header(None),
):
    admin_id, _, _ = await authenticate(authorization, require_admin=True)
    now = datetime.now(timezone.utc)
    with closing(db_connection()) as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute(
            "SELECT * FROM promotions WHERE id=?", (promotion_id,)
        ).fetchone()
        if row is None:
            raise HTTPException(404, "Promotion not found.")
        if row["status"] != "approved" or row["version"] != body.version:
            raise HTTPException(
                409, "This promotion changed. Refresh before removing it."
            )
        db.execute(
            """UPDATE promotions SET status='removed',decided_at=?,
                decided_by=?,decision_reason=?,version=version+1 WHERE id=?""",
            (
                now.isoformat(),
                admin_id,
                "Removed from the advertising session by an administrator.",
                promotion_id,
            ),
        )
        result = db.execute(
            "SELECT * FROM promotions WHERE id=?", (promotion_id,)
        ).fetchone()
        db.commit()
    return {"data": promotion_json(result)}


@app.get("/promotions/featured")
def app_promoted_articles():
    now = datetime.now(timezone.utc).isoformat()
    with closing(db_connection()) as db:
        rows = db.execute("""SELECT * FROM promotions WHERE status='approved'
            AND payment_status='paid' AND ends_at>? ORDER BY starts_at DESC,id DESC""",
            (now,)).fetchall()
    seen = set()
    posts = []
    for row in rows:
        if row["article_id"] in seen:
            continue
        seen.add(row["article_id"])
        posts.append({"id": row["article_id"], "title": row["article_title"],
                      "photo_link": row["article_image"],
                      "author": {"id": row["buyer_id"],
                                 "username": row["buyer_username"]},
                      "created": row["starts_at"], "is_sponsored": True})
    return {"data": posts}


@app.get("/promotions/mine")
async def my_promotions(authorization: str | None = Header(None)):
    buyer_id, _, _ = await authenticate(authorization)
    with closing(db_connection()) as db:
        rows = db.execute("SELECT * FROM promotions WHERE buyer_id=? "
                          "ORDER BY created_at DESC,id DESC LIMIT 200",
                          (buyer_id,)).fetchall()
    return {"data": [{**promotion_json(row), "operation_id": row["operation_id"]}
                     for row in rows]}
