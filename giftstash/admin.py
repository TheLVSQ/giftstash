"""People and settings."""
import sqlite3

from flask import Blueprint, abort, flash, redirect, render_template, request, url_for

from . import auth
from .db import get_db, get_settings, parse_money, set_setting

bp = Blueprint("admin", __name__)

PALETTE = ["#c0392b", "#1e7a4c", "#2f6db5", "#b7791f", "#7b4fb3", "#c2477b", "#2b8a8a", "#6b7280"]


# --- people ---------------------------------------------------------------

@bp.route("/people", methods=["GET", "POST"])
def people():
    db = get_db()
    if request.method == "POST":
        name = request.form.get("name", "").strip()
        if not name:
            flash("Enter a name.", "error")
        else:
            try:
                budget = parse_money(request.form.get("budget"))
            except ValueError:
                budget = None
                flash("Budget must be a number; saved without one.", "error")
            count = db.execute("SELECT COUNT(*) FROM people").fetchone()[0]
            try:
                db.execute(
                    "INSERT INTO people(name, relation, budget_cents, color) VALUES (?, ?, ?, ?)",
                    (name, request.form.get("relation", "").strip() or None, budget,
                     PALETTE[count % len(PALETTE)]),
                )
                db.commit()
                flash(f"Added {name}.", "ok")
            except sqlite3.IntegrityError:
                flash(f"{name} is already on the list.", "error")
        return redirect(url_for("admin.people"))
    season = int(get_settings()["season"])
    rows = db.execute(
        """
        SELECT p.*,
          (SELECT COUNT(*) FROM gifts g WHERE g.recipient_id = p.id AND g.season = ?) AS receiving,
          (SELECT COUNT(*) FROM gifts g WHERE g.giver_id = p.id AND g.season = ?) AS giving,
          (SELECT COALESCE(SUM(price_cents), 0) FROM gifts g
             WHERE g.recipient_id = p.id AND g.season = ? AND g.status != 'idea') AS spent
        FROM people p ORDER BY p.archived, p.name
        """,
        (season, season, season),
    ).fetchall()
    return render_template("people.html", people=rows, season=season)


@bp.route("/people/<int:person_id>", methods=["POST"])
def person_edit(person_id):
    db = get_db()
    if not db.execute("SELECT 1 FROM people WHERE id = ?", (person_id,)).fetchone():
        abort(404)
    action = request.form.get("action", "save")
    if action == "delete":
        used = db.execute("SELECT COUNT(*) FROM gifts WHERE recipient_id = ? OR giver_id = ?",
                          (person_id, person_id)).fetchone()[0]
        if used:
            flash("That person has gifts. Archive them instead, so past seasons stay correct.", "error")
        else:
            db.execute("DELETE FROM people WHERE id = ?", (person_id,))
            db.commit()
            flash("Removed.", "ok")
        return redirect(url_for("admin.people"))
    if action in ("archive", "unarchive"):
        db.execute("UPDATE people SET archived = ? WHERE id = ?", (1 if action == "archive" else 0, person_id))
        db.commit()
        return redirect(url_for("admin.people"))
    try:
        budget = parse_money(request.form.get("budget"))
    except ValueError:
        flash("Budget must be a number.", "error")
        return redirect(url_for("admin.people"))
    color = request.form.get("color", "")
    if not (len(color) == 7 and color.startswith("#")):
        color = None
    try:
        db.execute(
            "UPDATE people SET name = ?, relation = ?, budget_cents = ?, color = COALESCE(?, color) WHERE id = ?",
            (request.form.get("name", "").strip(), request.form.get("relation", "").strip() or None,
             budget, color, person_id),
        )
        db.commit()
        flash("Saved.", "ok")
    except sqlite3.IntegrityError:
        flash("Another person already has that name.", "error")
    return redirect(url_for("admin.people"))


# --- settings -------------------------------------------------------------

GENERAL_KEYS = ["season", "base_url", "box_prefix", "login_title", "currency"]


