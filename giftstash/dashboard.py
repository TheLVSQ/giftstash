"""Who's getting what, from whom, and what it all cost."""
from collections import defaultdict
from datetime import date, timedelta

from flask import Blueprint, render_template, request

from .access import visible
from .db import SPENT_STATUSES, STATUSES, get_db
from .views import current_season

bp = Blueprint("dashboard", __name__)

NOBODY = {"id": None, "name": "(not set)", "color": "#9ca3af", "budget_cents": None}


@bp.route("/")
def index():
    db = get_db()
    season = int(request.args.get("season") or current_season())
    vis = visible("g")  # every number here counts only gifts you can see
    gifts = db.execute(f"SELECT * FROM gifts g WHERE season = ? AND {vis}", (season,)).fetchall()
    people = {p["id"]: dict(p) for p in db.execute("SELECT * FROM people")}
    sizes = db.execute("SELECT * FROM size_categories ORDER BY sort_order, name").fetchall()
    seasons = [r[0] for r in db.execute(f"SELECT DISTINCT season FROM gifts g WHERE {vis} ORDER BY season DESC")]
    if season not in seasons:
        seasons.insert(0, season)

    def person(pid):
        return people.get(pid, NOBODY)

    spent = [g for g in gifts if g["status"] in SPENT_STATUSES]
    ideas = [g for g in gifts if g["status"] == "idea"]
    price = lambda g: g["price_cents"] or 0  # noqa: E731

    # Per recipient ------------------------------------------------------
    recipients = {}
    for g in spent:
        p = person(g["recipient_id"])
        r = recipients.setdefault(p["id"], {
            "person": p, "count": 0, "cents": 0,
            "by_size": defaultdict(int), "by_size_cents": defaultdict(int), "givers": defaultdict(int),
        })
        r["count"] += 1
        r["cents"] += price(g)
        r["by_size"][g["size_id"]] += 1
        r["by_size_cents"][g["size_id"]] += price(g)
        r["givers"][g["giver_id"]] += 1
    # People with a budget but nothing bought yet still belong on the board.
    for p in people.values():
        if p["budget_cents"] and not p["archived"] and p["id"] not in recipients:
            recipients[p["id"]] = {"person": p, "count": 0, "cents": 0, "by_size": defaultdict(int),
                                   "by_size_cents": defaultdict(int), "givers": defaultdict(int)}
    rec_list = sorted(recipients.values(), key=lambda r: (r["person"]["id"] is None, r["person"]["name"].lower()))
    max_rec = max([r["cents"] for r in rec_list] + [p["budget_cents"] or 0 for p in people.values()] + [1])

    # Fairness: per size category, who is behind the leader?
    size_cols = [{"id": s["id"], "name": s["name"]} for s in sizes]
    if any(g["size_id"] is None for g in spent):
        size_cols.append({"id": None, "name": "No size"})
    # Compare like with like: by default the biggest group sharing a relation (e.g. "Kid").
    groups = defaultdict(int)
    for r in rec_list:
        if r["person"]["id"] and r["person"].get("relation"):
            groups[r["person"]["relation"].strip().lower()] += 1
    default_group = max(groups, key=groups.get) if groups and max(groups.values()) >= 2 else "all"
    group = request.args.get("group", default_group).lower()
    fair_rows = [r for r in rec_list if r["person"]["id"] and
                 (group == "all" or (r["person"].get("relation") or "").strip().lower() == group)]
    size_max = {c["id"]: max([r["by_size"][c["id"]] for r in fair_rows] + [0]) for c in size_cols}

    # Giver -> recipient matrix -----------------------------------------
    matrix = defaultdict(lambda: {"count": 0, "cents": 0})
    giver_totals = defaultdict(lambda: {"count": 0, "cents": 0})
    for g in spent:
        cell = matrix[(g["giver_id"], g["recipient_id"])]
        cell["count"] += 1
        cell["cents"] += price(g)
        giver_totals[g["giver_id"]]["count"] += 1
        giver_totals[g["giver_id"]]["cents"] += price(g)
    giver_ids = sorted(giver_totals, key=lambda i: (i is None, person(i)["name"].lower()))
    givers = [{"person": person(i), **giver_totals[i]} for i in giver_ids]
    max_giver = max([gv["cents"] for gv in givers] + [1])

    # Stores, weeks, statuses ------------------------------------------
    stores = defaultdict(lambda: {"count": 0, "cents": 0})
    for g in spent:
        s = stores[(g["store"] or "(not set)").strip()]
        s["count"] += 1
        s["cents"] += price(g)
    store_list = sorted(stores.items(), key=lambda kv: -kv[1]["cents"])
    max_store = max([v["cents"] for _, v in store_list] + [1])

    weeks = defaultdict(int)
    for g in spent:
        if g["purchased_on"]:
            d = date.fromisoformat(g["purchased_on"])
            monday = d - timedelta(days=d.weekday())
            weeks[monday] += price(g)
    week_list = sorted(weeks.items())
    max_week = max([c for _, c in week_list] + [1])

    status_counts = {k: 0 for k, _ in STATUSES}
    for g in gifts:
        status_counts[g["status"]] = status_counts.get(g["status"], 0) + 1

    today = date.today()
    soon = (today + timedelta(days=14)).isoformat()
    returns_due = db.execute(
        f"""SELECT g.id, g.title, g.return_by, g.store, p.name AS recipient FROM gifts g
           LEFT JOIN people p ON p.id = g.recipient_id
           WHERE g.season = ? AND g.return_by IS NOT NULL AND g.return_by >= ? AND g.return_by <= ?
             AND g.status != 'given' AND {vis} ORDER BY g.return_by""",
        (season, today.isoformat(), soon),
    ).fetchall()
    not_arrived = db.execute(
        f"""SELECT g.id, g.title, g.store, g.purchased_on, g.tracking_number, p.name AS recipient
           FROM gifts g LEFT JOIN people p ON p.id = g.recipient_id
           WHERE g.season = ? AND g.status = 'ordered' AND {vis} ORDER BY g.purchased_on""",
        (season,),
    ).fetchall()
    unprinted = db.execute(
        f"SELECT COUNT(DISTINCT b.id) FROM boxes b JOIN gifts g ON g.box_id = b.id "
        f"WHERE b.season = ? AND b.label_printed_at IS NULL AND {vis}", (season,)
    ).fetchone()[0]

    total = sum(price(g) for g in spent)
    budget_total = sum(p["budget_cents"] or 0 for p in people.values() if not p["archived"])
    kpis = {
        "total": total,
        "count": len(spent),
        "avg": total // len(spent) if spent else 0,
        "ideas": len(ideas),
        "ideas_cents": sum(price(g) for g in ideas),
        "budget": budget_total,
        "remaining": budget_total - total if budget_total else None,
        "unprinted": unprinted,
    }
    days_left = (date(season, 12, 25) - today).days

    return render_template(
        "dashboard.html", season=season, seasons=seasons, kpis=kpis, recipients=rec_list,
        max_rec=max_rec, size_cols=size_cols, size_max=size_max, fair_rows=fair_rows,
        groups=sorted(groups), group=group, matrix=matrix, givers=givers,
        max_giver=max_giver, rec_people=[r["person"] for r in rec_list if r["count"]],
        stores=store_list, max_store=max_store, weeks=week_list, max_week=max_week,
        status_counts=status_counts, returns_due=returns_due, not_arrived=not_arrived,
        days_left=days_left, has_data=bool(gifts),
    )
