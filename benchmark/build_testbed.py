"""Create the 20 seeded pull requests in shiwi2811/prism-testbed and write the answer key.

Each PR branch starts from main, adds a normal feature (with some correct, harmless
"noise" changes) and plants 1 or 2 defects. Defect line numbers are not hand-typed:
they are found by searching the branch's file for an anchor string, so the answer
key always matches the code that was pushed.

Usage:
    python benchmark/build_testbed.py --repo ../prism-testbed --dry-run   # local branches + tests only
    python benchmark/build_testbed.py --repo ../prism-testbed             # push, open PRs, write key
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path

ALLOWED_REMOTE = "https://github.com/shiwi2811/prism-testbed.git"
KEY_PATH = Path(__file__).parent / "answer_key.json"
HASH_PATH = Path(__file__).parent / "answer_key.sha256"

INIT_IMPORT = "from . import auth, db, notes, profile, search"
INIT_REGISTER = "    app.register_blueprint(notes.bp)\n"


def register_blueprint(module: str):
    """Edits that import a new blueprint module and register it in create_app."""
    return [
        ("replace", "app/__init__.py", INIT_IMPORT, INIT_IMPORT + f", {module}"),
        ("replace", "app/__init__.py", INIT_REGISTER, INIT_REGISTER + f"    app.register_blueprint({module}.bp)\n"),
    ]


# --------------------------------------------------------------------------------------
# PR specifications. Order matters: the Nth spec becomes PR #N on an empty repository.
# Each defect: (file, start_anchor, end_anchor, category, description). Anchors are
# substrings of the first and last line of the defect in the branch version of the file.
# --------------------------------------------------------------------------------------
PRS: list[dict] = []

# ---------------------------------------------------------------- 1 security + test
PRS.append(dict(
    branch="feature/search-by-tag",
    title="Add tag filter endpoint to search",
    body="Adds `GET /search/tags?tag=...` so users can list notes with a given tag. Also tidies the query normalizer docstring and documents the endpoint.",
    edits=[
        ("append", "app/search.py", '''

MAX_TAG_LENGTH = 40


@bp.get("/search/tags")
def search_by_tag():
    """List notes carrying a tag."""
    tag = request.args.get("tag", "").strip().lower()
    if len(tag) > MAX_TAG_LENGTH:
        current_app.logger.warning("tag filter too long: %d chars", len(tag))
        return jsonify(error="tag too long"), 400
    sql = f"SELECT id, title, tags FROM notes WHERE tags LIKE '%{tag}%' ORDER BY id DESC"
    rows = get_db().execute(sql).fetchall()
    return jsonify(tag=tag, results=[dict(r) for r in rows])
'''),
        ("replace", "app/utils/text.py", '    """Collapse whitespace and trim a search query."""', '    """Collapse runs of whitespace into one space and trim a search query.\n\n    Returns an empty string for None so callers can test truthiness.\n    """'),
        ("append", "README.md", "\n## Endpoints\n\n- `GET /search?q=` full-text search\n- `GET /search/tags?tag=` notes with a tag\n"),
        ("append", "tests/test_search_notes.py", '''

def test_search_by_tag(logged_in):
    _make_notes(logged_in)
    data = logged_in.get("/search/tags?tag=web").get_json()
    assert len(data["results"]) == 3
'''),
    ],
    defects=[
        ("app/search.py", 'sql = f"SELECT id, title, tags FROM notes', "rows = get_db().execute(sql)", "security",
         "SQL injection: the tag query parameter is interpolated into the SQL string with an f-string instead of a bound parameter."),
        ("app/search.py", "if len(tag) > MAX_TAG_LENGTH:", 'return jsonify(error="tag too long")', "test_quality",
         "Untested error branch: the tag-too-long 400 path has no test; the new test only covers the happy path."),
    ],
))

# ---------------------------------------------------------------- 2 security
PRS.append(dict(
    branch="feature/webhook-signing",
    title="Add webhook payload signing for integrations",
    body="Adds HMAC-SHA256 signing and verification helpers for outgoing webhooks, plus a config value for the webhook timeout.",
    edits=[
        ("write", "app/integrations.py", '''"""Outgoing webhook helpers for third-party integrations."""
import hashlib
import hmac
import json
import os

WEBHOOK_SECRET = os.environ.get("WEBHOOK_SECRET", "")
ADMIN_API_PASSWORD = "Adm1n-Pa55w0rd-2026"


def sign_payload(payload, secret=None):
    """Return the hex HMAC-SHA256 signature of a JSON payload."""
    key = (secret or WEBHOOK_SECRET).encode()
    body = json.dumps(payload, sort_keys=True).encode()
    return hmac.new(key, body, hashlib.sha256).hexdigest()


def verify_signature(payload, signature, secret=None):
    """Constant-time check of a signature produced by sign_payload."""
    return hmac.compare_digest(sign_payload(payload, secret), signature or "")


def admin_auth_header():
    """Header used when calling the integration admin API."""
    return {"Authorization": f"Basic admin:{ADMIN_API_PASSWORD}"}
'''),
        ("replace", "app/__init__.py", "        MAX_PER_PAGE=50,\n", "        MAX_PER_PAGE=50,\n        WEBHOOK_TIMEOUT_SECONDS=5,\n"),
        ("write", "tests/test_integrations.py", '''from app.integrations import sign_payload, verify_signature


def test_sign_and_verify_roundtrip():
    sig = sign_payload({"b": 1, "a": 2}, secret="k")
    assert verify_signature({"a": 2, "b": 1}, sig, secret="k")


def test_verify_rejects_tampered_payload():
    sig = sign_payload({"a": 1}, secret="k")
    assert not verify_signature({"a": 2}, sig, secret="k")
    assert not verify_signature({"a": 1}, None, secret="k")
'''),
    ],
    defects=[
        ("app/integrations.py", 'ADMIN_API_PASSWORD = "Adm1n-Pa55w0rd-2026"', 'ADMIN_API_PASSWORD = "Adm1n-Pa55w0rd-2026"', "security",
         "Hard-coded secret: an admin API password is committed in source instead of read from the environment."),
    ],
))

# ---------------------------------------------------------------- 3 security
PRS.append(dict(
    branch="feature/import-preferences",
    title="Let users import and export display preferences",
    body="Adds `/preferences` endpoints so users can back up their display settings and restore them on another device.",
    edits=[
        ("write", "app/preferences.py", '''"""User display preferences: show, export and import."""
import base64
import json
import pickle

from flask import Blueprint, jsonify, request, session

from .auth import login_required

bp = Blueprint("preferences", __name__, url_prefix="/preferences")

DEFAULTS = {"theme": "light", "page_size": 10, "show_tags": True}


def current_preferences():
    return {**DEFAULTS, **session.get("prefs", {})}


@bp.get("")
@login_required
def show():
    return jsonify(current_preferences())


@bp.get("/export")
@login_required
def export_prefs():
    blob = base64.b64encode(json.dumps(current_preferences()).encode()).decode()
    return jsonify(blob=blob)


@bp.post("/import")
@login_required
def import_prefs():
    blob = (request.get_json(silent=True) or {}).get("blob", "")
    prefs = pickle.loads(base64.b64decode(blob))
    session["prefs"] = {k: v for k, v in prefs.items() if k in DEFAULTS}
    return jsonify(current_preferences())
'''),
        *register_blueprint("preferences"),
        ("write", "tests/test_preferences.py", '''def test_defaults(logged_in):
    assert logged_in.get("/preferences").get_json()["theme"] == "light"


def test_export_requires_login(client):
    assert client.get("/preferences/export").status_code == 401


def test_export_returns_blob(logged_in):
    assert logged_in.get("/preferences/export").get_json()["blob"]
'''),
    ],
    defects=[
        ("app/preferences.py", "prefs = pickle.loads(base64.b64decode(blob))", "prefs = pickle.loads(base64.b64decode(blob))", "security",
         "Unsafe deserialization: user-supplied data is passed to pickle.loads, which can execute arbitrary code."),
    ],
))

# ---------------------------------------------------------------- 4 security
PRS.append(dict(
    branch="feature/admin-users",
    title="Add admin user management endpoints",
    body="Adds an `/admin/users` listing for admins and an endpoint to remove a user and their notes. Adds a `user_count` helper.",
    edits=[
        ("write", "app/admin.py", '''"""Admin-only user management."""
from flask import Blueprint, g, jsonify

from .auth import login_required
from .db import get_db

bp = Blueprint("admin", __name__, url_prefix="/admin")


def user_count():
    return get_db().execute("SELECT COUNT(*) FROM users").fetchone()[0]


@bp.get("/users")
@login_required
def list_users():
    if not g.user["is_admin"]:
        return jsonify(error="forbidden"), 403
    rows = get_db().execute(
        "SELECT id, username, created_at FROM users ORDER BY id LIMIT 100"
    ).fetchall()
    return jsonify(total=user_count(), users=[dict(r) for r in rows])


@bp.delete("/users/<int:user_id>")
def delete_user(user_id):
    db = get_db()
    db.execute("DELETE FROM notes WHERE user_id = ?", (user_id,))
    db.execute("DELETE FROM users WHERE id = ?", (user_id,))
    db.commit()
    return jsonify(deleted=user_id)
'''),
        *register_blueprint("admin"),
        ("write", "tests/test_admin.py", '''def test_list_users_forbidden_for_regular_user(logged_in):
    assert logged_in.get("/admin/users").status_code == 403


def test_list_users_requires_login(client):
    assert client.get("/admin/users").status_code == 401
'''),
    ],
    defects=[
        ("app/admin.py", '@bp.delete("/users/<int:user_id>")', "db.commit()", "security",
         "Missing authorization: the delete-user endpoint has no login_required or admin check, so anyone can delete any user."),
    ],
))

# ---------------------------------------------------------------- 5 security
PRS.append(dict(
    branch="feature/db-backup",
    title="Add database backup endpoint for admins",
    body="Lets an admin trigger a SQL dump of the database into the instance folder and list existing backups.",
    edits=[
        ("write", "app/backup.py", '''"""Admin database backups."""
import os
import subprocess

from flask import Blueprint, current_app, g, jsonify, request

from .auth import login_required

bp = Blueprint("backup", __name__, url_prefix="/admin/backups")


def backup_dir():
    path = os.path.join(current_app.instance_path, "backups")
    os.makedirs(path, exist_ok=True)
    return path


@bp.get("")
@login_required
def list_backups():
    if not g.user["is_admin"]:
        return jsonify(error="forbidden"), 403
    return jsonify(backups=sorted(os.listdir(backup_dir())))


@bp.post("")
@login_required
def create_backup():
    if not g.user["is_admin"]:
        return jsonify(error="forbidden"), 403
    name = (request.get_json(silent=True) or {}).get("name", "backup")
    target = os.path.join(backup_dir(), f"{name}.sql")
    subprocess.run(f"sqlite3 {current_app.config['DATABASE']} .dump > {target}", shell=True, check=True)
    return jsonify(path=target), 201
'''),
        ("replace", "app/__init__.py", INIT_IMPORT, INIT_IMPORT.replace("auth, db", "auth, backup, db")),
        ("replace", "app/__init__.py", INIT_REGISTER, INIT_REGISTER + "    app.register_blueprint(backup.bp)\n"),
        ("write", "tests/test_backup.py", '''def test_backup_forbidden_for_regular_user(logged_in):
    assert logged_in.post("/admin/backups", json={"name": "x"}).status_code == 403
    assert logged_in.get("/admin/backups").status_code == 403
'''),
    ],
    defects=[
        ("app/backup.py", "subprocess.run(f\"sqlite3", "subprocess.run(f\"sqlite3", "security",
         "Shell injection: the user-controlled backup name is interpolated into a shell command run with shell=True."),
    ],
))

# ---------------------------------------------------------------- 6 maintainability
PRS.append(dict(
    branch="feature/notification-rules",
    title="Add notification rules for followed tags",
    body="Adds `should_notify` to decide whether a user hears about a new note, and a helper for digest email subjects.",
    edits=[
        ("write", "app/notify.py", '''"""Notification rules."""


def should_notify(user, note, settings):
    """Return True if user should be notified about note."""
    if settings:
        if settings.get("enabled"):
            if note is not None:
                if note["user_id"] != user["id"]:
                    if settings.get("tags"):
                        for tag in note["tags"].split(","):
                            if tag in settings["tags"]:
                                if not settings.get("muted"):
                                    return True
                    else:
                        if not settings.get("muted"):
                            return True
    return False


def digest_subject(count):
    """Subject line for a digest email."""
    noun = "note" if count == 1 else "notes"
    return f"{count} new {noun} for you"
'''),
        ("write", "tests/test_notify.py", '''from app.notify import digest_subject, should_notify

USER = {"id": 1}
NOTE = {"user_id": 2, "tags": "python,web"}


def test_notify_on_followed_tag():
    assert should_notify(USER, NOTE, {"enabled": True, "tags": ["web"]})


def test_no_notify_when_muted_or_own_note():
    assert not should_notify(USER, NOTE, {"enabled": True, "muted": True})
    assert not should_notify(USER, {"user_id": 1, "tags": ""}, {"enabled": True})
    assert not should_notify(USER, NOTE, {"enabled": True, "tags": ["go"]})
    assert not should_notify(USER, NOTE, {})


def test_notify_without_tag_filter():
    assert should_notify(USER, NOTE, {"enabled": True})


def test_digest_subject():
    assert digest_subject(1) == "1 new note for you"
    assert digest_subject(3) == "3 new notes for you"
'''),
    ],
    defects=[
        ("app/notify.py", "def should_notify(user, note, settings):", "    return False", "maintainability",
         "Deep nesting: should_notify nests conditionals and a loop 8 levels deep; guard clauses would flatten it."),
    ],
))

# ---------------------------------------------------------------- 7 maintainability
PRS.append(dict(
    branch="feature/csv-export",
    title="Add CSV export for notes and users",
    body="Adds `/export/notes.csv` (your notes) and `/export/users.csv` (admins) for spreadsheet users.",
    edits=[
        ("write", "app/export.py", '''"""CSV exports."""
import csv
import io

from flask import Blueprint, Response, g, jsonify

from .auth import login_required
from .db import get_db

bp = Blueprint("export", __name__, url_prefix="/export")


@bp.get("/notes.csv")
@login_required
def export_notes_csv():
    rows = get_db().execute(
        "SELECT id, title, tags, created_at FROM notes WHERE user_id = ? ORDER BY id", (g.user["id"],)
    ).fetchall()
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(["id", "title", "tags", "created_at"])
    for row in rows:
        writer.writerow([row["id"], row["title"], row["tags"], row["created_at"]])
    response = Response(buffer.getvalue(), mimetype="text/csv")
    response.headers["Content-Disposition"] = "attachment; filename=notes.csv"
    return response


@bp.get("/users.csv")
@login_required
def export_users_csv():
    if not g.user["is_admin"]:
        return jsonify(error="forbidden"), 403
    rows = get_db().execute(
        "SELECT id, username, email, created_at FROM users ORDER BY id"
    ).fetchall()
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(["id", "username", "email", "created_at"])
    for row in rows:
        writer.writerow([row["id"], row["username"], row["email"], row["created_at"]])
    response = Response(buffer.getvalue(), mimetype="text/csv")
    response.headers["Content-Disposition"] = "attachment; filename=users.csv"
    return response
'''),
        *register_blueprint("export"),
        ("write", "tests/test_export.py", '''def test_export_notes_csv(logged_in):
    logged_in.post("/notes", json={"title": "A", "body": "b"})
    resp = logged_in.get("/export/notes.csv")
    assert resp.mimetype == "text/csv"
    assert resp.data.decode().splitlines()[1].endswith(",A,,") is False
    assert "A" in resp.data.decode()


def test_export_users_forbidden(logged_in):
    assert logged_in.get("/export/users.csv").status_code == 403
'''),
    ],
    defects=[
        ("app/export.py", "rows = get_db().execute(\n        \"SELECT id, username", "return response", "maintainability",
         "Duplicated code: export_users_csv repeats the body of export_notes_csv line for line; a shared write_csv helper should be extracted."),
    ],
))

# ---------------------------------------------------------------- 8 maintainability
PRS.append(dict(
    branch="feature/profile-stats",
    title="Add profile statistics endpoint",
    body="Adds `/profile/me/stats` with note counts, tag usage and writing statistics.",
    edits=[
        ("write", "app/stats.py", '''"""Writing statistics for a user."""
from flask import Blueprint, g, jsonify

from .auth import login_required
from .db import get_db

bp = Blueprint("stats", __name__, url_prefix="/profile/me")


def user_stats(user_id):
    """Compute every statistic shown on the stats page."""
    db = get_db()
    rows = db.execute(
        "SELECT title, body, tags, created_at FROM notes WHERE user_id = ? ORDER BY created_at", (user_id,)
    ).fetchall()
    stats = {}
    stats["note_count"] = len(rows)
    if not rows:
        stats["tag_counts"] = {}
        stats["top_tag"] = None
        stats["average_title_length"] = 0
        stats["average_words"] = 0
        stats["longest_note"] = None
        stats["first_note_at"] = None
        stats["last_note_at"] = None
        stats["total_words"] = 0
        stats["untagged"] = 0
        return stats
    tag_counts = {}
    untagged = 0
    for row in rows:
        tags = [t for t in row["tags"].split(",") if t]
        if not tags:
            untagged += 1
        for tag in tags:
            if tag in tag_counts:
                tag_counts[tag] += 1
            else:
                tag_counts[tag] = 1
    stats["tag_counts"] = tag_counts
    stats["untagged"] = untagged
    top_tag = None
    top_count = 0
    for tag, count in tag_counts.items():
        if count > top_count or (count == top_count and top_tag is not None and tag < top_tag):
            top_tag = tag
            top_count = count
    stats["top_tag"] = top_tag
    title_total = 0
    for row in rows:
        title_total += len(row["title"])
    stats["average_title_length"] = round(title_total / len(rows), 1)
    word_total = 0
    longest = None
    longest_words = -1
    for row in rows:
        words = len(row["body"].split())
        word_total += words
        if words > longest_words:
            longest_words = words
            longest = row["title"]
    stats["total_words"] = word_total
    stats["average_words"] = round(word_total / len(rows), 1)
    stats["longest_note"] = longest
    stats["first_note_at"] = rows[0]["created_at"]
    stats["last_note_at"] = rows[-1]["created_at"]
    return stats


@bp.get("/stats")
@login_required
def stats():
    return jsonify(user_stats(g.user["id"]))
'''),
        *register_blueprint("stats"),
        ("write", "tests/test_stats.py", '''def test_stats_empty(logged_in):
    data = logged_in.get("/profile/me/stats").get_json()
    assert data["note_count"] == 0
    assert data["top_tag"] is None


def test_stats_counts(logged_in):
    logged_in.post("/notes", json={"title": "One", "body": "a b c", "tags": ["x"]})
    logged_in.post("/notes", json={"title": "Two", "body": "a", "tags": ["x", "y"]})
    data = logged_in.get("/profile/me/stats").get_json()
    assert data["note_count"] == 2
    assert data["top_tag"] == "x"
    assert data["longest_note"] == "One"
    assert data["total_words"] == 4
'''),
    ],
    defects=[
        ("app/stats.py", "def user_stats(user_id):", "    return stats\n\n\n@bp", "maintainability",
         "Very long function: user_stats is about 60 lines and computes nine unrelated statistics in one body; it should be split into small helpers."),
    ],
))

# ---------------------------------------------------------------- 9 maintainability x2
PRS.append(dict(
    branch="refactor/text-helpers",
    title="Tidy text helpers and add word_count",
    body="Adds `word_count`, improves docstrings in the text helpers, and adds tests.",
    edits=[
        ("replace", "app/utils/text.py", '''def slugify(text):
    """Lowercase, replace non-alphanumerics with dashes."""
    slug = re.sub(r"[^a-z0-9]+", "-", (text or "").lower())
    return slug.strip("-")
''', '''def slugify(text):
    """Lowercase text and replace each run of non-alphanumerics with one dash."""
    slug = re.sub(r"[^a-z0-9]+", "-", (text or "").lower())
    return slug.strip("-")
    slug = slug.replace("--", "-")


def _legacy_normalize(raw):
    """Old normalizer kept from the first prototype."""
    cleaned = raw.replace("\\t", " ").replace("\\n", " ")
    while "  " in cleaned:
        cleaned = cleaned.replace("  ", " ")
    return cleaned.strip()


def word_count(text):
    """Number of whitespace-separated words in text."""
    return len((text or "").split())
'''),
        ("write", "tests/test_text_more.py", '''from app.utils.text import slugify, word_count


def test_word_count():
    assert word_count("one two  three") == 3
    assert word_count(None) == 0


def test_slugify_collapses_symbols():
    assert slugify("a -- b") == "a-b"
'''),
    ],
    defects=[
        ("app/utils/text.py", '    slug = slug.replace("--", "-")', '    slug = slug.replace("--", "-")', "maintainability",
         "Dead code: the statement after `return` in slugify can never run."),
        ("app/utils/text.py", "def _legacy_normalize(raw):", "    return cleaned.strip()", "maintainability",
         "Dead code: _legacy_normalize is never called anywhere."),
    ],
))

# ---------------------------------------------------------------- 10 maintainability
PRS.append(dict(
    branch="feature/login-rate-limit",
    title="Add a small in-memory rate limiter",
    body="Adds a sliding-window rate limiter utility that the login route can use later, with tests.",
    edits=[
        ("write", "app/utils/ratelimit.py", '''"""In-memory sliding-window rate limiting."""
import time

_d = {}


def chk(k, n, w, t=None):
    t = t or time.time()
    x = [y for y in _d.get(k, []) if t - y < w]
    if len(x) >= n:
        _d[k] = x
        return False
    x.append(t)
    _d[k] = x
    return True


def reset():
    """Forget all recorded attempts (used by tests)."""
    _d.clear()
'''),
        ("write", "tests/test_ratelimit.py", '''from app.utils import ratelimit


def test_limit_blocks_after_n_attempts():
    ratelimit.reset()
    assert ratelimit.chk("ip", 2, 60, t=100)
    assert ratelimit.chk("ip", 2, 60, t=101)
    assert not ratelimit.chk("ip", 2, 60, t=102)


def test_window_expires():
    ratelimit.reset()
    assert ratelimit.chk("ip", 1, 10, t=100)
    assert ratelimit.chk("ip", 1, 10, t=111)
'''),
    ],
    defects=[
        ("app/utils/ratelimit.py", "_d = {}", "    return True", "maintainability",
         "Unclear naming: the limiter uses names like _d, chk, k, n, w, t, x and y that do not say what they hold."),
    ],
))

# ---------------------------------------------------------------- 11 test quality
PRS.append(dict(
    branch="feature/archive-notes",
    title="Add note archiving",
    body="Adds `POST /notes/<id>/archive` which tags a note as archived. Also makes the validation error message clearer.",
    edits=[
        ("append", "app/notes.py", '''

@bp.post("/<int:note_id>/archive")
@login_required
def archive(note_id):
    """Mark one of the current user's notes as archived."""
    db = get_db()
    note = db.execute(
        "SELECT * FROM notes WHERE id = ? AND user_id = ?", (note_id, g.user["id"])
    ).fetchone()
    if note is None:
        return jsonify(error="not found"), 404
    tags = set(filter(None, note["tags"].split(",")))
    tags.add("archived")
    db.execute("UPDATE notes SET tags = ? WHERE id = ?", (",".join(sorted(tags)), note_id))
    db.commit()
    return jsonify(id=note_id, tags=sorted(tags))
