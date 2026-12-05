"""Gifts, boxes and receipts."""
import csv
import io
import secrets
from datetime import date
from pathlib import Path

from flask import (Blueprint, Response, abort, current_app, flash, redirect,
                   render_template, request, send_file, url_for)

from .db import (STATUS_LABELS, create_box, format_money, get_db, get_settings,
                 now_iso, parse_money)

bp = Blueprint("views", __name__)

RECEIPT_TYPES = {
    "pdf": "application/pdf",
    "png": "image/png",
    "jpg": "image/jpeg",
    "jpeg": "image/jpeg",
    "webp": "image/webp",
    "gif": "image/gif",
    "heic": "image/heic",
}

GIFT_SELECT = """
SELECT g.*, r.name AS recipient, gv.name AS giver, s.name AS size, s.sort_order AS size_order,
       b.code AS box_code, b.token AS box_token,
       COALESCE(bl.name, gl.name) AS location,
       (SELECT COUNT(*) FROM receipts rc WHERE rc.gift_id = g.id) AS receipt_count
FROM gifts g
LEFT JOIN people r ON r.id = g.recipient_id
LEFT JOIN people gv ON gv.id = g.giver_id
LEFT JOIN size_categories s ON s.id = g.size_id
LEFT JOIN boxes b ON b.id = g.box_id
LEFT JOIN locations bl ON bl.id = b.location_id
LEFT JOIN locations gl ON gl.id = g.location_id
"""


def current_season():
    try:
        return int(get_settings()["season"])
    except (KeyError, ValueError):
        return date.today().year


def lookups(season=None):
    db = get_db()
    season = season or current_season()
    return {
        "people": db.execute("SELECT * FROM people WHERE archived = 0 ORDER BY name").fetchall(),
        "sizes": db.execute("SELECT * FROM size_categories ORDER BY sort_order, name").fetchall(),
        "locations": db.execute("SELECT * FROM locations ORDER BY name").fetchall(),
        "boxes": db.execute(
            "SELECT b.*, l.name AS location FROM boxes b LEFT JOIN locations l ON l.id = b.location_id "
            "WHERE b.season = ? ORDER BY b.code",
            (season,),
        ).fetchall(),
    }


def _int_or_none(value):
    try:
        return int(value) if value not in (None, "") else None
    except ValueError:
        return None


def _date_or_none(value):
    value = (value or "").strip()
    if not value:
        return None
    date.fromisoformat(value)  # validates; raises ValueError
    return value


def _gift_from_form(form):
    errors = []
    data = {
        "title": form.get("title", "").strip(),
        "recipient_id": _int_or_none(form.get("recipient_id")),
        "giver_id": _int_or_none(form.get("giver_id")),
        "status": form.get("status") if form.get("status") in STATUS_LABELS else "ordered",
        "size_id": _int_or_none(form.get("size_id")),
        "store": form.get("store", "").strip() or None,
        "order_number": form.get("order_number", "").strip() or None,
        "tracking_number": form.get("tracking_number", "").strip() or None,
        "product_url": form.get("product_url", "").strip() or None,
        "notes": form.get("notes", "").strip() or None,
        "location_id": _int_or_none(form.get("location_id")),
    }
    if not data["title"]:
        errors.append("Give the gift a name.")
    if data["product_url"] and not data["product_url"].lower().startswith(("http://", "https://")):
        data["product_url"] = "https://" + data["product_url"]
    try:
        data["price_cents"] = parse_money(form.get("price"))
    except ValueError:
        errors.append("Price must be a number, like 24.99.")
        data["price_cents"] = None
    for field in ("purchased_on", "return_by"):
        try:
            data[field] = _date_or_none(form.get(field))
        except ValueError:
            errors.append(f"{field.replace('_', ' ').capitalize()} is not a valid date.")
            data[field] = None
    return data, errors


def _resolve_box(form, season, location_id):
    choice = form.get("box_id", "")
    if choice == "new":
        return create_box(season, location_id=location_id)
    return _int_or_none(choice)


# --- gifts ----------------------------------------------------------------

