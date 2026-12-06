"""`flask --app wsgi demo-data`: fill an empty install with made-up sample gifts."""
import random
from datetime import date, timedelta
from pathlib import Path

import click
from flask import current_app

from werkzeug.security import generate_password_hash

from .db import create_box, get_db, get_settings, now_iso
from .people import set_members

# Only used with --with-demo-login, for trying the app out. Never on a real install.
DEMO_USER = "demo"
DEMO_PASSWORD = "demo-password-123"

PEOPLE = [("Ava", "Kid", 25000, "#c0392b"), ("Ben", "Kid", 25000, "#2f6db5"), ("Cora", "Kid", 25000, "#7b4fb3"),
          ("Grandma June", "Grandparent", 8000, "#b7791f"), ("Mom", None, None, "#c2477b"),
          ("Dad", None, None, "#2b8a8a")]
# Groups of givers and who's in them. Everyone in a group sees the gifts it gives.
GROUPS = [("Mom & Dad", "#1e6b45", ("Mom", "Dad")), ("Santa", "#6b7280", ("Mom", "Dad"))]
GIFTS = [
    ("Telescope", "Ava", "Mom & Dad", "Big gift", 12999, "Target"),
    ("Art set", "Ava", "Ben", "Medium gift", 2499, "Amazon"),
    ("Fuzzy socks", "Ava", "Santa", "Stocking stuffer", 799, "Target"),
    ("Lip balm trio", "Ava", "Santa", "Stocking stuffer", 599, "Walmart"),
    ("Bike helmet", "Ben", "Mom & Dad", "Big gift", 5999, "REI"),
    ("Card game", "Ben", "Cora", "Small gift", 1499, "Amazon"),
    ("Yo-yo", "Ben", "Santa", "Stocking stuffer", 499, "Amazon"),
    ("Science kit", "Ben", "Santa", "Medium gift", 3499, "Amazon"),
    ("Dollhouse", "Cora", "Mom & Dad", "Big gift", 8999, "Costco"),
    ("Puzzle", "Cora", "Ava", "Small gift", 1299, "Target"),
    ("Stickers", "Cora", "Santa", "Stocking stuffer", 399, "Etsy"),
    ("Cookbook", "Grandma June", "Mom & Dad", "Medium gift", 2899, "Local shop"),
]


@click.command("demo-data")
@click.option("--with-demo-login", is_flag=True,
              help=f"Also create the owner account {DEMO_USER!r} / {DEMO_PASSWORD!r} if none exists.")
def demo_data(with_demo_login):
    db = get_db()
    if db.execute("SELECT COUNT(*) FROM gifts").fetchone()[0]:
        raise click.ClickException("There are already gifts here; demo data is only for an empty install.")
    season = int(get_settings()["season"])
    for name, rel, budget, color in PEOPLE:
        db.execute("INSERT OR IGNORE INTO people(name, relation, budget_cents, color) VALUES (?, ?, ?, ?)",
                   (name, rel, budget, color))
    for name, color, _members in GROUPS:
        db.execute("INSERT OR IGNORE INTO people(name, color, is_group) VALUES (?, ?, 1)", (name, color))
    people = {r["name"]: r["id"] for r in db.execute("SELECT id, name FROM people")}
    for name, _color, members in GROUPS:
        set_members(people[name], [people[m] for m in members])
    if with_demo_login and not db.execute("SELECT 1 FROM users").fetchone():
        db.execute("INSERT INTO users(username, password_hash, person_id, is_admin, created_at) VALUES (?, ?, ?, 1, ?)",
                   (DEMO_USER, generate_password_hash(DEMO_PASSWORD), people["Mom"], now_iso()))
        (Path(current_app.config["DATA_DIR"]) / "setup-code.txt").unlink(missing_ok=True)
        click.echo(f"Created demo login {DEMO_USER} / {DEMO_PASSWORD} (as \"Mom\"). Change it in Settings if you keep this data.")
    creator = db.execute("SELECT MIN(id) FROM users").fetchone()[0]
    db.commit()
    sizes = {r["name"]: r["id"] for r in db.execute("SELECT id, name FROM size_categories")}
    locs = [r["id"] for r in db.execute("SELECT id FROM locations")]
    statuses = ["ordered", "arrived", "arrived", "wrapped"]
    shared = None
    for i, (title, to, frm, size, cents, store) in enumerate(GIFTS):
        bought = date(season, 11, 15) + timedelta(days=random.randint(0, 25))
        stamp = now_iso()
        loc = random.choice(locs)
        # Most arrived gifts have their own label; the two stocking stuffers for Ava share one.
        label = None
        if title in ("Fuzzy socks", "Lip balm trio"):
            shared = shared or create_box(season, location_id=loc)
            label = shared
        elif statuses[i % 4] != "ordered" and i % 3:
            label = create_box(season, location_id=loc)
        db.execute(
            """INSERT INTO gifts(season, title, recipient_id, giver_id, status, size_id, store, purchased_on,
               price_cents, box_id, location_id, created_at, updated_at, created_by)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (season, title, people[to], people[frm], statuses[i % 4], sizes.get(size), store,
             bought.isoformat(), cents, label, loc, stamp, stamp, creator),
        )
    db.execute("INSERT INTO gifts(season, title, recipient_id, giver_id, status, price_cents, created_at, updated_at, "
               "created_by) VALUES (?, 'Roller skates', ?, ?, 'idea', 4999, ?, ?, ?)",
               (season, people["Cora"], people["Mom & Dad"], now_iso(), now_iso(), creator))
    db.commit()
    labels = db.execute("SELECT COUNT(*) FROM boxes").fetchone()[0]
    click.echo(f"Added {len(GIFTS) + 1} sample gifts and {labels} labels to {current_app.config['DATABASE']}")
