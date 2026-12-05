"""Single-owner login.

* First run: /setup creates the owner. It needs a one-time setup code that is
  printed to the server log and written to DATA_DIR/setup-code.txt, so nobody
  else on the network can claim the app before you do.
* Every page except login/setup/static requires the owner session.
* Failed logins are throttled per client IP.
"""
import secrets
import sqlite3
import sys
import time
from pathlib import Path

from flask import (Blueprint, current_app, flash, g, redirect, render_template,
                   request, session, url_for)
from werkzeug.security import check_password_hash, generate_password_hash

from .db import get_db, now_iso

bp = Blueprint("auth", __name__)

PUBLIC_ENDPOINTS = {"auth.login", "auth.setup", "static", "auth.healthz"}
MAX_FAILS = 5
LOCK_SECONDS = 15 * 60
_fails: dict[str, list[float]] = {}
MIN_PASSWORD = 10


def _owner_exists(conn=None):
    conn = conn or get_db()
    return conn.execute("SELECT 1 FROM owner WHERE id = 1").fetchone() is not None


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


@bp.before_app_request
def require_login():
    g.authed = bool(session.get("owner"))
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
    if session.get("owner"):
        return redirect(nxt or url_for("dashboard.index"))
    error = None
    if request.method == "POST":
        ip = _client_ip()
        if _locked(ip):
            error = "Too many attempts. Try again in 15 minutes."
        else:
            row = get_db().execute("SELECT username, password_hash FROM owner WHERE id = 1").fetchone()
            username = request.form.get("username", "").strip()
            password = request.form.get("password", "")
            if (secrets.compare_digest(username.lower(), row["username"].lower())
                    and check_password_hash(row["password_hash"], password)):
                _fails.pop(ip, None)
                csrf = session.get("csrf_token")
                session.clear()
                session["csrf_token"] = csrf or secrets.token_urlsafe(24)
                session["owner"] = row["username"]
                session.permanent = request.form.get("remember") == "on"
                return redirect(nxt or url_for("dashboard.index"))
            _fails.setdefault(ip, []).append(time.time())
            error = "Wrong username or password."
    return render_template("login.html", error=error, next=nxt, title=_login_title())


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
            db.execute(
                "INSERT INTO owner(id, username, password_hash, created_at) VALUES (1, ?, ?, ?)",
                (username, generate_password_hash(password), now_iso()),
            )
            db.commit()
            code_path.unlink(missing_ok=True)
            csrf = session.get("csrf_token")
            session.clear()
            session["csrf_token"] = csrf or secrets.token_urlsafe(24)
            session["owner"] = username
            session.permanent = True
            flash("You're set up. Add the people you're shopping for first.", "ok")
            return redirect(url_for("admin.people"))
    return render_template("setup.html", error=error, min_password=MIN_PASSWORD)


@bp.route("/logout", methods=["POST"])
def logout():
    session.clear()
    return redirect(url_for("auth.login"))


def change_password(current, new):
    db = get_db()
    row = db.execute("SELECT password_hash FROM owner WHERE id = 1").fetchone()
    if not check_password_hash(row["password_hash"], current):
        return "Current password is wrong."
    if len(new) < MIN_PASSWORD:
        return f"Use at least {MIN_PASSWORD} characters."
    db.execute("UPDATE owner SET password_hash = ? WHERE id = 1", (generate_password_hash(new),))
    db.commit()
    return None
