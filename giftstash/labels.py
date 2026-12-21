"""Printable gift labels with a QR code that opens the gift in the app.

One label per gift (several gifts in one package can share one), created the
first time it's printed. The label never names a gift or a person by default:
the QR holds only an opaque /b/<token> link, and scanning it asks for the
owner's login.
"""
from urllib.parse import urlsplit

import segno
from flask import (Blueprint, Response, abort, current_app, flash, redirect,
                   render_template, request, url_for)
from markupsafe import Markup

from .access import require_label, visible
from .auth import safe_next
from .db import STATUS_LABELS, add_label_size, get_db, get_settings, now_iso, set_setting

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
        f"""SELECT g.id, g.title, g.status, p.name AS recipient, l.name AS location,
                  b.id AS label_id, b.code, b.label_printed_at,
                  (SELECT COUNT(*) FROM gifts o WHERE o.box_id = g.box_id AND {visible('o')}) AS label_gifts
           FROM gifts g
           LEFT JOIN people p ON p.id = g.recipient_id
           LEFT JOIN locations l ON l.id = g.location_id
           LEFT JOIN boxes b ON b.id = g.box_id
           WHERE g.season = ? AND g.status != 'idea' AND {visible('g')}
           ORDER BY b.label_printed_at IS NOT NULL, b.code IS NULL, b.code, p.name COLLATE NOCASE, g.title""",
        (season,),
    ).fetchall()
    sizes = db.execute("SELECT * FROM label_sizes ORDER BY is_default DESC, name").fetchall()
    url = base_url()
    return render_template("labels.html", gifts=gifts, sizes=sizes, base_url=url, STATUS_LABELS=STATUS_LABELS,
                           chosen_size=request.args.get("size", ""), ticked=request.args.getlist("gift"),
                           base_is_local=(urlsplit(url).hostname or "").lower() in LOCAL_HOSTS)


@bp.route("/labels/sizes", methods=["POST"])
def add_size():
    """"Add a size" on the Labels page. Keeps the ticked gifts and selects the new size."""
    ticked = [i for i in request.form.getlist("gift") if i.isdigit()]
    try:
        size_id = add_label_size(request.form.get("size_width", ""), request.form.get("size_height", ""),
                                 request.form.get("size_unit"), request.form.get("size_name", ""))
    except ValueError as e:
        flash(str(e), "error")
        return redirect(url_for("labels.index", gift=ticked) + "#print")
    get_db().commit()
    flash("Label size added.", "ok")
    return redirect(url_for("labels.index", size=size_id, gift=ticked) + "#print")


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


@bp.route("/labels/combine", methods=["POST"])
def combine():
    """Put the ticked gifts (Labels page) or the labels being previewed on one label."""
    from .views import combine_labels
    db = get_db()
    gift_ids = [int(i) for i in request.form.getlist("gift") if i.isdigit()]
    box_ids = [int(i) for i in request.form.getlist("box") if i.isdigit()]
    for b in box_ids:
        require_label(b)
        gift_ids += [r["id"] for r in db.execute(f"SELECT id FROM gifts g WHERE box_id = ? AND {visible('g')}", (b,))]
    opts = {k: request.form.get(k) for k in PRINT_OPTIONS if request.form.get(k)}
    if len(set(gift_ids)) < 2:
        flash("Tick two or more gifts to put them on one label.", "error")
        return redirect(url_for("labels.index", gift=gift_ids, **opts) + "#print")
    label_id, lost = combine_labels(gift_ids)
    db.commit()
    code = db.execute("SELECT code FROM boxes WHERE id = ?", (label_id,)).fetchone()["code"]
    flash(f"{len(set(gift_ids))} gifts are on one label now: {code}.", "ok")
    if lost:
        flash(f"Label {', '.join(lost)} was printed and now opens nothing. Stick {code} over it.", "error")
    if request.form.get("preview"):
        return redirect(url_for("labels.print_labels", box=label_id,
                                back=safe_next(request.form.get("back")) or url_for("labels.index"), **opts))
    return redirect(url_for("labels.index", gift=gift_ids, size=opts.get("size")))  # top, where the message shows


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


OPTION_KEYS = ("label_show_code", "label_show_location", "label_show_initials", "label_extra_text")


def _pick_size(size_id):
    db = get_db()
    size = None
    if str(size_id or "").isdigit():
        size = db.execute("SELECT * FROM label_sizes WHERE id = ?", (int(size_id),)).fetchone()
    return size or db.execute("SELECT * FROM label_sizes ORDER BY is_default DESC, id LIMIT 1").fetchone()


