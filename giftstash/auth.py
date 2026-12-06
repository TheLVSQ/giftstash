"""Logins.

* First run: /setup creates the first login (an admin). It needs a one-time
  setup code that is printed to the server log and written to
  DATA_DIR/setup-code.txt, so nobody else on the network can claim the app.
* More logins (e.g. a partner) are added by an admin in Settings -> Logins.
  What each login can see is decided in access.py.
* Every page except login/setup/static requires a signed-in login.
* Failed logins are throttled per client IP.
"""
import secrets
import sqlite3
import sys
import time
from pathlib import Path

import click

from flask import (Blueprint, current_app, flash, g, redirect, render_template,
                   request, session, url_for)
from flask.cli import with_appcontext
from werkzeug.security import check_password_hash, generate_password_hash

from .db import get_db, now_iso

bp = Blueprint("auth", __name__)

PUBLIC_ENDPOINTS = {"auth.login", "auth.setup", "static", "auth.healthz"}
MAX_FAILS = 5
LOCK_SECONDS = 15 * 60
_fails: dict[str, list[float]] = {}
MIN_PASSWORD = 10


def _owner_exists(conn=None):
    """True once the first login exists (setup is then locked)."""
    conn = conn or get_db()
    return conn.execute("SELECT 1 FROM users LIMIT 1").fetchone() is not None


def _setup_code_path(app):
    return Path(app.config["DATA_DIR"]) / "setup-code.txt"


def ensure_setup_code(app):
    conn = sqlite3.connect(app.config["DATABASE"])
    try:
        if _owner_exists(conn):
            return
    finally:
        conn.close()
    path = _setup_code_path(app)
    if not path.exists():
        path.write_text(secrets.token_hex(4).upper())
        path.chmod(0o600)
    print(
        f"\n  GiftStash first-run setup code: {path.read_text().strip()}\n"
        f"  (also saved in {path})\n",
        file=sys.stderr,
        flush=True,
    )


def safe_next(target):
    """Only allow same-site relative paths, e.g. /b/abc123."""
    if not target or not target.startswith("/") or target.startswith("//") or "\\" in target:
        return None
    return target


def _sign_in(user_id, permanent):
    csrf = session.get("csrf_token")
    session.clear()
    session["csrf_token"] = csrf or secrets.token_urlsafe(24)
    session["uid"] = user_id
    session.permanent = permanent


@bp.before_app_request
def require_login():
    g.user = None
    uid = session.get("uid")
    if uid is not None:
        g.user = get_db().execute("SELECT * FROM users WHERE id = ?", (uid,)).fetchone()
        if g.user is None:  # login was deleted
            session.pop("uid", None)
    g.authed = g.user is not None
    if request.endpoint in PUBLIC_ENDPOINTS or g.authed:
        return None
    if not _owner_exists():
        return redirect(url_for("auth.setup"))
    nxt = request.full_path if request.method == "GET" else None
    if nxt and nxt.endswith("?"):
        nxt = nxt[:-1]
    return redirect(url_for("auth.login", next=nxt) if nxt and nxt != "/" else url_for("auth.login"))


@bp.route("/healthz")
def healthz():
    return {"ok": True}


def _client_ip():
    return request.remote_addr or "?"


def _locked(ip):
    now = time.time()
    recent = [t for t in _fails.get(ip, []) if now - t < LOCK_SECONDS]
    _fails[ip] = recent
    return len(recent) >= MAX_FAILS


@bp.route("/login", methods=["GET", "POST"])
def login():
    if not _owner_exists():
        return redirect(url_for("auth.setup"))
    nxt = safe_next(request.values.get("next"))
    if g.get("authed"):
        return redirect(nxt or url_for("dashboard.index"))
    error = None
    if request.method == "POST":
        ip = _client_ip()
        if _locked(ip):
            error = "Too many attempts. Try again in 15 minutes."
        else:
            username = request.form.get("username", "").strip()
            password = request.form.get("password", "")
            row = get_db().execute("SELECT id, password_hash FROM users WHERE username = ?", (username,)).fetchone()
            # Check a hash even for unknown names, so the reply time doesn't tell which names exist.
            ok = check_password_hash(row["password_hash"] if row else _DUMMY_HASH, password) and row is not None
            if ok:
                _fails.pop(ip, None)
                _sign_in(row["id"], request.form.get("remember") == "on")
                return redirect(nxt or url_for("dashboard.index"))
            _fails.setdefault(ip, []).append(time.time())
            error = "Wrong username or password."
    return render_template("login.html", error=error, next=nxt, title=_login_title())


