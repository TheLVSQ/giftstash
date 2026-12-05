"""Printable gift labels with a QR code that opens the gift in the app.

One label per gift (several gifts in one package can share one), created the
first time it's printed. The label never names a gift or a person by default:
the QR holds only an opaque /b/<token> link, and scanning it asks for the
owner's login.
"""
from urllib.parse import urlsplit

import segno
from flask import (Blueprint, current_app, flash, redirect, render_template,
                   request, url_for)
from markupsafe import Markup

from .auth import safe_next
from .db import STATUS_LABELS, get_db, get_settings, now_iso, set_setting

bp = Blueprint("labels", __name__)

LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1", "0.0.0.0"}


def base_url():
    """Setting in the UI wins, then the BASE_URL env var, then the address in use right now."""
    configured = get_settings().get("base_url") or current_app.config.get("BASE_URL")
    return (configured or request.host_url).rstrip("/")


def box_url(token):
    return f"{base_url()}/b/{token}"


def qr_svg(data):
    qr = segno.make(data, error="m", micro=False)
    return Markup(qr.svg_inline(omitsize=True, border=2, dark="#000", light=None))


@bp.route("/labels")
def index():
    from .views import current_season
    season = current_season()
    db = get_db()
    # Every gift you might stick a label on (ideas aren't bought yet).
    gifts = db.execute(
        """SELECT g.id, g.title, g.status, p.name AS recipient, l.name AS location,
                  b.id AS label_id, b.code, b.label_printed_at,
                  (SELECT COUNT(*) FROM gifts o WHERE o.box_id = g.box_id) AS label_gifts
           FROM gifts g
           LEFT JOIN people p ON p.id = g.recipient_id
           LEFT JOIN locations l ON l.id = g.location_id
           LEFT JOIN boxes b ON b.id = g.box_id
           WHERE g.season = ? AND g.status != 'idea'
           ORDER BY b.label_printed_at IS NOT NULL, b.code IS NULL, b.code, p.name COLLATE NOCASE, g.title""",
        (season,),
    ).fetchall()
    sizes = db.execute("SELECT * FROM label_sizes ORDER BY is_default DESC, name").fetchall()
    url = base_url()
    return render_template("labels.html", gifts=gifts, sizes=sizes, base_url=url, STATUS_LABELS=STATUS_LABELS,
                           base_is_local=(urlsplit(url).hostname or "").lower() in LOCAL_HOSTS)


PRINT_OPTIONS = ("size", "custom", "show_code", "show_location", "show_initials", "extra_text")


@bp.route("/labels/prepare", methods=["POST"])
def prepare():
    """Labels page: make labels for the ticked gifts that don't have one yet, then show the sheet."""
    from .views import ensure_label
    ids = [int(i) for i in request.form.getlist("gift") if i.isdigit()]
    if not ids:
        flash("Tick at least one gift to print its label.", "error")
        return redirect(url_for("labels.index"))
    label_ids = list(dict.fromkeys(ensure_label(i) for i in ids))  # shared labels print once
    opts = {k: request.form.get(k) for k in PRINT_OPTIONS if request.form.get(k)}
    return redirect(url_for("labels.print_labels", box=label_ids, back=url_for("labels.index"), **opts))


def _layout(size, code_len=7):
    """Work out QR and font sizes in the label's own unit (in or mm)."""
    w, h, unit = size["width"], size["height"], size["unit"]
    pad = 0.08 if unit == "in" else 2.0
    portrait = h > w * 1.15
    if portrait:
        qr = min(w - 2 * pad, h * 0.62)
        text_w = w - 2 * pad
        code_font = min(h * 0.12, text_w / (code_len * 0.7))
    else:
        qr = min(h - 2 * pad, w * 0.55)
        text_w = w - 3 * pad - qr
        code_font = min(h * 0.22, text_w / (code_len * 0.7))
    return {
        "w": w, "h": h, "unit": unit, "pad": round(pad, 3), "qr": round(qr, 3),
        "portrait": portrait, "code_font": round(code_font, 3),
        "small_font": round(code_font * 0.42, 3),
    }


@bp.route("/labels/print")
def print_labels():
    db = get_db()
    ids = [int(i) for i in request.args.getlist("box") if i.isdigit()]
    if not ids:
        flash("Pick at least one label to print.", "error")
        return redirect(url_for("labels.index"))
    size_id = request.args.get("size", "")
    size = None
    if size_id.isdigit():
        size = db.execute("SELECT * FROM label_sizes WHERE id = ?", (int(size_id),)).fetchone()
    if size is None:
        size = db.execute("SELECT * FROM label_sizes ORDER BY is_default DESC, id LIMIT 1").fetchone()

    settings = get_settings()
    if request.args.get("custom") == "1":
        opts = {
            "label_show_code": "1" if request.args.get("show_code") else "0",
            "label_show_location": "1" if request.args.get("show_location") else "0",
            "label_show_initials": "1" if request.args.get("show_initials") else "0",
            "label_extra_text": request.args.get("extra_text", "").strip()[:60],
        }
        for k, v in opts.items():  # remember the choice for next time
            if settings.get(k) != v:
                set_setting(k, v)
    else:
        opts = {k: settings.get(k, "") for k in ("label_show_code", "label_show_location",
                                                  "label_show_initials", "label_extra_text")}

    placeholders = ",".join("?" * len(ids))
    rows = db.execute(
        f"""SELECT b.*, COALESCE(
                  (SELECT GROUP_CONCAT(DISTINCT l.name) FROM gifts g JOIN locations l ON l.id = g.location_id
                   WHERE g.box_id = b.id),
                  (SELECT name FROM locations WHERE id = b.location_id)) AS location
            FROM boxes b WHERE b.id IN ({placeholders}) ORDER BY b.code""",
        ids,
    ).fetchall()
    labels = []
    for b in rows:
        initials = ""
        if opts["label_show_initials"] == "1":
            names = db.execute(
                "SELECT DISTINCT p.name FROM gifts g JOIN people p ON p.id = g.recipient_id "
                "WHERE g.box_id = ? ORDER BY p.name", (b["id"],)
            ).fetchall()
            initials = " · ".join(n["name"][0].upper() for n in names)
        url = box_url(b["token"])
        labels.append({"box": b, "url": url, "qr": qr_svg(url), "initials": initials})

    url = base_url()
    return render_template(
        "labels_print.html", labels=labels, layout=_layout(size, max(len(b["code"]) for b in rows) if rows else 7),
        size=size, opts=opts, base_url=url, back=safe_next(request.args.get("back")) or url_for("labels.index"),
        base_is_local=(urlsplit(url).hostname or "").lower() in LOCAL_HOSTS,
    )


@bp.route("/labels/printed", methods=["POST"])
def mark_printed():
    ids = [int(i) for i in request.form.getlist("box") if i.isdigit()]
    if ids:
        db = get_db()
        db.executemany("UPDATE boxes SET label_printed_at = ? WHERE id = ?", [(now_iso(), i) for i in ids])
        db.commit()
        flash(f"Marked {len(ids)} label(s) as printed.", "ok")
    return redirect(safe_next(request.form.get("back")) or url_for("labels.index"))