def _label_rows(ids, opts):
    """Everything that goes on each label: code, QR link, and the optional lines (from gifts you can see)."""
    for i in ids:
        require_label(i)
    db = get_db()
    placeholders = ",".join("?" * len(ids))
    rows = db.execute(
        f"""SELECT b.*, (SELECT name FROM locations WHERE id = b.location_id) AS label_location
            FROM boxes b WHERE b.id IN ({placeholders}) ORDER BY b.code""",
        ids,
    ).fetchall()
    labels = []
    for b in rows:
        # Where its gifts are stored (a shared label can span two spots).
        spots = [r["name"] for r in db.execute(
            f"SELECT DISTINCT l.name FROM gifts g JOIN locations l ON l.id = g.location_id "
            f"WHERE g.box_id = ? AND {visible('g')} ORDER BY l.name", (b["id"],))]
        location = ", ".join(spots) or b["label_location"]
        initials = ""
        if opts["label_show_initials"] == "1":
            names = db.execute(
                f"SELECT DISTINCT p.name FROM gifts g JOIN people p ON p.id = g.recipient_id "
                f"WHERE g.box_id = ? AND {visible('g')} ORDER BY p.name", (b["id"],)
            ).fetchall()
            initials = " · ".join(n["name"][0].upper() for n in names)
        lines = []  # (text, kind) in print order
        if opts["label_show_code"] == "1":
            lines.append((b["code"], "code"))
        if opts["label_show_location"] == "1" and location:
            lines.append((location, "small"))
        if opts["label_show_initials"] == "1" and initials:
            lines.append((initials, "small"))
        if opts["label_extra_text"]:
            lines.append((opts["label_extra_text"], "small"))
        labels.append({"box": b, "url": box_url(b["token"]), "location": location, "initials": initials,
                       "lines": lines})
    return labels


@bp.route("/labels/print")
def print_labels():
    ids = [int(i) for i in request.args.getlist("box") if i.isdigit()]
    if not ids:
        flash("Pick at least one label to print.", "error")
        return redirect(url_for("labels.index"))
    size = _pick_size(request.args.get("size"))

    settings = get_settings()
    if request.args.get("custom") == "1":
        opts = {
            "label_show_code": "1" if request.args.get("show_code") else "0",
            "label_show_location": "1" if request.args.get("show_location") else "0",
            "label_show_initials": "1" if request.args.get("show_initials") else "0",
            "label_extra_text": request.args.get("extra_text", "").strip()[:60],
        }
        for k, v in opts.items():  # remember the choice for next time (the image route reads it too)
            if settings.get(k) != v:
                set_setting(k, v)
    else:
        opts = {k: settings.get(k, "") for k in OPTION_KEYS}

    labels = _label_rows(ids, opts)
    for lab in labels:
        lab["qr"] = qr_svg(lab["url"])
    url = base_url()
    return render_template(
        "labels_print.html", labels=labels,
        layout=_layout(size, max(len(lab["box"]["code"]) for lab in labels) if labels else 7),
        size=size, opts=opts, base_url=url, back=safe_next(request.args.get("back")) or url_for("labels.index"),
        base_is_local=(urlsplit(url).hostname or "").lower() in LOCAL_HOSTS,
    )


@bp.route("/labels/<int:label_id>/image.png")
def label_image(label_id):
    """The whole label as a 300 dpi PNG, for printer apps that print a picture."""
    from .label_image import render_png
    settings = get_settings()
    labels = _label_rows([label_id], {k: settings.get(k, "") for k in OPTION_KEYS})
    if not labels:
        abort(404)
    size = _pick_size(request.args.get("size"))
    png = render_png(labels[0], size, _layout(size, len(labels[0]["box"]["code"])))
    resp = Response(png, mimetype="image/png")
    resp.headers["Content-Disposition"] = f'inline; filename="{labels[0]["box"]["code"]}.png"'
    return resp


@bp.route("/labels/printed", methods=["POST"])
def mark_printed():
    ids = [int(i) for i in request.form.getlist("box") if i.isdigit()]
    for i in ids:
        require_label(i)
    if ids:
        db = get_db()
        db.executemany("UPDATE boxes SET label_printed_at = ? WHERE id = ?", [(now_iso(), i) for i in ids])
        db.commit()
        flash(f"Marked {len(ids)} label(s) as printed.", "ok")
    return redirect(safe_next(request.form.get("back")) or url_for("labels.index"))


# --- gift tags ------------------------------------------------------------
# A tag goes on the wrapped gift: To and From, a greeting, and a small QR.
# Tags are per gift (a shared label can hold gifts for different people), and
# the QR is the gift's label link, so it stays an opaque /b/<token> link.

TAG_GREETING_MAX = 40


