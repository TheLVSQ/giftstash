"""Who can see which gift.

A login sees a gift when:
  * its person is the giver ("Luke"), or is in the group that gives it ("Mom & Dad"), or
  * the gift was shared with it, or
  * it added the gift (so gifts "from" a kid or Santa, who have no login, aren't lost).
And never a gift whose recipient is its own person, unless it added that gift itself,
so a gift for you stays a surprise.

Labels follow their gifts: a label is usable if you can see at least one gift on it
(or it has none).
"""
from flask import abort, g

from .db import get_db


def current_user():
    return getattr(g, "user", None)


def visible(alias="g"):
    """SQL condition: the current login may see gift row `alias`. Only ints are interpolated."""
    user = current_user()
    if user is None:
        return "0"
    uid = int(user["id"])
    pid = int(user["person_id"]) if user["person_id"] is not None else None
    parts = [f"{alias}.created_by = {uid}",
             f"{alias}.id IN (SELECT gift_id FROM gift_shares WHERE user_id = {uid})"]
    if pid is not None:
        parts += [f"{alias}.giver_id = {pid}",
                  f"{alias}.giver_id IN (SELECT group_id FROM group_members WHERE person_id = {pid})"]
    cond = "(" + " OR ".join(parts) + ")"
    if pid is not None:
        cond += f" AND ({alias}.recipient_id IS NULL OR {alias}.recipient_id != {pid} OR {alias}.created_by = {uid})"
    return f"({cond})"


def label_access(label_id):
    """(exists, visible_gifts, hidden_gifts) for a label."""
    db = get_db()
    if not db.execute("SELECT 1 FROM boxes WHERE id = ?", (label_id,)).fetchone():
        return False, 0, 0
    row = db.execute(
        f"SELECT COALESCE(SUM({visible('g')}), 0), COUNT(*) FROM gifts g WHERE g.box_id = ?", (label_id,)
    ).fetchone()
    return True, row[0], row[1] - row[0]


def require_label(label_id):
    """404 unless the label exists and you can see a gift on it (or it's empty)."""
    exists, seen, hidden = label_access(label_id)
    if not exists or (hidden and not seen):
        abort(404)
    return seen, hidden


def require_admin():
    user = current_user()
    if user is None or not user["is_admin"]:
        abort(403)