@bp.route("/gifts")
def gifts():
    season = request.args.get("season") or str(current_season())
    where, params = [], []
    if season != "all":
        where.append("g.season = ?")
        params.append(int(season))
    filters = {}
    for key, col in (("recipient", "g.recipient_id"), ("giver", "g.giver_id"),
                     ("size", "g.size_id"), ("box", "g.box_id")):
        val = _int_or_none(request.args.get(key))
        if val is not None:
            where.append(f"{col} = ?")
            params.append(val)
            filters[key] = val
    if request.args.get("box") == "none":
        where.append("g.box_id IS NULL")
        filters["box"] = "none"
    status = request.args.get("status")
    if status in STATUS_LABELS:
        where.append("g.status = ?")
        params.append(status)
        filters["status"] = status
    q = request.args.get("q", "").strip()
    if q:
        where.append("(g.title LIKE ? OR g.store LIKE ? OR g.notes LIKE ? OR g.order_number LIKE ?)")
        params += [f"%{q}%"] * 4
    sort = request.args.get("sort", "recipient")
    order = {
        "recipient": "recipient COLLATE NOCASE, size_order, g.title",
        "newest": "g.created_at DESC",
        "price": "g.price_cents DESC",
        "purchased": "g.purchased_on DESC",
        "box": "b.code, recipient",
        "status": "g.status, recipient",
    }.get(sort, "recipient COLLATE NOCASE, size_order, g.title")
    sql = GIFT_SELECT + (" WHERE " + " AND ".join(where) if where else "") + f" ORDER BY {order}"
    rows = get_db().execute(sql, params).fetchall()
    total = sum(r["price_cents"] or 0 for r in rows if r["status"] != "idea")
    return render_template("gifts.html", gifts=rows, total=total, filters=filters, q=q,
                           sort=sort, season=season, **lookups())


@bp.route("/gifts/new", methods=["GET", "POST"])
def gift_new():
    season = current_season()
    if request.method == "POST":
        data, errors = _gift_from_form(request.form)
        if errors:
            for e in errors:
                flash(e, "error")
            return render_template("gift_form.html", gift=data, form=request.form, **lookups())
        data["box_id"] = _resolve_box(request.form, season, data["location_id"])
        stamp = now_iso()
        db = get_db()
        cols = list(data) + ["season", "created_at", "updated_at"]
        cur = db.execute(
            f"INSERT INTO gifts({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})",
            list(data.values()) + [season, stamp, stamp],
        )
        db.commit()
        gift_id = cur.lastrowid
        _save_receipts(gift_id)
        flash(f"Saved “{data['title']}”.", "ok")
        if request.form.get("again"):
            return redirect(url_for("views.gift_new", **_carry_over(request.form)))
        return redirect(url_for("views.gift_detail", gift_id=gift_id))
    # Pre-fill from query string (e.g. "add another to this box").
    prefill = {k: request.args.get(k) for k in ("box_id", "recipient_id", "giver_id", "store",
                                                  "purchased_on", "order_number", "location_id")}
    prefill = {k: v for k, v in prefill.items() if v}
    prefill.setdefault("purchased_on", date.today().isoformat())
    return render_template("gift_form.html", gift=prefill, form={}, **lookups())


def _carry_over(form):
    """Fields worth keeping when entering several gifts from one order."""
    keep = {k: form.get(k) for k in ("store", "purchased_on", "order_number", "giver_id")}
    return {k: v for k, v in keep.items() if v}


def _get_gift(gift_id):
    row = get_db().execute(GIFT_SELECT + " WHERE g.id = ?", (gift_id,)).fetchone()
    if row is None:
        abort(404)
    return row


@bp.route("/gifts/<int:gift_id>")
def gift_detail(gift_id):
    gift = _get_gift(gift_id)
    receipts = get_db().execute(
        "SELECT * FROM receipts WHERE gift_id = ? ORDER BY uploaded_at", (gift_id,)
    ).fetchall()
    return render_template("gift_detail.html", gift=gift, receipts=receipts)


@bp.route("/gifts/<int:gift_id>/edit", methods=["GET", "POST"])
def gift_edit(gift_id):
    gift = _get_gift(gift_id)
    if request.method == "POST":
        data, errors = _gift_from_form(request.form)
        if errors:
            for e in errors:
                flash(e, "error")
            return render_template("gift_form.html", gift=dict(gift) | data, form=request.form,
                                   **lookups(gift["season"]))
        data["box_id"] = _resolve_box(request.form, gift["season"], data["location_id"])
        data["updated_at"] = now_iso()
        db = get_db()
        db.execute(
            f"UPDATE gifts SET {', '.join(f'{k} = ?' for k in data)} WHERE id = ?",
            list(data.values()) + [gift_id],
        )
        db.commit()
        _save_receipts(gift_id)
        flash("Saved.", "ok")
        return redirect(url_for("views.gift_detail", gift_id=gift_id))
    receipts = get_db().execute("SELECT * FROM receipts WHERE gift_id = ?", (gift_id,)).fetchall()
    return render_template("gift_form.html", gift=gift, form={}, receipts=receipts,
                           **lookups(gift["season"]))