def _tag_layout(size):
    """Box sizes for a tag in the label's own unit (in or mm). Font sizes come per tag."""
    w, h, unit = size["width"], size["height"], size["unit"]
    short = min(w, h)
    pad = max(0.06 if unit == "in" else 1.5, short * 0.02)     # paper edge to the outer border
    inner = max(0.09 if unit == "in" else 2.2, short * 0.05)   # outer border to the content
    gap = 0.08 if unit == "in" else 2.0
    edge = 2 * (pad + inner)
    portrait = h > w * 1.15
    if portrait:
        qr = min(w * 0.45, h * 0.28)
        text_w, text_h = w - edge, h - edge - qr - gap
    else:
        qr = min(h * 0.55, w * 0.3)
        text_w, text_h = w - edge - qr - gap, h - edge
    base = min(text_h, text_w * 0.75)  # keeps a tall tag from getting giant letters
    r = lambda v: round(v, 3)
    return {"w": w, "h": h, "unit": unit, "pad": r(pad), "inner": r(inner), "gap": r(gap), "qr": r(qr),
            "portrait": portrait, "text_w": r(text_w), "base": r(base),
            "line": 0.022 if unit == "in" else 0.55, "hair": 0.01 if unit == "in" else 0.25,  # frame strokes
            "greeting_font": r(base * 0.11), "caption_font": r(base * 0.08),
            "to_font": r(base * 0.25), "from_font": r(base * 0.16), "rule": r(base * 0.1)}


def _fit_font(text, max_font, width, em=0.66):
    """Font size up to max_font at which `text` fits on one line `width` wide (bold serif ~0.66em a letter).
    A guess: the page shrinks a name that still doesn't fit."""
    return round(min(max_font, width / (max(len(text), 3) * em)), 3)


def _tag_row(gift_id, layout):
    """What goes on one gift's tag: To, From, the QR link, and starting font sizes."""
    from .views import GIFT_SELECT, _get_gift, ensure_label
    gift = _get_gift(gift_id)  # 404 unless you can see it
    if not gift["box_token"]:  # an old bookmark from before it had a label
        ensure_label(gift_id)
        gift = get_db().execute(GIFT_SELECT + " WHERE g.id = ?", (gift_id,)).fetchone()
    to, frm = gift["recipient"] or "", gift["tag_from"] or gift["giver"] or ""  # the tag's own "From" wins
    return {
        "gift": gift, "to": to, "from": frm, "url": box_url(gift["box_token"]),
        # The name shares its line with the "To" / "From" caption.
        "to_font": _fit_font(to, layout["to_font"], layout["text_w"] - 2.4 * layout["caption_font"]),
        "from_font": _fit_font(frm, layout["from_font"], layout["text_w"] - 3.6 * layout["caption_font"]),
    }


@bp.route("/labels/tags", methods=["POST"])
def prepare_tags():
    """Labels page: print gift tags for the ticked gifts."""
    from .views import ensure_label
    ids = list(dict.fromkeys(int(i) for i in request.form.getlist("gift") if i.isdigit()))
    if not ids:
        flash("Tick at least one gift to print its tag.", "error")
        return redirect(url_for("labels.index"))
    for i in ids:
        ensure_label(i)
    return redirect(url_for("labels.print_tags", gift=ids, size=request.form.get("size") or None,
                            back=url_for("labels.index")))


@bp.route("/tags/print")
def print_tags():
    ids = list(dict.fromkeys(int(i) for i in request.args.getlist("gift") if i.isdigit()))
    if not ids:
        flash("Pick at least one gift to print its tag.", "error")
        return redirect(url_for("labels.index"))
    size = _pick_size(request.args.get("size"))
    layout = _tag_layout(size)

    settings = get_settings()
    greeting = settings.get("tag_greeting", "")
    if request.args.get("custom") == "1":  # the form on this page: remember the greeting
        greeting = request.args.get("greeting", "").strip()[:TAG_GREETING_MAX]
        if settings.get("tag_greeting") != greeting:
            set_setting("tag_greeting", greeting)

    tags = [_tag_row(i, layout) for i in ids]
    for t in tags:
        t["qr"] = qr_svg(t["url"])
    db = get_db()
    sizes = db.execute("SELECT * FROM label_sizes ORDER BY is_default DESC, name").fetchall()
    url = base_url()
    return render_template(
        "tags_print.html", tags=tags, layout=layout, size=size, sizes=sizes, greeting=greeting,
        greeting_max=TAG_GREETING_MAX, base_url=url,
        back=safe_next(request.args.get("back")) or url_for("labels.index"),
        base_is_local=(urlsplit(url).hostname or "").lower() in LOCAL_HOSTS,
    )


@bp.route("/tags/<int:gift_id>/image.png")
def tag_image(gift_id):
    """One gift tag as a 300 dpi PNG, for printer apps that print a picture."""
    from .tag_image import render_tag_png
    size = _pick_size(request.args.get("size"))
    layout = _tag_layout(size)
    tag = _tag_row(gift_id, layout)
    png = render_tag_png(tag, get_settings().get("tag_greeting", ""), size, layout)
    resp = Response(png, mimetype="image/png")
    resp.headers["Content-Disposition"] = f'inline; filename="gift-tag-{gift_id}.png"'
    return resp
