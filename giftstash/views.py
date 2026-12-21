"""Gifts, labels and receipts.

A label is one printed QR sticker. It belongs to a gift (stuck on that gift's
shipping box) and is only created when you print it. Several gifts in one
package can share a label. Labels live in the `boxes` table for historical
reasons; `gifts.box_id` is the gift's label.
"""
import csv
import io
import secrets
from datetime import date
from pathlib import Path

from flask import (Blueprint, Response, abort, current_app, flash, redirect,
                   render_template, request, send_file, url_for)

from .access import current_user, label_access, require_label, visible
from .db import (STATUS_LABELS, create_box, format_money, get_db, get_settings,
                 now_iso, parse_money)

bp = Blueprint("views", __name__)

TAG_FROM_MAX = 40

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
       COALESCE(gl.name, bl.name) AS location,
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
        # Labels already on a gift, for "same label as..." in the gift form.
        "labels": db.execute(
            "SELECT b.id, b.code, COUNT(g.id) AS n, GROUP_CONCAT(g.title, ', ') AS titles FROM boxes b "
            "LEFT JOIN gifts g ON g.box_id = b.id WHERE b.season = ? GROUP BY b.id "
            f"HAVING SUM(CASE WHEN g.id IS NOT NULL AND NOT {visible('g')} THEN 1 ELSE 0 END) = 0 "
            "ORDER BY b.code",
            (season,),
        ).fetchall(),
        # Gifts with no label yet (it's made on first print), newest first, so a gift
        # entered a minute ago can still share a label with the next one.
        "unlabelled": db.execute(
            "SELECT g.id, g.title, p.name AS recipient FROM gifts g LEFT JOIN people p ON p.id = g.recipient_id "
            f"WHERE g.box_id IS NULL AND g.season = ? AND g.status != 'idea' AND {visible('g')} "
            "ORDER BY g.id DESC",
            (season,),
        ).fetchall(),
        # Other logins a gift can be shared with.
        "other_logins": db.execute(
            "SELECT u.id, u.username, u.person_id, p.name AS person FROM users u "
            "LEFT JOIN people p ON p.id = u.person_id WHERE u.id != ? ORDER BY u.username",
            (current_user()["id"],),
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
        "tag_from": form.get("tag_from", "").strip()[:TAG_FROM_MAX] or None,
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


def _label_gift_count(label_id, db=None):
    db = db or get_db()
    return db.execute("SELECT COUNT(*) FROM gifts WHERE box_id = ?", (label_id,)).fetchone()[0]


def _resolve_label(form, gift=None):
    """The gift form's "Label" choice: "" = its own label, the id of a label to share,
    or "g<id>" = share with a gift that has no label yet (one is made for both now)."""
    raw = (form.get("label_id") or "").strip()
    if raw[:1] == "g" and raw[1:].isdigit():
        other = _visible_gift_row(int(raw[1:]))
        if other is not None and other["box_id"]:
            raw = str(other["box_id"])  # it has a label: same checks as picking that label
        elif other is not None and (gift is None or other["id"] != gift["id"]):
            db = get_db()
            # Editing a gift whose label is its own: the other gift joins that label,
            # so a sticker that's already on this gift keeps working.
            if gift is not None and gift["box_id"] and _label_gift_count(gift["box_id"]) == 1:
                label_id = gift["box_id"]
            else:
                label_id = create_box(other["season"], location_id=other["location_id"])
            db.execute("UPDATE gifts SET box_id = ? WHERE id = ?", (label_id, other["id"]))
            return label_id
    chosen = _int_or_none(raw)
    if chosen:
        exists, _seen, hidden = label_access(chosen)
        if exists and not hidden:  # only share a label whose gifts you can all see
            return chosen
    # Its own label: keep the current one if no other gift shares it, else get a new one at print time.
    if gift is not None and gift["box_id"] and _label_gift_count(gift["box_id"]) == 1:
        return gift["box_id"]
    return None


def _visible_gift_row(gift_id):
    return get_db().execute(f"SELECT g.id, g.box_id, g.season, g.location_id FROM gifts g "
                            f"WHERE g.id = ? AND {visible('g')}", (gift_id,)).fetchone()


def drop_label_if_empty(label_id):
    """A label with no gift on it has nothing to show, so it goes. Caller commits."""
    db = get_db()
    if label_id and _label_gift_count(label_id, db) == 0:
        db.execute("DELETE FROM boxes WHERE id = ?", (label_id,))


def combine_labels(gift_ids):
    """Put these gifts (ones you can see) on one label. Returns (label_id, codes of printed
    labels that no gift uses any more). Keeps a printed label if there is one, so a sticker
    already on a box still works. Caller commits."""
    db = get_db()
    rows = [r for r in (_visible_gift_row(i) for i in dict.fromkeys(gift_ids)) if r is not None]
    if not rows:
        return None, []
    current = {r["box_id"] for r in rows if r["box_id"]}
    labels = db.execute(
        f"SELECT b.id, b.code, b.label_printed_at, COUNT(g.id) AS n FROM boxes b LEFT JOIN gifts g ON g.box_id = b.id "
        f"WHERE b.id IN ({','.join('?' * len(current))}) GROUP BY b.id", list(current)).fetchall() if current else []
    # Only use a label whose gifts you can all see; never move someone else's gifts onto yours.
    usable = [b for b in labels if not label_access(b["id"])[2]]
    if usable:
        target = sorted(usable, key=lambda b: (b["label_printed_at"] is None, -b["n"], b["id"]))[0]["id"]
    else:
        target = create_box(rows[0]["season"], location_id=rows[0]["location_id"])
    db.executemany("UPDATE gifts SET box_id = ? WHERE id = ?", [(target, r["id"]) for r in rows])
    lost = []
    for b in labels:
        if b["id"] != target and _label_gift_count(b["id"], db) == 0:
            if b["label_printed_at"]:
                lost.append(b["code"])
            drop_label_if_empty(b["id"])
    return target, lost


def ensure_label(gift_id):
    """Return the gift's label id, creating the label if it has none."""
    _get_gift(gift_id)  # 404 unless you can see it
    db = get_db()
    gift = db.execute("SELECT box_id, season, location_id FROM gifts WHERE id = ?", (gift_id,)).fetchone()
    if gift is None:
        abort(404)
    if gift["box_id"]:
        return gift["box_id"]
    label_id = create_box(gift["season"], location_id=gift["location_id"])
    db.execute("UPDATE gifts SET box_id = ? WHERE id = ?", (label_id, gift_id))
    db.commit()
    return label_id


# --- gifts ----------------------------------------------------------------

@bp.route("/gifts")
def gifts():
    season = request.args.get("season") or str(current_season())
    where, params = [visible("g")], []
    if season != "all":
        where.append("g.season = ?")
        params.append(int(season))
    filters = {}
    for key, col in (("recipient", "g.recipient_id"), ("giver", "g.giver_id"),
                     ("size", "g.size_id"), ("label", "g.box_id")):
        val = _int_or_none(request.args.get(key))
        if val is not None:
            where.append(f"{col} = ?")
            params.append(val)
            filters[key] = val
    if request.args.get("label") == "none":
        where.append("g.box_id IS NULL")
        filters["label"] = "none"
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
        "label": "b.code IS NULL, b.code, recipient",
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
            return render_template("gift_form.html", gift=data, form=request.form,
                                   shared=[int(u) for u in request.form.getlist("share") if u.isdigit()], **lookups())
        data["box_id"] = _resolve_label(request.form)
        stamp = now_iso()
        db = get_db()
        cols = list(data) + ["season", "created_at", "updated_at", "created_by"]
        cur = db.execute(
            f"INSERT INTO gifts({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})",
            list(data.values()) + [season, stamp, stamp, current_user()["id"]],
        )
        gift_id = cur.lastrowid
        _save_shares(gift_id)
        db.commit()
        _save_receipts(gift_id)
        flash(f"Saved “{data['title']}”.", "ok")
        if request.form.get("again"):
            return redirect(url_for("views.gift_new", **_carry_over(request.form)))
        return redirect(url_for("views.gift_detail", gift_id=gift_id))
    # Pre-fill from query string (e.g. "add another gift to this label").
    prefill = {k: request.args.get(k) for k in ("box_id", "recipient_id", "giver_id", "store",
                                                  "purchased_on", "order_number", "location_id")}
    prefill = {k: v for k, v in prefill.items() if v}
    prefill.setdefault("purchased_on", date.today().isoformat())
    return render_template("gift_form.html", gift=prefill, form={}, **lookups())


def _save_shares(gift_id):
    """"Also share with": other logins that may see this one gift. Caller commits."""
    db = get_db()
    me = current_user()["id"]
    wanted = {int(u) for u in request.form.getlist("share") if u.isdigit() and int(u) != me}
    # Your own share (if this gift was shared with you) isn't on the form; keep it.
    db.execute("DELETE FROM gift_shares WHERE gift_id = ? AND user_id != ?", (gift_id, me))
    db.executemany("INSERT INTO gift_shares(gift_id, user_id) SELECT ?, id FROM users WHERE id = ?",
                   [(gift_id, u) for u in wanted])


def _shared_with(gift_id):
    return [r["user_id"] for r in get_db().execute("SELECT user_id FROM gift_shares WHERE gift_id = ?", (gift_id,))]


def _carry_over(form):
    """Fields worth keeping when entering several gifts from one order."""
    keep = {k: form.get(k) for k in ("store", "purchased_on", "order_number", "giver_id")}
    return {k: v for k, v in keep.items() if v}


def _get_gift(gift_id):
    row = get_db().execute(GIFT_SELECT + f" WHERE g.id = ? AND {visible('g')}", (gift_id,)).fetchone()
    if row is None:
        abort(404)
    return row


@bp.route("/gifts/<int:gift_id>")
def gift_detail(gift_id):
    gift = _get_gift(gift_id)
    db = get_db()
    receipts = db.execute(
        "SELECT * FROM receipts WHERE gift_id = ? ORDER BY uploaded_at", (gift_id,)
    ).fetchall()
    label = None
    if gift["box_id"]:
        label = db.execute("SELECT * FROM boxes WHERE id = ?", (gift["box_id"],)).fetchone()
    shares = db.execute(f"SELECT id, title FROM gifts g WHERE box_id = ? AND id != ? AND {visible('g')} "
                        "ORDER BY title", (gift["box_id"], gift_id)).fetchall() if label else []
    shared_with = db.execute(
        "SELECT u.username FROM gift_shares s JOIN users u ON u.id = s.user_id WHERE s.gift_id = ? ORDER BY u.username",
        (gift_id,)).fetchall()
    return render_template("gift_detail.html", gift=gift, receipts=receipts, label=label, shares=shares,
                           shared_with=shared_with)


@bp.route("/gifts/<int:gift_id>/label", methods=["POST"])
def gift_label(gift_id):
    """Print this gift's label, creating it on first print."""
    label_id = ensure_label(gift_id)
    return redirect(url_for("labels.print_labels", box=label_id,
                            back=url_for("views.gift_detail", gift_id=gift_id)))


@bp.route("/gifts/<int:gift_id>/tag", methods=["POST"])
def gift_tag(gift_id):
    """Print a gift tag (To / From / QR) for the wrapped gift. Its QR is the gift's label link."""
    ensure_label(gift_id)
    return redirect(url_for("labels.print_tags", gift=gift_id,
                            back=url_for("views.gift_detail", gift_id=gift_id)))


@bp.route("/gifts/<int:gift_id>/edit", methods=["GET", "POST"])
def gift_edit(gift_id):
    gift = _get_gift(gift_id)
    if request.method == "POST":
        data, errors = _gift_from_form(request.form)
        if errors:
            for e in errors:
                flash(e, "error")
            return render_template("gift_form.html", gift=dict(gift) | data, form=request.form,
                                   shared=[int(u) for u in request.form.getlist("share") if u.isdigit()],
                                   **lookups(gift["season"]))
        data["box_id"] = _resolve_label(request.form, gift)
        data["updated_at"] = now_iso()
        db = get_db()
        db.execute(
            f"UPDATE gifts SET {', '.join(f'{k} = ?' for k in data)} WHERE id = ?",
            list(data.values()) + [gift_id],
        )
        if gift["box_id"] != data["box_id"]:
            drop_label_if_empty(gift["box_id"])
        _save_shares(gift_id)
        db.commit()
        _save_receipts(gift_id)
        flash("Saved.", "ok")
        return redirect(url_for("views.gift_detail", gift_id=gift_id))
    receipts = get_db().execute("SELECT * FROM receipts WHERE gift_id = ?", (gift_id,)).fetchall()
    return render_template("gift_form.html", gift=gift, form={}, receipts=receipts, shared=_shared_with(gift_id),
                           **lookups(gift["season"]))


@bp.route("/gifts/<int:gift_id>/status", methods=["POST"])
def gift_status(gift_id):
    _get_gift(gift_id)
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
    drop_label_if_empty(gift["box_id"])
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
    row = get_db().execute(f"SELECT r.* FROM receipts r JOIN gifts g ON g.id = r.gift_id "
                           f"WHERE r.id = ? AND {visible('g')}", (receipt_id,)).fetchone()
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
    row = db.execute(f"SELECT r.* FROM receipts r JOIN gifts g ON g.id = r.gift_id "
                     f"WHERE r.id = ? AND {visible('g')}", (receipt_id,)).fetchone()
    if row is None:
        abort(404)
    (Path(current_app.config["RECEIPT_DIR"]) / row["stored_name"]).unlink(missing_ok=True)
    db.execute("DELETE FROM receipts WHERE id = ?", (receipt_id,))
    db.commit()
    flash("Receipt removed.", "ok")
    return redirect(url_for("views.gift_detail", gift_id=row["gift_id"]))


# --- labels (one QR sticker per gift, sometimes shared) ---------------------

LABEL_SELECT = """
SELECT b.*, COUNT(g.id) AS gift_count
FROM boxes b
LEFT JOIN gifts g ON g.box_id = b.id
"""


def _get_label(label_id):
    require_label(label_id)
    row = get_db().execute(LABEL_SELECT.replace("LEFT JOIN gifts g ON g.box_id = b.id",
                                                f"LEFT JOIN gifts g ON g.box_id = b.id AND {visible('g')}")
                           + " WHERE b.id = ? GROUP BY b.id", (label_id,)).fetchone()
    if row is None:
        abort(404)
    return row


@bp.route("/boxes")
def boxes():
    """Old address: boxes are labels now."""
    return redirect(url_for("labels.index"), code=301)


@bp.route("/labels/<int:label_id>")
def label_detail(label_id):
    label = _get_label(label_id)
    gifts = get_db().execute(GIFT_SELECT + f" WHERE g.box_id = ? AND {visible('g')} ORDER BY recipient, g.title",
                             (label_id,)).fetchall()
    return render_template("label_detail.html", label=label, gifts=gifts)


@bp.route("/b/<token>")
def label_by_token(token):
    """Where the QR code on a label points. Login is enforced before this runs."""
    db = get_db()
    row = db.execute("SELECT id FROM boxes WHERE token = ?", (token,)).fetchone()
    if row is None:
        abort(404)
    require_label(row["id"])
    gifts = db.execute(f"SELECT id FROM gifts g WHERE box_id = ? AND {visible('g')} LIMIT 2", (row["id"],)).fetchall()
    if len(gifts) == 1:
        return redirect(url_for("views.gift_detail", gift_id=gifts[0]["id"]))
    return redirect(url_for("views.label_detail", label_id=row["id"]))


@bp.route("/labels/<int:label_id>/delete", methods=["POST"])
def label_delete(label_id):
    label = _get_label(label_id)
    if label_access(label_id)[2]:
        abort(404)  # someone else's gift is on it too
    db = get_db()
    db.execute("UPDATE gifts SET box_id = NULL WHERE box_id = ?", (label_id,))
    db.execute("DELETE FROM boxes WHERE id = ?", (label_id,))
    db.commit()
    flash(f"Deleted label {label['code']}. A sticker that's already printed won't open anything now.", "ok")
    return redirect(url_for("labels.index"))


# --- export ---------------------------------------------------------------

@bp.route("/export/gifts.csv")
def export_csv():
    season = request.args.get("season") or str(current_season())
    where, params = f" WHERE {visible('g')}", []
    if season != "all":
        where, params = where + " AND g.season = ?", [int(season)]
    rows = get_db().execute(GIFT_SELECT + where + " ORDER BY g.season, recipient, g.title", params).fetchall()
    symbol = get_settings().get("currency", "$")
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["season", "gift", "for", "from", "status", "size", "price", "store", "order #",
                "purchased", "return by", "label", "location", "tracking", "url", "notes", "receipts", "tag says from"])
    for r in rows:
        w.writerow([r["season"], r["title"], r["recipient"], r["giver"], STATUS_LABELS.get(r["status"]),
                    r["size"], format_money(r["price_cents"], symbol), r["store"], r["order_number"],
                    r["purchased_on"], r["return_by"], r["box_code"], r["location"],
                    r["tracking_number"], r["product_url"], r["notes"], r["receipt_count"], r["tag_from"]])
    return Response(buf.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": f"attachment; filename=gifts-{season}.csv"})