@bp.route("/gifts/<int:gift_id>/status", methods=["POST"])
def gift_status(gift_id):
    status = request.form.get("status")
    if status not in STATUS_LABELS:
        abort(400)
    db = get_db()
    db.execute("UPDATE gifts SET status = ?, updated_at = ? WHERE id = ?", (status, now_iso(), gift_id))
    db.commit()
    return redirect(safe_back(url_for("views.gift_detail", gift_id=gift_id)))


@bp.route("/gifts/<int:gift_id>/delete", methods=["POST"])
def gift_delete(gift_id):
    gift = _get_gift(gift_id)
    db = get_db()
    for r in db.execute("SELECT stored_name FROM receipts WHERE gift_id = ?", (gift_id,)):
        (Path(current_app.config["RECEIPT_DIR"]) / r["stored_name"]).unlink(missing_ok=True)
    db.execute("DELETE FROM gifts WHERE id = ?", (gift_id,))
    db.commit()
    flash(f"Deleted “{gift['title']}”.", "ok")
    return redirect(url_for("views.gifts"))


def safe_back(default):
    from .auth import safe_next
    return safe_next(request.form.get("back")) or default


# --- receipts -------------------------------------------------------------

def _save_receipts(gift_id):
    files = [f for f in request.files.getlist("receipts") if f and f.filename]
    if not files:
        return
    db = get_db()
    folder = Path(current_app.config["RECEIPT_DIR"])
    for f in files:
        ext = f.filename.rsplit(".", 1)[-1].lower() if "." in f.filename else ""
        if ext not in RECEIPT_TYPES:
            flash(f"Skipped {f.filename}: use PDF, JPG, PNG, WEBP, GIF or HEIC.", "error")
            continue
        stored = f"{secrets.token_hex(16)}.{ext}"
        path = folder / stored
        f.save(path)
        db.execute(
            "INSERT INTO receipts(gift_id, stored_name, original_name, size_bytes, uploaded_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (gift_id, stored, Path(f.filename).name[:200], path.stat().st_size, now_iso()),
        )
    db.commit()


@bp.route("/gifts/<int:gift_id>/receipts", methods=["POST"])
def receipt_upload(gift_id):
    _get_gift(gift_id)
    _save_receipts(gift_id)
    return redirect(url_for("views.gift_detail", gift_id=gift_id))


@bp.route("/receipts/<int:receipt_id>")
def receipt_file(receipt_id):
    row = get_db().execute("SELECT * FROM receipts WHERE id = ?", (receipt_id,)).fetchone()
    if row is None:
        abort(404)
    ext = row["stored_name"].rsplit(".", 1)[-1]
    resp = send_file(
        Path(current_app.config["RECEIPT_DIR"]) / row["stored_name"],
        mimetype=RECEIPT_TYPES.get(ext, "application/octet-stream"),
        download_name=row["original_name"],
        as_attachment=request.args.get("download") == "1" or ext == "heic",
    )
    if ext == "pdf":
        # The app-wide CSP stops some browsers' built-in PDF viewers; the file is
        # the owner's own upload, served same-origin behind login.
        resp.headers["Content-Security-Policy"] = "frame-ancestors 'self'"
    return resp


@bp.route("/receipts/<int:receipt_id>/delete", methods=["POST"])
def receipt_delete(receipt_id):
    db = get_db()
    row = db.execute("SELECT * FROM receipts WHERE id = ?", (receipt_id,)).fetchone()
    if row is None:
        abort(404)
    (Path(current_app.config["RECEIPT_DIR"]) / row["stored_name"]).unlink(missing_ok=True)
    db.execute("DELETE FROM receipts WHERE id = ?", (receipt_id,))
    db.commit()
    flash("Receipt removed.", "ok")
    return redirect(url_for("views.gift_detail", gift_id=row["gift_id"]))


# --- boxes ----------------------------------------------------------------

