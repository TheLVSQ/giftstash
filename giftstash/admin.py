"""People and settings."""
import sqlite3

from flask import Blueprint, abort, flash, redirect, render_template, request, url_for

from . import auth
from .access import current_user, require_admin, visible
from .db import add_label_size, get_db, get_settings, parse_label_size, parse_money, set_setting
from .people import add_person, link_person, members_by_group, set_members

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
            # Group membership decides who sees a group's gifts, so only an admin sets it.
            is_group = bool(request.form.get("is_group")) and bool(current_user()["is_admin"])
            try:
                pid = add_person(name, request.form.get("relation", "").strip() or None, budget,
                                 PALETTE[count % len(PALETTE)], is_group=is_group)
                if is_group:
                    set_members(pid, request.form.getlist("member"))
                db.commit()
                flash(f"Added {name}." + (" Tick who's in the group below." if is_group and not
                                          request.form.getlist("member") else ""), "ok")
            except sqlite3.IntegrityError:
                flash(f"{name} is already on the list.", "error")
        return redirect(url_for("admin.people"))
    season = int(get_settings()["season"])
    vis = visible("g")
    rows = db.execute(
        f"""
        SELECT p.*, u.username AS login,
          (SELECT COUNT(*) FROM gifts g WHERE g.recipient_id = p.id AND g.season = ? AND {vis}) AS receiving,
          (SELECT COUNT(*) FROM gifts g WHERE g.giver_id = p.id AND g.season = ? AND {vis}) AS giving,
          (SELECT COALESCE(SUM(price_cents), 0) FROM gifts g
             WHERE g.recipient_id = p.id AND g.season = ? AND g.status != 'idea' AND {vis}) AS spent,
          (SELECT COUNT(*) FROM gifts g WHERE g.recipient_id = p.id OR g.giver_id = p.id) AS used_anywhere
        FROM people p LEFT JOIN users u ON u.person_id = p.id
        ORDER BY p.archived, p.is_group DESC, p.name
        """,
        (season, season, season),
    ).fetchall()
    individuals = [r for r in rows if not r["is_group"] and not r["archived"]]
    return render_template("people.html", people=rows, season=season, individuals=individuals,
                           members=members_by_group())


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
        # Group membership decides who sees a group's gifts, so only an admin changes it.
        user = current_user()
        if user["is_admin"] and request.form.get("group_form"):
            linked = db.execute("SELECT 1 FROM users WHERE person_id = ?", (person_id,)).fetchone()
            is_group = bool(request.form.get("is_group")) and not linked
            if request.form.get("is_group") and linked:
                flash("A person with a login can't be a group.", "error")
            db.execute("UPDATE people SET is_group = ? WHERE id = ?", (1 if is_group else 0, person_id))
            set_members(person_id, request.form.getlist("member") if is_group else [])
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
    user = current_user()
    if request.method == "POST":
        section = request.form.get("section")
        if section != "password":
            require_admin()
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
                err = auth.change_password(user["id"], request.form.get("current", ""), request.form.get("new", ""))
                flash(err or "Password changed.", "error" if err else "ok")
        elif section in ("sizes", "locations"):
            _save_simple_list(section)
        elif section == "label_sizes":
            _save_label_sizes()
        elif section == "logins":
            _save_logins()
        return redirect(url_for("admin.settings") + f"#{section}")
    return render_template(
        "settings.html",
        me=user,
        logins=db.execute("SELECT u.*, p.name AS person FROM users u LEFT JOIN people p ON p.id = u.person_id "
                          "ORDER BY u.id").fetchall(),
        individuals=db.execute("SELECT id, name FROM people WHERE is_group = 0 AND archived = 0 "
                               "ORDER BY name").fetchall(),
        sizes=db.execute("SELECT * FROM size_categories ORDER BY sort_order, name").fetchall(),
        locations=db.execute("SELECT * FROM locations ORDER BY name").fetchall(),
        label_sizes=db.execute("SELECT * FROM label_sizes ORDER BY is_default DESC, name").fetchall(),
        env_base_url=_env_base_url(),
    )


def _save_logins():
    """Admin: add a login, link logins to people, reset passwords, admin flag, delete."""
    db = get_db()
    me = current_user()
    for u in db.execute("SELECT * FROM users").fetchall():
        uid = u["id"]
        if request.form.get(f"udelete_{uid}"):
            if uid == me["id"]:
                flash("You can't delete your own login.", "error")
                continue
            # Their gifts stay; whoever deletes the login becomes the one who added them.
            db.execute("UPDATE gifts SET created_by = ? WHERE created_by = ?", (me["id"], uid))
            db.execute("DELETE FROM users WHERE id = ?", (uid,))
            flash(f"Deleted the login {u['username']}.", "ok")
            continue
        if f"uperson_{uid}" in request.form:
            link_person(uid, person_id=request.form.get(f"uperson_{uid}") or None)
        if uid != me["id"]:
            db.execute("UPDATE users SET is_admin = ? WHERE id = ?", (1 if request.form.get(f"uadmin_{uid}") else 0, uid))
        new_pw = request.form.get(f"upassword_{uid}", "")
        if new_pw:
            if len(new_pw) < auth.MIN_PASSWORD:
                flash(f"Passwords need at least {auth.MIN_PASSWORD} characters; {u['username']}'s wasn't changed.", "error")
            else:
                from werkzeug.security import generate_password_hash
                db.execute("UPDATE users SET password_hash = ? WHERE id = ?", (generate_password_hash(new_pw), uid))
                flash(f"New password set for {u['username']}.", "ok")
    if request.form.get("new_username"):
        try:
            auth.create_user(request.form["new_username"], request.form.get("new_password", ""),
                             is_admin=bool(request.form.get("new_admin")),
                             person_id=request.form.get("new_person") or None,
                             person_name=request.form.get("new_person_name", ""))
            flash(f"Added the login {request.form['new_username'].strip()}.", "ok")
        except ValueError as e:
            flash(str(e), "error")
    db.commit()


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
            w, h, unit = parse_label_size(request.form.get(f"lwidth_{row_id}", ""),
                                          request.form.get(f"lheight_{row_id}", ""),
                                          request.form.get(f"lunit_{row_id}"))
        except ValueError as e:
            flash(str(e), "error")
            continue
        db.execute("UPDATE label_sizes SET name = ?, width = ?, height = ?, unit = ? WHERE id = ?",
                   (request.form[key].strip() or f"{w} × {h} {unit}", w, h, unit, row_id))
    if request.form.get("new_width") and request.form.get("new_height"):
        try:
            new_id = add_label_size(request.form["new_width"], request.form["new_height"],
                                    request.form.get("new_unit"), request.form.get("new_name", ""))
            if request.form.get("new_default"):
                default_id = str(new_id)
        except ValueError as e:
            flash(str(e), "error")
    if default_id and default_id.isdigit():
        db.execute("UPDATE label_sizes SET is_default = (id = ?)", (int(default_id),))
    db.commit()
    flash("Label sizes saved.", "ok")
