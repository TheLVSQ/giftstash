"""People, groups ("Mom & Dad") and which login is which person (see access.py)."""
from .db import get_db


def add_person(name, relation=None, budget_cents=None, color=None, is_group=False):
    """Insert a person or group. Raises sqlite3.IntegrityError on a duplicate name. Caller commits."""
    return get_db().execute(
        "INSERT INTO people(name, relation, budget_cents, color, is_group) VALUES (?, ?, ?, ?, ?)",
        (name, relation, budget_cents, color, 1 if is_group else 0),
    ).lastrowid


def link_person(uid, person_id=None, person_name=""):
    """Say which person a login is (an existing id, or a person found/created by name). Caller commits.

    A person linked to a login can't be a group, so nobody can turn "Luke" into a group to join it.
    """
    db = get_db()
    pid = None
    name = (person_name or "").strip()
    if person_id not in (None, ""):
        row = db.execute("SELECT id FROM people WHERE id = ? AND is_group = 0", (int(person_id),)).fetchone()
        pid = row["id"] if row else None
    elif name:
        row = db.execute("SELECT id, is_group FROM people WHERE name = ?", (name,)).fetchone()
        if row and row["is_group"]:
            raise ValueError(f"{name} is a group; a login has to be one person.")
        pid = row["id"] if row else add_person(name)
    if pid is not None:
        db.execute("UPDATE users SET person_id = NULL WHERE person_id = ? AND id != ?", (pid, uid))
    db.execute("UPDATE users SET person_id = ? WHERE id = ?", (pid, uid))
    return pid


def set_members(group_id, person_ids):
    db = get_db()
    db.execute("DELETE FROM group_members WHERE group_id = ?", (group_id,))
    db.executemany(
        "INSERT OR IGNORE INTO group_members(group_id, person_id) "
        "SELECT ?, id FROM people WHERE id = ? AND is_group = 0 AND id != ?",
        [(group_id, int(p), group_id) for p in person_ids],
    )


def members_by_group():
    """{group_id: [person rows]}"""
    out = {}
    for r in get_db().execute("SELECT m.group_id, p.id, p.name FROM group_members m "
                              "JOIN people p ON p.id = m.person_id ORDER BY p.name"):
        out.setdefault(r["group_id"], []).append(r)
    return out