_DUMMY_HASH = generate_password_hash("not a real password")


def _login_title():
    row = get_db().execute("SELECT value FROM settings WHERE key = 'login_title'").fetchone()
    return (row["value"] if row else None) or "Storage Inventory"


@bp.route("/setup", methods=["GET", "POST"])
def setup():
    if _owner_exists():
        return redirect(url_for("auth.login"))
    error = None
    code_path = _setup_code_path(current_app)
    if request.method == "POST":
        code = request.form.get("setup_code", "").strip().upper()
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        expected = code_path.read_text().strip() if code_path.exists() else ""
        if not expected or not secrets.compare_digest(code, expected):
            error = "That setup code is not right. Check the server log or data/setup-code.txt."
        elif not username:
            error = "Pick a username."
        elif len(password) < MIN_PASSWORD:
            error = f"Use at least {MIN_PASSWORD} characters for the password."
        elif password != request.form.get("password2", ""):
            error = "The passwords don't match."
        else:
            db = get_db()
            uid = create_user(username, password, is_admin=True, person_name=request.form.get("person_name", ""))
            db.commit()
            code_path.unlink(missing_ok=True)
            _sign_in(uid, True)
            flash("You're set up. Add the people you're shopping for, including givers like \u201cSanta\u201d "
                  "and groups like \u201cMom & Dad\u201d.", "ok")
            return redirect(url_for("admin.people"))
    return render_template("setup.html", error=error, min_password=MIN_PASSWORD)


@bp.route("/logout", methods=["POST"])
def logout():
    session.clear()
    return redirect(url_for("auth.login"))


def change_password(user_id, current, new):
    db = get_db()
    row = db.execute("SELECT password_hash FROM users WHERE id = ?", (user_id,)).fetchone()
    if row is None or not check_password_hash(row["password_hash"], current):
        return "Current password is wrong."
    if len(new) < MIN_PASSWORD:
        return f"Use at least {MIN_PASSWORD} characters."
    db.execute("UPDATE users SET password_hash = ? WHERE id = ?", (generate_password_hash(new), user_id))
    db.commit()
    return None


def create_user(username, password, is_admin=False, person_id=None, person_name=""):
    """Add a login; optionally link it to a person (an existing id, or a new person by name).

    Raises ValueError with a message for the user. Caller commits.
    """
    from .people import link_person  # avoid an import cycle
    db = get_db()
    username = (username or "").strip()
    if not username:
        raise ValueError("Pick a username.")
    if len(password or "") < MIN_PASSWORD:
        raise ValueError(f"Use at least {MIN_PASSWORD} characters for the password.")
    if db.execute("SELECT 1 FROM users WHERE username = ?", (username,)).fetchone():
        raise ValueError(f"There's already a login called {username}.")
    uid = db.execute(
        "INSERT INTO users(username, password_hash, is_admin, created_at) VALUES (?, ?, ?, ?)",
        (username, generate_password_hash(password), 1 if is_admin else 0, now_iso()),
    ).lastrowid
    link_person(uid, person_id=person_id, person_name=person_name)
    return uid


@click.command("reset-password")
@click.argument("username")
@with_appcontext
def reset_password_command(username):
    """Give USERNAME a new random password and print it (for a forgotten password)."""
    db = get_db()
    row = db.execute("SELECT id, username FROM users WHERE username = ?", (username,)).fetchone()
    if row is None:
        names = ", ".join(r["username"] for r in db.execute("SELECT username FROM users ORDER BY id")) or "none"
        raise click.ClickException(f"No login called {username}. Logins: {names}")
    new = secrets.token_urlsafe(12)
    db.execute("UPDATE users SET password_hash = ? WHERE id = ?", (generate_password_hash(new), row["id"]))
    db.commit()
    click.echo(f"New password for {row['username']}: {new}\nSign in and change it under Settings.")