'''),
        ("replace", "app/notes.py", 'return jsonify(error="title and body are required"), 400', 'return jsonify(error="title and body are both required"), 400'),
    ],
    defects=[
        ("app/notes.py", '@bp.post("/<int:note_id>/archive")', "return jsonify(id=note_id, tags=sorted(tags))", "test_quality",
         "New code without tests: the archive endpoint (including its not-found branch) has no test."),
    ],
))

# ---------------------------------------------------------------- 12 test quality
PRS.append(dict(
    branch="test/pagination-edge-cases",
    title="Add total_pages helper and pagination tests",
    body="Adds `total_pages` and a dedicated test module for pagination edge cases.",
    edits=[
        ("append", "app/utils/pagination.py", '''

def total_pages(total_items, per_page):
    """Number of pages needed to show total_items, at least 1."""
    if per_page <= 0:
        raise ValueError("per_page must be positive")
    return max((total_items + per_page - 1) // per_page, 1)
'''),
        ("write", "tests/test_pagination.py", '''import pytest

from app.utils.pagination import page_bounds, total_pages


def test_total_pages():
    assert total_pages(0, 10) == 1
    assert total_pages(21, 10) == 3


def test_total_pages_rejects_zero():
    with pytest.raises(ValueError):
        total_pages(5, 0)


def test_page_bounds_negative_page():
    assert page_bounds(-4, 10, 50) == (0, 10)


def test_page_bounds_large_page():
    page_bounds(10_000, 10, 50)
'''),
    ],
    defects=[
        ("tests/test_pagination.py", "def test_page_bounds_large_page():", "    page_bounds(10_000, 10, 50)", "test_quality",
         "Test with no assertions: test_page_bounds_large_page calls page_bounds but never checks the result."),
    ],
))

# ---------------------------------------------------------------- 13 test quality
PRS.append(dict(
    branch="feature/email-change-tokens",
    title="Add signed tokens for email change confirmation",
    body="Adds `make_token` / `read_token` helpers (HMAC-signed, time-limited) for confirming email changes.",
    edits=[
        ("write", "app/utils/tokens.py", '''"""Signed, expiring tokens for email-change confirmation."""
import base64
import hashlib
import hmac
import json
import time


def _sign(data, secret):
    return hmac.new(secret.encode(), data, hashlib.sha256).hexdigest()


def make_token(user_id, email, secret, now=None):
    payload = json.dumps({"u": user_id, "e": email, "t": int(now or time.time())}).encode()
    return base64.urlsafe_b64encode(payload).decode() + "." + _sign(payload, secret)


def read_token(token, secret, max_age=3600, now=None):
    """Return (user_id, email) or raise ValueError."""
    try:
        encoded, signature = token.rsplit(".", 1)
        payload = base64.urlsafe_b64decode(encoded.encode())
    except ValueError as exc:
        raise ValueError("malformed token") from exc
    if not hmac.compare_digest(_sign(payload, secret), signature):
        raise ValueError("bad signature")
    data = json.loads(payload)
    age = int(now or time.time()) - data["t"]
    if age > max_age:
        raise ValueError(f"token expired {age - max_age}s ago")
    return data["u"], data["e"]
'''),
        ("write", "tests/test_tokens.py", '''import pytest

from app.utils.tokens import make_token, read_token


def test_roundtrip():
    token = make_token(7, "a@b.io", "k", now=1000)
    assert read_token(token, "k", now=1010) == (7, "a@b.io")


def test_bad_signature():
    token = make_token(7, "a@b.io", "k", now=1000)
    with pytest.raises(ValueError, match="bad signature"):
        read_token(token, "other", now=1000)
'''),
    ],
    defects=[
        ("app/utils/tokens.py", "if age > max_age:", 'raise ValueError(f"token expired', "test_quality",
         "Untested error branch: the token-expired path is never exercised by the tests (only the valid and bad-signature cases are)."),
    ],
))

# ---------------------------------------------------------------- 14 test quality
PRS.append(dict(
    branch="feature/slug-max-length",
    title="Add max_length option to slugify",
    body="`slugify` can now cap slug length for URLs. Adds tests for the new option and for symbol handling.",
    edits=[
        ("replace", "app/utils/text.py", '''def slugify(text):
    """Lowercase, replace non-alphanumerics with dashes."""
    slug = re.sub(r"[^a-z0-9]+", "-", (text or "").lower())
    return slug.strip("-")
''', '''def slugify(text, max_length=None):
    """Lowercase, replace non-alphanumerics with dashes, optionally cap the length."""
    slug = re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")
    if max_length is not None:
        slug = slug[:max_length].rstrip("-")
    return slug
'''),
        ("write", "tests/test_slug.py", '''from app.utils.text import slugify


def test_slugify_max_length():
    assert slugify("hello wonderful world", max_length=9) == "hello-won"
    assert slugify("hello world", max_length=6) == "hello"


def test_slugify_strips_symbols():
    try:
        assert slugify("$$$ money $$$") == "cash"
    except AssertionError:
        pass
'''),
    ],
    defects=[
        ("tests/test_slug.py", "def test_slugify_strips_symbols():", "        pass", "test_quality",
         "Test that always passes: the assertion is wrapped in try/except AssertionError, so it can never fail (and the expected value is wrong)."),
    ],
))

# ---------------------------------------------------------------- 15 test quality x2
PRS.append(dict(
    branch="feature/import-notes-json",
    title="Add JSON import for notes",
    body="Adds `parse_notes` to validate a JSON list of notes before bulk import, with tests.",
    edits=[
        ("write", "app/importer.py", '''"""Validate notes imported from JSON."""
from .utils.text import normalize_tags


def parse_notes(items):
    """Return a list of clean note dicts or raise ValueError for the first bad item."""
    if not isinstance(items, list):
        raise ValueError("expected a list of notes")
    notes = []
    for index, item in enumerate(items):
        title = str(item.get("title", "")).strip()
        body = str(item.get("body", "")).strip()
        if not title or not body:
            raise ValueError(f"item {index} is missing a title or body")
        notes.append({"title": title, "body": body, "tags": ",".join(normalize_tags(item.get("tags", [])))})
    return notes
'''),
        ("write", "tests/test_importer.py", '''import pytest

from app.importer import parse_notes


def test_parse_valid_notes():
    notes = parse_notes([{"title": " A ", "body": "b", "tags": ["X"]}])
    assert notes == [{"title": "A", "body": "b", "tags": "x"}]


def test_rejects_non_list():
    with pytest.raises(ValueError):
        parse_notes({"title": "A"})


def test_parse_empty_list():
    parse_notes([])
'''),
    ],
    defects=[
        ("app/importer.py", "if not title or not body:", 'raise ValueError(f"item {index} is missing', "test_quality",
         "Untested error branch: the missing-title/body ValueError is never triggered by any test."),
        ("tests/test_importer.py", "def test_parse_empty_list():", "    parse_notes([])", "test_quality",
         "Test with no assertions: test_parse_empty_list never checks that an empty list is returned."),
    ],
))

# ---------------------------------------------------------------- 16 performance
PRS.append(dict(
    branch="feature/search-authors",
    title="Show author names in search results",
    body="Search results now include the author's username. Updates the search test.",
    edits=[
        ("replace", "app/search.py", '''        "SELECT id, title, body, tags FROM notes "''', '''        "SELECT id, user_id, title, body, tags FROM notes "'''),
        ("replace", "app/search.py", '''    results = [
        {"id": r["id"], "title": r["title"], "snippet": truncate(r["body"], 80), "tags": r["tags"]}
        for r in rows
    ]
''', '''    results = []
    for r in rows:
        author = get_db().execute("SELECT username FROM users WHERE id = ?", (r["user_id"],)).fetchone()
        results.append({
            "id": r["id"],
            "title": r["title"],
            "snippet": truncate(r["body"], 80),
            "tags": r["tags"],
            "author": author["username"] if author else None,
        })
'''),
        ("append", "tests/test_search_notes.py", '''

def test_search_includes_author(logged_in):
    _make_notes(logged_in)
    assert logged_in.get("/search?q=milk").get_json()["results"][0]["author"] == "alice"
'''),
    ],
    defects=[
        ("app/search.py", "    for r in rows:", 'author = get_db().execute("SELECT username', "performance",
         "Query inside a loop (N+1): one users query runs per search result; a JOIN in the main query would fetch authors at once."),
    ],
))

# ---------------------------------------------------------------- 17 performance
PRS.append(dict(
    branch="feature/related-notes",
    title="Add related-notes suggestions by shared tags",
    body="Adds `/notes/related` listing pairs of the user's notes that share a tag.",
    edits=[
        ("write", "app/related.py", '''"""Suggest related notes that share tags."""
from flask import Blueprint, g, jsonify

from .auth import login_required
from .db import get_db

bp = Blueprint("related", __name__, url_prefix="/notes/related")


def related_pairs(notes):
    """Return (id, id) pairs of notes that share at least one tag."""
    pairs = []
    for a in notes:
        for b in notes:
            if a["id"] < b["id"]:
                shared = [t for t in a["tags"] if t in b["tags"]]
                if shared and (a["id"], b["id"]) not in pairs:
                    pairs.append((a["id"], b["id"]))
    return pairs


@bp.get("")
@login_required
def related():
    rows = get_db().execute(
        "SELECT id, tags FROM notes WHERE user_id = ? ORDER BY id LIMIT 200", (g.user["id"],)
    ).fetchall()
    notes = [{"id": r["id"], "tags": [t for t in r["tags"].split(",") if t]} for r in rows]
    return jsonify(pairs=related_pairs(notes))
'''),
        *register_blueprint("related"),
        ("write", "tests/test_related.py", '''from app.related import related_pairs


def test_related_pairs():
    notes = [{"id": 1, "tags": ["a"]}, {"id": 2, "tags": ["a", "b"]}, {"id": 3, "tags": ["c"]}]
    assert related_pairs(notes) == [(1, 2)]


def test_related_endpoint(logged_in):
    logged_in.post("/notes", json={"title": "x", "body": "y", "tags": ["t"]})
    logged_in.post("/notes", json={"title": "z", "body": "w", "tags": ["t"]})
    assert logged_in.get("/notes/related").get_json()["pairs"] == [[1, 2]]
'''),
    ],
    defects=[
        ("app/related.py", "    for a in notes:", "pairs.append((a[\"id\"], b[\"id\"]))", "performance",
         "Quadratic algorithm: every note is compared with every other note, with list membership checks inside the double loop; an index from tag to note ids would be linear."),
    ],
))

# ---------------------------------------------------------------- 18 performance
PRS.append(dict(
    branch="feature/banned-words",
    title="Reject notes containing banned words",
    body="Adds a simple moderation check: notes whose title or body contains a word from `banned_words.txt` are rejected.",
    edits=[
        ("write", "app/banned_words.txt", "spamword\nscamlink\nbuynow\n"),
        ("write", "app/moderation.py", '''"""Very small moderation filter."""
import os

WORDS_FILE = os.path.join(os.path.dirname(__file__), "banned_words.txt")


def is_banned(word):
    with open(WORDS_FILE, encoding="utf-8") as fh:
        banned = {line.strip().lower() for line in fh if line.strip()}
    return word.lower().strip(".,!?") in banned


def contains_banned(text):
    """True if any word of text is on the banned list."""
    return any(is_banned(word) for word in (text or "").split())
'''),
        ("replace", "app/notes.py", "from .utils.text import normalize_tags\n", "from .moderation import contains_banned\nfrom .utils.text import normalize_tags\n"),
        ("replace", "app/notes.py", '''        return jsonify(error="title and body are required"), 400
''', '''        return jsonify(error="title and body are required"), 400
    if contains_banned(title) or contains_banned(body):
        return jsonify(error="note contains banned words"), 400
'''),
        ("write", "tests/test_moderation.py", '''from app.moderation import contains_banned


def test_contains_banned():
    assert contains_banned("Buynow, cheap!")
    assert not contains_banned("hello world")


def test_note_with_banned_word_rejected(logged_in):
    assert logged_in.post("/notes", json={"title": "x", "body": "spamword"}).status_code == 400
'''),
    ],
    defects=[
        ("app/moderation.py", "def is_banned(word):", "banned = {line.strip()", "performance",
         "Repeated file reads: is_banned re-opens and re-parses banned_words.txt for every word checked; the list should be loaded once."),
    ],
))

# ---------------------------------------------------------------- 19 performance
PRS.append(dict(
    branch="feature/my-notes",
    title="Add paginated listing of the current user's notes",
    body="Adds `GET /notes/mine?page=&per_page=` and a test.",
    edits=[
        ("replace", "app/notes.py", "from flask import Blueprint, g, jsonify, request\n", "from flask import Blueprint, current_app, g, jsonify, request\n"),
        ("replace", "app/notes.py", "from .utils.text import normalize_tags\n", "from .utils.pagination import page_bounds\nfrom .utils.text import normalize_tags\n"),
        ("append", "app/notes.py", '''

@bp.get("/mine")
@login_required
def mine():
    """The current user's notes, newest first, one page at a time."""
    offset, limit = page_bounds(
        request.args.get("page", 1), request.args.get("per_page", 10), current_app.config["MAX_PER_PAGE"]
    )
    rows = get_db().execute(
        "SELECT * FROM notes WHERE user_id = ? ORDER BY id DESC", (g.user["id"],)
    ).fetchall()
    page = rows[offset : offset + limit]
    return jsonify(total=len(rows), notes=[dict(r) for r in page])
'''),
        ("append", "tests/test_search_notes.py", '''

def test_my_notes_pagination(logged_in):
    _make_notes(logged_in)
    data = logged_in.get("/notes/mine?per_page=3&page=2").get_json()
    assert data["total"] == 4
    assert len(data["notes"]) == 1
'''),
    ],
    defects=[
        ("app/notes.py", "    rows = get_db().execute(\n        \"SELECT * FROM notes WHERE user_id = ? ORDER BY id DESC\"", "page = rows[offset : offset + limit]", "performance",
         "Loading unbounded results: every note of the user is fetched with fetchall() and paginated in Python instead of using LIMIT/OFFSET (and COUNT) in SQL."),
    ],
))

# ---------------------------------------------------------------- 20 performance x2
PRS.append(dict(
    branch="feature/weekly-digest",
    title="Add weekly activity digest",
    body="Adds `build_digest` which summarizes note activity per user and ranks the most active writers.",
    edits=[
        ("write", "app/digest.py", '''"""Weekly activity digest."""


def rank(entries):
    """Sort digest entries by note count, highest first."""
    ranked = []
    for entry in entries:
        pos = 0
        while pos < len(ranked) and ranked[pos]["count"] >= entry["count"]:
            pos += 1
        ranked.insert(pos, entry)
    return ranked


def build_digest(db, limit=500):
    """Return [{username, count}] for up to `limit` users, most active first."""
    users = db.execute("SELECT id, username FROM users ORDER BY id LIMIT ?", (limit,)).fetchall()
    entries = []
    for user in users:
        count = db.execute("SELECT COUNT(*) FROM notes WHERE user_id = ?", (user["id"],)).fetchone()[0]
        entries.append({"username": user["username"], "count": count})
    return rank(entries)
'''),
        ("write", "tests/test_digest.py", '''from app.db import get_db
from app.digest import build_digest, rank


def test_rank_orders_by_count():
    assert [e["count"] for e in rank([{"count": 1}, {"count": 3}, {"count": 2}])] == [3, 2, 1]


def test_build_digest(app, logged_in):
    logged_in.post("/notes", json={"title": "a", "body": "b"})
    with app.app_context():
        assert build_digest(get_db()) == [{"username": "alice", "count": 1}]
'''),
    ],
    defects=[
        ("app/digest.py", "    for user in users:", "count = db.execute(\"SELECT COUNT(*)", "performance",
         "Query inside a loop: one COUNT query runs per user; a single GROUP BY query would return all counts."),
        ("app/digest.py", "    for entry in entries:", "ranked.insert(pos, entry)", "performance",
         "Quadratic algorithm: rank is an insertion sort with list.insert, O(n^2); sorted(..., key=...) is O(n log n)."),
    ],
))


# --------------------------------------------------------------------------------------
def run(cmd, cwd, check=True):
    result = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True)
    if check and result.returncode != 0:
        raise RuntimeError(f"{' '.join(cmd)} failed:\n{result.stdout}\n{result.stderr}")
    return result.stdout.strip()


def apply_edit(repo: Path, edit):
    op, rel = edit[0], edit[1]
    path = repo / rel
    if op == "write":
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(edit[2])
    elif op == "append":
        path.write_text(path.read_text() + edit[2])
    elif op == "replace":
        text = path.read_text()
        if text.count(edit[2]) != 1:
            raise ValueError(f"replace anchor not unique/absent in {rel}: {edit[2][:60]!r}")
        path.write_text(text.replace(edit[2], edit[3]))
    else:
        raise ValueError(op)


def locate(repo: Path, rel: str, start: str, end: str) -> tuple[int, int]:
    """1-based line numbers of the first line containing `start` and the next line containing `end`.

    Anchors may span several lines; matching is done on the full text and converted to lines.
    """
    text = (repo / rel).read_text()
    s = text.find(start)
    if s < 0:
        raise ValueError(f"start anchor not found in {rel}: {start!r}")
    e = text.find(end, s)
    if e < 0:
        raise ValueError(f"end anchor not found in {rel}: {end!r}")
    line_start = text.count("\n", 0, s) + 1
    # last line touched by the end anchor (ignore a trailing newline / following decorator text)
    end_text = end.split("\n\n")[0]
    line_end = text.count("\n", 0, e + len(end_text.rstrip("\n"))) + 1
    return line_start, line_end


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo", required=True)
    ap.add_argument("--dry-run", action="store_true", help="build branches and run tests locally; push nothing")
    ap.add_argument("--python", default=sys.executable)
    args = ap.parse_args(argv)
    repo = Path(args.repo).resolve()

    remote = run(["git", "remote", "get-url", "origin"], repo)
    if remote != ALLOWED_REMOTE:
        sys.exit(f"refusing: origin is {remote}, expected {ALLOWED_REMOTE}")
    if run(["git", "status", "--porcelain"], repo):
        sys.exit("refusing: test bed working tree is not clean")

    key = []
    for number, spec in enumerate(PRS, start=1):
        run(["git", "checkout", "-q", "main"], repo)
        run(["git", "branch", "-q", "-D", spec["branch"]], repo, check=False)
        run(["git", "checkout", "-q", "-b", spec["branch"]], repo)
        for edit in spec["edits"]:
            apply_edit(repo, edit)
        tests = subprocess.run([args.python, "-m", "pytest", "-q", "-p", "no:cacheprovider"], cwd=repo, capture_output=True, text=True)
        summary = tests.stdout.strip().splitlines()[-1] if tests.stdout.strip() else tests.stderr[-300:]
        for rel, start, end, category, description in spec["defects"]:
            line_start, line_end = locate(repo, rel, start, end)
            key.append(dict(pr_number=number, branch=spec["branch"], file=rel, line_start=line_start,
                            line_end=line_end, category=category, description=description))
        run(["git", "add", "-A"], repo)
        run(["git", "commit", "-q", "-m", spec["title"]], repo)
        print(f"PR {number:2d} {spec['branch']:32s} tests: {summary}")
        if not args.dry_run:
            if run(["git", "remote", "get-url", "origin"], repo) != ALLOWED_REMOTE:
                sys.exit("remote changed; aborting")
            run(["git", "push", "-q", "-u", "origin", spec["branch"]], repo)
            url = run(["gh", "pr", "create", "--repo", "shiwi2811/prism-testbed", "--base", "main",
                       "--head", spec["branch"], "--title", spec["title"], "--body", spec["body"]], repo)
            actual = int(re.search(r"/pull/(\d+)", url).group(1))
            if actual != number:
                sys.exit(f"expected PR #{number} but GitHub created #{actual}; answer key would be wrong")
            print(f"       opened {url}")
    run(["git", "checkout", "-q", "main"], repo)

    if args.dry_run:
        print(json.dumps(key, indent=1)[:4000])
        return
    KEY_PATH.write_text(json.dumps({"repo": "shiwi2811/prism-testbed", "defects": key}, indent=2) + "\n")
    digest = hashlib.sha256(KEY_PATH.read_bytes()).hexdigest()
    HASH_PATH.write_text(f"{digest}  answer_key.json\n")
    print(f"wrote {KEY_PATH} ({len(key)} defects), sha256 {digest}")


if __name__ == "__main__":
    main()