@bp.route("/settings", methods=["GET", "POST"])
def settings():
    db = get_db()
    if request.method == "POST":
        section = request.form.get("section")
        if section == "general":
            for key in GENERAL_KEYS:
                value = request.form.get(key, "").strip()
                if key == "season" and not value.isdigit():
                    flash("Season must be a year, like 2026.", "error")
                    continue
                if key == "base_url":
                    value = value.rstrip("/")
                    if value and not value.startswith(("http://", "https://")):
                        flash("Base URL must start with http:// or https://", "error")
                        continue
                set_setting(key, value)
            flash("Settings saved.", "ok")
        elif section == "password":
            if request.form.get("new") != request.form.get("new2"):
                flash("The new passwords don't match.", "error")
            else:
                err = auth.change_password(request.form.get("current", ""), request.form.get("new", ""))
                flash(err or "Password changed.", "error" if err else "ok")
        elif section in ("sizes", "locations"):
            _save_simple_list(section)
        elif section == "label_sizes":
            _save_label_sizes()
        return redirect(url_for("admin.settings") + f"#{section}")
    return render_template(
        "settings.html",
        sizes=db.execute("SELECT * FROM size_categories ORDER BY sort_order, name").fetchall(),
        locations=db.execute("SELECT * FROM locations ORDER BY name").fetchall(),
        label_sizes=db.execute("SELECT * FROM label_sizes ORDER BY is_default DESC, name").fetchall(),
        env_base_url=_env_base_url(),
    )


def _env_base_url():
    from flask import current_app
    return current_app.config.get("BASE_URL", "")


def _save_simple_list(section):
    """Size categories and storage spots: rename, delete, add."""
    db = get_db()
    table = "size_categories" if section == "sizes" else "locations"
    for key, value in request.form.items():
        if key.startswith("name_"):
            row_id = int(key[5:])
            value = value.strip()
            if request.form.get(f"delete_{row_id}"):
                db.execute(f"DELETE FROM {table} WHERE id = ?", (row_id,))
            elif value:
                try:
                    db.execute(f"UPDATE {table} SET name = ? WHERE id = ?", (value, row_id))
                except sqlite3.IntegrityError:
                    flash(f"Duplicate name: {value}", "error")
            if section == "sizes" and request.form.get(f"order_{row_id}", "").lstrip("-").isdigit():
                db.execute("UPDATE size_categories SET sort_order = ? WHERE id = ?",
                           (int(request.form[f"order_{row_id}"]), row_id))
    new = request.form.get("new_name", "").strip()
    if new:
        try:
            if section == "sizes":
                nxt = db.execute("SELECT COALESCE(MAX(sort_order), 0) + 1 FROM size_categories").fetchone()[0]
                db.execute("INSERT INTO size_categories(name, sort_order) VALUES (?, ?)", (new, nxt))
            else:
                db.execute("INSERT INTO locations(name) VALUES (?)", (new,))
        except sqlite3.IntegrityError:
            flash(f"{new} already exists.", "error")
    db.commit()
    flash("Saved.", "ok")


def _save_label_sizes():
    db = get_db()
    default_id = request.form.get("default")
    for key in list(request.form):
        if not key.startswith("lname_"):
            continue
        row_id = int(key[6:])
        if request.form.get(f"ldelete_{row_id}"):
            db.execute("DELETE FROM label_sizes WHERE id = ?", (row_id,))
            continue
        try:
            w = float(request.form[f"lwidth_{row_id}"])
            h = float(request.form[f"lheight_{row_id}"])
        except (KeyError, ValueError):
            flash("Label width and height must be numbers.", "error")
            continue
        unit = request.form.get(f"lunit_{row_id}") if request.form.get(f"lunit_{row_id}") in ("in", "mm") else "in"
        db.execute("UPDATE label_sizes SET name = ?, width = ?, height = ?, unit = ? WHERE id = ?",
                   (request.form[key].strip() or f"{w} × {h} {unit}", w, h, unit, row_id))
    if request.form.get("new_width") and request.form.get("new_height"):
        try:
            w, h = float(request.form["new_width"]), float(request.form["new_height"])
            unit = request.form.get("new_unit") if request.form.get("new_unit") in ("in", "mm") else "in"
            name = request.form.get("new_name", "").strip() or f"{w:g} × {h:g} {unit}"
            cur = db.execute("INSERT INTO label_sizes(name, width, height, unit) VALUES (?, ?, ?, ?)",
                             (name, w, h, unit))
            if request.form.get("new_default"):
                default_id = str(cur.lastrowid)
        except ValueError:
            flash("Label width and height must be numbers.", "error")
    if default_id and default_id.isdigit():
        db.execute("UPDATE label_sizes SET is_default = (id = ?)", (int(default_id),))
    db.commit()
    flash("Label sizes saved.", "ok")