BOX_SELECT = """
SELECT b.*, l.name AS location,
       COUNT(g.id) AS gift_count,
       COALESCE(SUM(CASE WHEN g.status != 'idea' THEN g.price_cents END), 0) AS total_cents,
       GROUP_CONCAT(DISTINCT p.name) AS recipients
FROM boxes b
LEFT JOIN locations l ON l.id = b.location_id
LEFT JOIN gifts g ON g.box_id = b.id
LEFT JOIN people p ON p.id = g.recipient_id
"""


@bp.route("/boxes")
def boxes():
    season = request.args.get("season") or str(current_season())
    where, params = "", []
    if season != "all":
        where, params = " WHERE b.season = ?", [int(season)]
    rows = get_db().execute(BOX_SELECT + where + " GROUP BY b.id ORDER BY b.code", params).fetchall()
    # lookups() also has a "boxes" key (for the gift form); this page's own list wins.
    return render_template("boxes.html", **{**lookups(), "boxes": rows, "season": season})


@bp.route("/boxes/new", methods=["POST"])
def box_new():
    box_id = create_box(current_season(), location_id=_int_or_none(request.form.get("location_id")),
                        description=request.form.get("description", "").strip() or None)
    flash("Box created. Print its label, then add gifts to it.", "ok")
    return redirect(url_for("views.box_detail", box_id=box_id))


def _get_box(box_id):
    row = get_db().execute(BOX_SELECT + " WHERE b.id = ? GROUP BY b.id", (box_id,)).fetchone()
    if row is None:
        abort(404)
    return row


@bp.route("/boxes/<int:box_id>")
def box_detail(box_id):
    box = _get_box(box_id)
    gifts = get_db().execute(GIFT_SELECT + " WHERE g.box_id = ? ORDER BY recipient, g.title",
                             (box_id,)).fetchall()
    return render_template("box_detail.html", box=box, gifts=gifts, **lookups(box["season"]))


@bp.route("/b/<token>")
def box_by_token(token):
    """Where the QR code on a box label points. Login is enforced before this runs."""
    row = get_db().execute("SELECT id FROM boxes WHERE token = ?", (token,)).fetchone()
    if row is None:
        abort(404)
    return redirect(url_for("views.box_detail", box_id=row["id"]))


@bp.route("/boxes/<int:box_id>/edit", methods=["POST"])
def box_edit(box_id):
    _get_box(box_id)
    db = get_db()
    db.execute("UPDATE boxes SET location_id = ?, description = ? WHERE id = ?",
               (_int_or_none(request.form.get("location_id")),
                request.form.get("description", "").strip() or None, box_id))
    db.commit()
    flash("Box updated.", "ok")
    return redirect(url_for("views.box_detail", box_id=box_id))


@bp.route("/boxes/<int:box_id>/delete", methods=["POST"])
def box_delete(box_id):
    box = _get_box(box_id)
    db = get_db()
    db.execute("UPDATE gifts SET box_id = NULL, location_id = COALESCE(location_id, ?) WHERE box_id = ?",
               (box["location_id"], box_id))
    db.execute("DELETE FROM boxes WHERE id = ?", (box_id,))
    db.commit()
    flash(f"Deleted {box['code']}. Its gifts are still listed, just not in a box.", "ok")
    return redirect(url_for("views.boxes"))


# --- export ---------------------------------------------------------------

@bp.route("/export/gifts.csv")
def export_csv():
    season = request.args.get("season") or str(current_season())
    where, params = "", []
    if season != "all":
        where, params = " WHERE g.season = ?", [int(season)]
    rows = get_db().execute(GIFT_SELECT + where + " ORDER BY g.season, recipient, g.title", params).fetchall()
    symbol = get_settings().get("currency", "$")
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["season", "gift", "for", "from", "status", "size", "price", "store", "order #",
                "purchased", "return by", "box", "location", "tracking", "url", "notes", "receipts"])
    for r in rows:
        w.writerow([r["season"], r["title"], r["recipient"], r["giver"], STATUS_LABELS.get(r["status"]),
                    r["size"], format_money(r["price_cents"], symbol), r["store"], r["order_number"],
                    r["purchased_on"], r["return_by"], r["box_code"], r["location"],
                    r["tracking_number"], r["product_url"], r["notes"], r["receipt_count"]])
    return Response(buf.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": f"attachment; filename=gifts-{season}.csv"})
