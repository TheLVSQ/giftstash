"""GiftStash: a private, self-hosted holiday gift tracker."""
import os
import secrets
from datetime import timedelta
from pathlib import Path

from flask import Flask, abort, g, request, session

from . import db


def _load_secret_key(data_dir: Path) -> str:
    env_key = os.environ.get("SECRET_KEY")
    if env_key:
        return env_key
    key_file = data_dir / "secret_key"
    if not key_file.exists():
        key_file.write_text(secrets.token_hex(32))
        key_file.chmod(0o600)
    return key_file.read_text().strip()


def create_app(test_config=None):
    app = Flask(__name__)

    data_dir = Path(os.environ.get("DATA_DIR", Path.cwd() / "data")).resolve()
    if test_config and "DATA_DIR" in test_config:
        data_dir = Path(test_config["DATA_DIR"])
    data_dir.mkdir(parents=True, exist_ok=True)
    (data_dir / "receipts").mkdir(exist_ok=True)

    app.config.update(
        DATA_DIR=str(data_dir),
        DATABASE=str(data_dir / "giftstash.db"),
        RECEIPT_DIR=str(data_dir / "receipts"),
        SECRET_KEY=_load_secret_key(data_dir),
        BASE_URL=os.environ.get("BASE_URL", "").rstrip("/"),
        MAX_CONTENT_LENGTH=25 * 1024 * 1024,
        PERMANENT_SESSION_LIFETIME=timedelta(days=int(os.environ.get("SESSION_DAYS", "30"))),
        SESSION_COOKIE_NAME="inv_session",
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=os.environ.get("COOKIE_SECURE", "0") == "1",
    )
    if test_config:
        app.config.update(test_config)

    if os.environ.get("TRUST_PROXY", "0") == "1":
        # Behind a reverse proxy (nginx, Caddy, Cloudflare tunnel): trust one hop
        # of X-Forwarded-* so client IPs and https links are right.
        from werkzeug.middleware.proxy_fix import ProxyFix
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)

    db.init_db(app.config["DATABASE"])
    app.teardown_appcontext(db.close_db)

    from . import auth, views, labels, dashboard, admin  # noqa: E402

    app.register_blueprint(auth.bp)
    app.register_blueprint(views.bp)
    app.register_blueprint(labels.bp)
    app.register_blueprint(dashboard.bp)
    app.register_blueprint(admin.bp)

    from .demo import demo_data
    app.cli.add_command(demo_data)
    app.cli.add_command(auth.reset_password_command)

    auth.ensure_setup_code(app)

    @app.before_request
    def _csrf_protect():
        if request.method == "POST":
            sent = request.form.get("csrf_token") or request.headers.get("X-CSRF-Token")
            if not sent or not secrets.compare_digest(sent, session.get("csrf_token", "")):
                abort(400, "Form expired. Go back, reload the page and try again.")

    def csrf_token():
        if "csrf_token" not in session:
            session["csrf_token"] = secrets.token_urlsafe(24)
        return session["csrf_token"]

    def _asset_url(filename):
        """Static file URL that changes when the file does, so phones don't keep old CSS/JS."""
        from flask import url_for
        try:
            version = int((Path(app.static_folder) / filename).stat().st_mtime)
        except OSError:
            version = 0
        return url_for("static", filename=filename, v=version)

    @app.context_processor
    def _inject():
        from flask import g
        logged_in = g.get("user") is not None
        settings = db.get_settings() if logged_in else {}
        return {
            "csrf_token": csrf_token,
            "logged_in": logged_in,
            "settings": settings,
            "money": lambda c: db.format_money(c, settings.get("currency", "$")),
            "asset": _asset_url,
            "STATUSES": db.STATUSES,
            "STATUS_LABELS": db.STATUS_LABELS,
        }

    @app.errorhandler(404)
    def _not_found(_e):
        from flask import render_template
        return render_template("error.html", code=404, message="That page or box doesn't exist."), 404

    @app.errorhandler(403)
    def _forbidden(_e):
        from flask import render_template
        return render_template("error.html", code=403, message="Only an admin can change that."), 403

    @app.errorhandler(400)
    def _bad_request(e):
        from flask import render_template
        return render_template("error.html", code=400, message=e.description), 400

    @app.errorhandler(413)
    def _too_big(_e):
        from flask import render_template
        return render_template("error.html", code=413, message="That file is too big (25 MB max)."), 413

    @app.after_request
    def _security_headers(resp):
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("X-Frame-Options", "DENY")
        resp.headers.setdefault("Referrer-Policy", "no-referrer")
        resp.headers.setdefault(
            "Content-Security-Policy",
            "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; "
            "script-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'self'; "
            "form-action 'self'",
        )
        # Nothing here should ever sit in a shared cache.
        if g.get("authed"):
            resp.headers["Cache-Control"] = "no-store"
        return resp

    return app
