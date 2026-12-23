import io
import re

import pytest

from giftstash import create_app

PASSWORD = "correct horse battery"


@pytest.fixture()
def app(tmp_path):
    from giftstash import auth
    auth._fails.clear()
    return create_app({"DATA_DIR": str(tmp_path), "TESTING": True})


@pytest.fixture()
def client(app):
    return app.test_client()


def csrf(client, path="/login"):
    html = client.get(path).get_data(as_text=True)
    return re.search(r'name="csrf_token" value="([^"]+)"', html).group(1)


def setup_owner(app, client):
    code = (app.config["DATA_DIR"] + "/setup-code.txt")
    code = open(code).read().strip()
    token = csrf(client, "/setup")
    r = client.post("/setup", data={"csrf_token": token, "setup_code": code, "username": "owner",
                                    "password": PASSWORD, "password2": PASSWORD})
    assert r.status_code == 302
    return token


@pytest.fixture()
def authed(app, client):
    setup_owner(app, client)
    return client


def tok(client):
    with client.session_transaction() as s:
        return s["csrf_token"]


# --- auth -----------------------------------------------------------------

def test_fresh_install_redirects_to_setup(client):
    assert client.get("/").headers["Location"].endswith("/setup")


def test_setup_rejects_wrong_code(client):
    token = csrf(client, "/setup")
    r = client.post("/setup", data={"csrf_token": token, "setup_code": "NOPE", "username": "x",
                                    "password": PASSWORD, "password2": PASSWORD})
    assert b"setup code is not right" in r.data


def test_setup_locked_after_owner_exists(app, client):
    setup_owner(app, client)
    client.post("/logout", data={"csrf_token": tok(client)})
    r = client.get("/setup")
    assert r.status_code == 302 and r.headers["Location"].endswith("/login")
    r = client.post("/setup", data={"csrf_token": csrf(client), "setup_code": "X", "username": "evil",
                                    "password": PASSWORD, "password2": PASSWORD})
    assert r.status_code == 302 and r.headers["Location"].endswith("/login")


@pytest.mark.parametrize("path", ["/", "/gifts", "/gifts/new", "/boxes", "/labels", "/people",
                                  "/settings", "/export/gifts.csv", "/receipts/1", "/b/sometoken",
                                  "/labels/print?box=1", "/labels/1", "/gifts/1", "/labels/1/image.png",
                                  "/tags/print?gift=1", "/tags/1/image.png"])
def test_every_page_needs_login(app, client, path):
    setup_owner(app, client)
    client.post("/logout", data={"csrf_token": tok(client)})
    r = client.get(path)
    assert r.status_code == 302
    assert "/login" in r.headers["Location"]


SIGNED_IN_PAGES = ["/", "/gifts", "/gifts?sort=label", "/gifts/new", "/gifts/new?box_id=1", "/labels", "/people",
                   "/settings", "/export/gifts.csv"]


def add_gift(client, title, **extra):
    r = client.post("/gifts/new", data={"csrf_token": tok(client), "title": title, "status": "arrived", **extra})
    assert r.status_code == 302, r.get_data(as_text=True)
    return int(r.headers["Location"].rsplit("/", 1)[1])


def print_label(client, gift_id):
    """Press "Print label" on the gift page; returns the label id."""
    r = client.post(f"/gifts/{gift_id}/label", data={"csrf_token": tok(client)})
    assert r.status_code == 302 and "/labels/print?" in r.headers["Location"]
    return int(re.search(r"box=(\d+)", r.headers["Location"]).group(1))


def label_rows(app):
    with app.app_context():
        from giftstash.db import get_db
        return get_db().execute("SELECT * FROM boxes ORDER BY id").fetchall()


@pytest.mark.parametrize("with_label", [False, True])
@pytest.mark.parametrize("path", SIGNED_IN_PAGES)
def test_every_page_renders_signed_in(authed, path, with_label):
    if with_label:
        print_label(authed, add_gift(authed, "Kite"))
    r = authed.get(path)
    assert r.status_code == 200, path


def test_gift_and_label_pages_render(authed):
    gift = add_gift(authed, "Kite")
    assert b"Print label" in authed.get(f"/gifts/{gift}").data
    label = print_label(authed, gift)
    for path in (f"/gifts/{gift}", f"/gifts/{gift}/edit", f"/labels/{label}", f"/labels/print?box={label}"):
        assert authed.get(path).status_code == 200, path


def test_old_boxes_address_redirects(authed):
    r = authed.get("/boxes")
    assert r.status_code == 301 and r.headers["Location"].endswith("/labels")


def test_no_label_until_printed_and_printing_twice_reuses_it(app, authed):
    gift = add_gift(authed, "Kite")
    assert label_rows(app) == []
    first = print_label(authed, gift)
    assert print_label(authed, gift) == first
    assert len(label_rows(app)) == 1


def test_labels_page_prints_ticked_gifts_once_per_label(app, authed):
    a, b = add_gift(authed, "Socks"), add_gift(authed, "Lip balm")
    shared = print_label(authed, a)
    authed.post(f"/gifts/{b}/edit", data={"csrf_token": tok(authed), "title": "Lip balm", "status": "arrived",
                                          "label_id": shared})
    c = add_gift(authed, "Kite")
    r = authed.post("/labels/prepare", data={"csrf_token": tok(authed), "gift": [a, b, c], "custom": "1",
                                             "show_code": "1"})
    assert r.status_code == 302
    ids = re.findall(r"box=(\d+)", r.headers["Location"])
    assert len(ids) == 2 and int(ids[0]) == shared
    html = authed.get(r.headers["Location"]).get_data(as_text=True)
    assert html.count('class="label"') == 2


def test_shared_label_scan_lists_gifts_and_single_scan_opens_gift(app, authed):
    a, b = add_gift(authed, "Socks"), add_gift(authed, "Lip balm")
    label = print_label(authed, a)
    token = label_rows(app)[0]["token"]
    assert authed.get(f"/b/{token}").headers["Location"] == f"/gifts/{a}"
    authed.post(f"/gifts/{b}/edit", data={"csrf_token": tok(authed), "title": "Lip balm", "status": "arrived",
                                          "label_id": label})
    assert authed.get(f"/b/{token}").headers["Location"] == f"/labels/{label}"
    page = authed.get(f"/labels/{label}").get_data(as_text=True)
    assert "Socks" in page and "Lip balm" in page


def box_ids(app):
    with app.app_context():
        from giftstash.db import get_db
        return {r["title"]: r["box_id"] for r in get_db().execute("SELECT title, box_id FROM gifts")}


def test_new_gift_can_share_a_label_with_a_gift_that_has_none(app, authed):
    a = add_gift(authed, "Socks")
    form = authed.get("/gifts/new").get_data(as_text=True)
    assert f'value="g{a}"' in form and "Socks" in form       # listed before any label exists
    add_gift(authed, "Lip balm", label_id=f"g{a}")
    ids = box_ids(app)
    assert ids["Socks"] and ids["Socks"] == ids["Lip balm"] and len(label_rows(app)) == 1


def test_editing_onto_an_unlabelled_gift_keeps_your_printed_label(app, authed):
    a, b = add_gift(authed, "Socks"), add_gift(authed, "Lip balm")
    label = print_label(authed, a)
    edit = authed.get(f"/gifts/{a}/edit").get_data(as_text=True)
    assert f'value="g{b}"' in edit and f'value="g{a}"' not in edit
    authed.post(f"/gifts/{a}/edit", data={"csrf_token": tok(authed), "title": "Socks", "status": "arrived",
                                          "label_id": f"g{b}"})
    assert box_ids(app) == {"Socks": label, "Lip balm": label} and len(label_rows(app)) == 1


def test_combine_ticked_gifts_keeps_the_printed_label(app, authed):
    a, b, c = add_gift(authed, "Socks"), add_gift(authed, "Lip balm"), add_gift(authed, "Kite")
    print_label(authed, b)
    printed = print_label(authed, c)
    with app.app_context():
        from giftstash.db import get_db
        get_db().execute("UPDATE boxes SET label_printed_at = '2026-12-01' WHERE id = ?", (printed,))
        get_db().commit()
    r = authed.post("/labels/combine", data={"csrf_token": tok(authed), "gift": [a, b, c]})
    assert r.status_code == 302 and "/labels?" in r.headers["Location"]
    assert set(box_ids(app).values()) == {printed} and [x["id"] for x in label_rows(app)] == [printed]


def test_combine_warns_when_a_printed_label_goes(app, authed):
    a, b = add_gift(authed, "Socks"), add_gift(authed, "Lip balm")
    la, lb = print_label(authed, a), print_label(authed, b)
    with app.app_context():
        from giftstash.db import get_db
        get_db().execute("UPDATE boxes SET label_printed_at = '2026-12-01'")
        get_db().commit()
    r = authed.post("/labels/combine", data={"csrf_token": tok(authed), "box": [la, lb], "preview": "1",
                                             "size": "1", "custom": "1", "show_code": "1"})
    assert "/labels/print?" in r.headers["Location"] and f"box={la}" in r.headers["Location"]
    html = authed.get(r.headers["Location"]).get_data(as_text=True)
    assert "opens nothing" in html and html.count('class="label"') == 1
    assert "Combine into one label" not in html


def test_preview_offers_combine_for_several_labels(authed):
    la, lb = print_label(authed, add_gift(authed, "Socks")), print_label(authed, add_gift(authed, "Kite"))
    assert "Combine into one label" in authed.get(f"/labels/print?box={la}&box={lb}").get_data(as_text=True)


def test_combine_needs_two_gifts(app, authed):
    a = add_gift(authed, "Socks")
    r = authed.post("/labels/combine", data={"csrf_token": tok(authed), "gift": [a]}, follow_redirects=True)
    assert "two or more" in r.get_data(as_text=True) and label_rows(app) == []


def test_label_goes_when_its_last_gift_leaves(app, authed):
    a, b = add_gift(authed, "Socks"), add_gift(authed, "Lip balm")
    label = print_label(authed, a)
    authed.post(f"/gifts/{b}/edit", data={"csrf_token": tok(authed), "title": "Lip balm", "status": "arrived",
                                          "label_id": label})
    # Editing a without touching its label keeps it on the shared label.
    authed.post(f"/gifts/{a}/edit", data={"csrf_token": tok(authed), "title": "Socks!", "status": "arrived",
                                          "label_id": label})
    assert len(label_rows(app)) == 1
    authed.post(f"/gifts/{a}/delete", data={"csrf_token": tok(authed)})
    assert len(label_rows(app)) == 1          # b is still on it
    # "Its own label" for a gift that's alone on its label keeps that label.
    authed.post(f"/gifts/{b}/edit", data={"csrf_token": tok(authed), "title": "Lip balm", "status": "arrived",
                                          "label_id": ""})
    assert len(label_rows(app)) == 1
    authed.post(f"/gifts/{b}/delete", data={"csrf_token": tok(authed)})
    assert label_rows(app) == []


def test_scan_then_login_lands_on_gift(app, client):
    setup_owner(app, client)
    gift = add_gift(client, "Kite")
    print_label(client, gift)
    token = label_rows(app)[0]["token"]
    t = tok(client)
    client.post("/logout", data={"csrf_token": t})
    r = client.get(f"/b/{token}")
    assert f"next=/b/{token}" in r.headers["Location"]
    r = client.post("/login", data={"csrf_token": csrf(client), "username": "owner",
                                    "password": PASSWORD, "next": f"/b/{token}"})
    assert r.headers["Location"] == f"/b/{token}"
    assert client.get(f"/b/{token}").headers["Location"] == f"/gifts/{gift}"


def test_login_ignores_offsite_next(app, client):
    setup_owner(app, client)
    client.post("/logout", data={"csrf_token": tok(client)})
    r = client.post("/login", data={"csrf_token": csrf(client), "username": "owner",
                                    "password": PASSWORD, "next": "//evil.example.com/x"})
    assert r.headers["Location"] == "/"


def test_login_throttle(app, client):
    setup_owner(app, client)
    client.post("/logout", data={"csrf_token": tok(client)})
    for _ in range(5):
        client.post("/login", data={"csrf_token": csrf(client), "username": "owner", "password": "bad"})
    r = client.post("/login", data={"csrf_token": csrf(client), "username": "owner", "password": PASSWORD})
    assert b"Too many attempts" in r.data


def test_post_without_csrf_is_rejected(authed):
    assert authed.post("/people", data={"name": "Mallory"}).status_code == 400


# --- gifts, boxes, receipts, labels ---------------------------------------

def add_person(client, name, budget=""):
    client.post("/people", data={"csrf_token": tok(client), "name": name, "budget": budget})


def test_full_flow(app, authed, monkeypatch):
    c = authed
    from giftstash import labels
    encoded = []
    real_qr = labels.qr_svg
    monkeypatch.setattr(labels, "qr_svg", lambda data: encoded.append(data) or real_qr(data))
    add_person(c, "Ava", "200")
    add_person(c, "Ben", "150")
    add_person(c, "Santa")
    with app.app_context():
        from giftstash.db import get_db
        ids = {r["name"]: r["id"] for r in get_db().execute("SELECT id, name FROM people")}
        sizes = {r["name"]: r["id"] for r in get_db().execute("SELECT id, name FROM size_categories")}
    r = c.post("/gifts/new", data={
        "csrf_token": tok(c), "title": "Telescope", "recipient_id": ids["Ava"], "giver_id": ids["Ben"],
        "size_id": sizes["Big gift"], "status": "arrived", "price": "$129.99", "store": "Target",
        "purchased_on": "2026-11-28", "location_id": "1",
        "receipts": (io.BytesIO(b"%PDF-1.4 test"), "receipt.pdf"),
    }, content_type="multipart/form-data")
    assert r.status_code == 302
    gift_url = r.headers["Location"]
    page = c.get(gift_url).get_data(as_text=True)
    assert "Telescope" in page and "$129.99" in page and "receipt.pdf" in page

    print_label(c, int(gift_url.rsplit("/", 1)[1]))
    with app.app_context():
        from giftstash.db import get_db
        db = get_db()
        box = db.execute("SELECT * FROM boxes").fetchone()
        receipt_id = db.execute("SELECT id FROM receipts").fetchone()[0]
    assert box["code"] == "BOX-001"

    # Receipt served only to the owner, with a safe content type.
    r = c.get(f"/receipts/{receipt_id}")
    assert r.status_code == 200 and r.mimetype == "application/pdf"

    # Bad upload type is skipped.
    c.post(gift_url.replace("/gifts/", "/gifts/") + "/receipts",
           data={"csrf_token": tok(c), "receipts": (io.BytesIO(b"<svg/>"), "x.svg")},
           content_type="multipart/form-data")
    with app.app_context():
        from giftstash.db import get_db
        assert get_db().execute("SELECT COUNT(*) FROM receipts").fetchone()[0] == 1

    # Dashboard shows the spend and fairness table.
    dash = c.get("/").get_data(as_text=True)
    assert "$129.99" in dash and "Fairness check" in dash and "Who gives what" in dash

    # Label: QR points at BASE_URL/b/<token>, and the label shows no gift or name.
    c.post("/settings", data={"csrf_token": tok(c), "section": "general", "season": "2026",
                              "base_url": "http://192.168.1.50:8000/", "box_prefix": "BOX",
                              "login_title": "Storage Inventory", "currency": "$"})
    html = c.get(f"/labels/print?box={box['id']}").get_data(as_text=True)
    assert encoded == [f"http://192.168.1.50:8000/b/{box['token']}"]
    sheet = html.split('class="sheet"')[1]
    assert "Telescope" not in sheet and "Ava" not in sheet
    assert "BOX-001" in sheet and "<svg" in sheet
    assert "@page { size: 3.0in 2.0in" in html

    # CSV export
    csv_text = c.get("/export/gifts.csv").get_data(as_text=True)
    assert "Telescope" in csv_text and "$129.99" in csv_text


# --- printer apps: copy + picture, and label sizes on a phone -------------------

def png_size(data):
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    return int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big")


def size_id(app, name):
    with app.app_context():
        from giftstash.db import get_db
        return get_db().execute("SELECT id FROM label_sizes WHERE name = ?", (name,)).fetchone()[0]


def test_label_image_is_a_300dpi_png_of_the_right_size(app, authed, monkeypatch):
    from giftstash import label_image
    encoded = []
    real_make = label_image.segno.make
    monkeypatch.setattr(label_image.segno, "make", lambda data, **kw: encoded.append(data) or real_make(data, **kw))
    label = print_label(authed, add_gift(authed, "Kite"))
    token = label_rows(app)[0]["token"]
    for name, dims in (("3 × 2 in", (900, 600)), ("4 × 6 in (shipping)", (1200, 1800)), ("62 × 29 mm", (732, 343))):
        r = authed.get(f"/labels/{label}/image.png?size={size_id(app, name)}")
        assert r.status_code == 200 and r.mimetype == "image/png"
        assert png_size(r.data) == dims, name
    assert encoded and all(e.endswith(f"/b/{token}") for e in encoded)
    assert authed.get("/labels/999/image.png").status_code == 404


def test_print_sheet_has_copy_tools_and_one_page_per_label(app, authed):
    a, b = add_gift(authed, "Kite"), add_gift(authed, "Ball")
    la, lb = print_label(authed, a), print_label(authed, b)
    html = authed.get(f"/labels/print?box={la}&box={lb}").get_data(as_text=True)
    assert html.count('class="label-item"') == 2
    assert 'data-copy="BOX-001"' in html and f"/labels/{la}/image.png" in html
    # The copy tools are screen-only; the printed sheet still shows no gift.
    sheet = html.split('class="sheet"')[1]
    assert "Kite" not in sheet and "Ball" not in sheet


def test_add_label_size_from_labels_page(app, authed):
    gift = add_gift(authed, "Kite")
    r = authed.post("/labels/sizes", data={"csrf_token": tok(authed), "size_width": "50", "size_height": "30",
                                           "size_unit": "mm", "gift": [gift]})
    assert r.status_code == 302
    new_id = size_id(app, "50 × 30 mm")
    assert f"size={new_id}" in r.headers["Location"] and f"gift={gift}" in r.headers["Location"]
    page = authed.get(r.headers["Location"].split("#")[0]).get_data(as_text=True)
    assert f'value="{new_id}" selected' in page and f'value="{gift}" aria-label="Kite" checked' in page
    # Nonsense sizes are refused with a message, nothing added.
    for w, h, unit in (("abc", "2", "in"), ("0.1", "2", "in"), ("3", "2", "mm")):
        authed.post("/labels/sizes", data={"csrf_token": tok(authed), "size_width": w, "size_height": h,
                                           "size_unit": unit}, follow_redirects=True)
    with app.app_context():
        from giftstash.db import get_db
        assert get_db().execute("SELECT COUNT(*) FROM label_sizes").fetchone()[0] == 5


def test_settings_label_sizes_still_save(app, authed):
    sid = size_id(app, "3 × 2 in")
    authed.post("/settings", data={"csrf_token": tok(authed), "section": "label_sizes",
                                   f"lname_{sid}": "Shelf", f"lwidth_{sid}": "3.5", f"lheight_{sid}": "2",
                                   f"lunit_{sid}": "in", "default": str(sid),
                                   "new_width": "2", "new_height": "1", "new_unit": "in", "new_name": ""})
    with app.app_context():
        from giftstash.db import get_db
        db = get_db()
        assert tuple(db.execute("SELECT name, width FROM label_sizes WHERE id = ?", (sid,)).fetchone()) == ("Shelf", 3.5)
        assert db.execute("SELECT 1 FROM label_sizes WHERE name = '2 × 1 in'").fetchone()


def test_money_parsing():
    from giftstash.db import format_money, parse_money
    assert parse_money("$1,234.5") == 123450
    assert parse_money("") is None
    assert format_money(123450) == "$1,234.50"
    with pytest.raises(ValueError):
        parse_money("abc")


# --- logins, groups and who sees what -------------------------------------------

KELLY_PW = "kelly password 1"


def login(client, username, password):
    client.post("/logout", data={"csrf_token": tok(client)}) if client.get("/").status_code == 200 else None
    r = client.post("/login", data={"csrf_token": csrf(client), "username": username, "password": password})
    assert r.status_code == 302 and "/login" not in r.headers["Location"], f"login {username} failed"


def ids_by_name(app):
    with app.app_context():
        from giftstash.db import get_db
        return {r["name"]: r["id"] for r in get_db().execute("SELECT id, name FROM people")}


@pytest.fixture()
def family(app, client):
    """Luke (admin, set up first) and Kelly logins; Mom & Dad group; kids Ava and West."""
    code = open(app.config["DATA_DIR"] + "/setup-code.txt").read().strip()
    t = csrf(client, "/setup")
    client.post("/setup", data={"csrf_token": t, "setup_code": code, "username": "luke", "person_name": "Luke",
                                "password": PASSWORD, "password2": PASSWORD})
    for name in ("Kelly", "Ava", "West"):
        add_person(client, name)
    ids = ids_by_name(app)
    client.post("/people", data={"csrf_token": tok(client), "name": "Mom & Dad", "is_group": "1",
                                 "member": [ids["Luke"], ids["Kelly"]]})
    client.post("/people", data={"csrf_token": tok(client), "name": "Santa"})
    client.post("/settings", data={"csrf_token": tok(client), "section": "logins", "new_username": "kelly",
                                   "new_password": KELLY_PW, "new_person": ids["Kelly"]})
    return ids_by_name(app)


def gift(client, title, to, frm, **extra):
    return add_gift(client, title, recipient_id=to, giver_id=frm, **extra)


def test_setup_links_first_login_to_a_person(app, family):
    with app.app_context():
        from giftstash.db import get_db
        rows = {r["username"]: r for r in get_db().execute("SELECT * FROM users")}
    assert rows["luke"]["is_admin"] == 1 and rows["luke"]["person_id"] == family["Luke"]
    assert rows["kelly"]["is_admin"] == 0 and rows["kelly"]["person_id"] == family["Kelly"]


def test_each_login_sees_only_gifts_it_gives(app, client, family):
    f = family
    group = gift(client, "Bike", f["West"], f["Mom & Dad"], price="100")
    solo = gift(client, "Book", f["Ava"], f["Luke"], price="10")
    for_kelly = gift(client, "Necklace", f["Kelly"], f["Mom & Dad"], price="50")
    santa = gift(client, "Socks", f["Ava"], f["Santa"])
    shared = gift(client, "Puzzle", f["Ava"], f["Luke"], share=[2])
    for g_id in (group, solo, for_kelly, santa, shared):
        print_label(client, g_id)

    login(client, "kelly", KELLY_PW)
    seen = {g_id: client.get(f"/gifts/{g_id}").status_code for g_id in (group, solo, for_kelly, santa, shared)}
    assert seen == {group: 200, solo: 404, for_kelly: 404, santa: 404, shared: 200}
    listing = client.get("/gifts").get_data(as_text=True)
    assert "Bike" in listing and "Puzzle" in listing
    assert "Book" not in listing and "Necklace" not in listing and "Socks" not in listing
    assert "Necklace" not in client.get("/export/gifts.csv").get_data(as_text=True)
    dash = client.get("/").get_data(as_text=True)
    assert "$100.00" in dash and "$160.00" not in dash and "$150.00" not in dash  # Bike only, not Book/Necklace
    with app.app_context():
        from giftstash.db import get_db
        tokens = {r["title"]: (r["box_id"], r["token"]) for r in get_db().execute(
            "SELECT g.title, g.box_id, b.token FROM gifts g JOIN boxes b ON b.id = g.box_id")}
    # Scanning: the group's label opens the gift; Luke's solo and Kelly's own gift don't exist for her.
    assert client.get(f"/b/{tokens['Bike'][1]}").headers["Location"] == f"/gifts/{group}"
    for title in ("Book", "Necklace"):
        label_id, token = tokens[title]
        assert client.get(f"/b/{token}").status_code == 404
        assert client.get(f"/labels/{label_id}").status_code == 404
        assert client.get(f"/labels/{label_id}/image.png").status_code == 404
        assert client.get(f"/labels/print?box={label_id}").status_code == 404

    # Kelly's own gift for Luke stays hidden from Luke.
    watch = gift(client, "Watch", f["Luke"], f["Kelly"])
    login(client, "luke", PASSWORD)
    assert client.get(f"/gifts/{watch}").status_code == 404
    assert client.get(f"/gifts/{santa}").status_code == 200  # Luke added it


def test_nobody_sees_a_gift_for_themselves_even_if_shared(app, client, family):
    f = family
    g_id = gift(client, "Necklace", f["Kelly"], f["Luke"], share=[2])
    login(client, "kelly", KELLY_PW)
    assert client.get(f"/gifts/{g_id}").status_code == 404


def test_receipts_follow_the_gift(app, client, family):
    f = family
    g_id = add_gift(client, "Book", recipient_id=f["Ava"], giver_id=f["Luke"])
    client.post(f"/gifts/{g_id}/receipts", data={"csrf_token": tok(client),
                "receipts": (io.BytesIO(b"%PDF-1.4"), "r.pdf")}, content_type="multipart/form-data")
    with app.app_context():
        from giftstash.db import get_db
        rid = get_db().execute("SELECT id FROM receipts").fetchone()[0]
    login(client, "kelly", KELLY_PW)
    assert client.get(f"/receipts/{rid}").status_code == 404


def test_cannot_share_a_label_holding_someone_elses_gift(app, client, family):
    f = family
    solo = gift(client, "Book", f["Ava"], f["Luke"])
    label = print_label(client, solo)
    login(client, "kelly", KELLY_PW)
    mine = gift(client, "Ball", f["Ava"], f["Kelly"], label_id=label)
    with app.app_context():
        from giftstash.db import get_db
        assert get_db().execute("SELECT box_id FROM gifts WHERE id = ?", (mine,)).fetchone()[0] is None


def test_only_admins_change_app_settings(app, client, family):
    login(client, "kelly", KELLY_PW)
    r = client.post("/settings", data={"csrf_token": tok(client), "section": "general", "season": "1999"})
    assert r.status_code == 403
    r = client.post("/settings", data={"csrf_token": tok(client), "section": "password", "current": KELLY_PW,
                                       "new": "a brand new one", "new2": "a brand new one"})
    assert r.status_code == 302
    login(client, "kelly", "a brand new one")
    assert "Logins" not in client.get("/settings").get_data(as_text=True)


def test_a_person_with_a_login_cannot_become_a_group(app, client, family):
    f = family
    client.post(f"/people/{f['Luke']}", data={"csrf_token": tok(client), "name": "Luke", "group_form": "1",
                                               "is_group": "1", "member": [f["Kelly"]]})
    with app.app_context():
        from giftstash.db import get_db
        assert get_db().execute("SELECT is_group FROM people WHERE id = ?", (f["Luke"],)).fetchone()[0] == 0


def test_reset_password_command(app, client, family):
    result = app.test_cli_runner().invoke(args=["reset-password", "kelly"])
    assert result.exit_code == 0
    new = result.output.split(": ", 1)[1].split()[0]
    login(client, "kelly", new)


def test_upgrade_from_single_owner_database(tmp_path):
    """A v1 database (one owner) keeps working: owner -> admin login, gifts stay theirs."""
    import sqlite3
    from werkzeug.security import generate_password_hash
    from giftstash.db import SCHEMA_V1
    path = tmp_path / "giftstash.db"
    conn = sqlite3.connect(path)
    conn.executescript(SCHEMA_V1)
    conn.execute("INSERT INTO owner VALUES (1, 'luke', ?, '2026-12-04')", (generate_password_hash(PASSWORD),))
    conn.execute("INSERT INTO people(name) VALUES ('Mom and Dad')")
    conn.execute("INSERT INTO gifts(season, title, giver_id, status, created_at, updated_at) "
                 "VALUES (2026, 'Telescope', 1, 'arrived', 'x', 'x')")
    conn.execute("PRAGMA user_version = 1")
    conn.commit()
    conn.close()
    app = create_app({"DATA_DIR": str(tmp_path), "TESTING": True})
    c = app.test_client()
    login(c, "luke", PASSWORD)
    assert "Telescope" in c.get("/gifts").get_data(as_text=True)
    with app.app_context():
        from giftstash.db import get_db
        db = get_db()
        assert db.execute("PRAGMA user_version").fetchone()[0] == 3
        assert db.execute("SELECT is_admin FROM users WHERE username = 'luke'").fetchone()[0] == 1


def test_editing_a_gift_shared_with_you_keeps_your_access(app, client, family):
    f = family
    g_id = gift(client, "Puzzle", f["Ava"], f["Luke"], share=[2])
    login(client, "kelly", KELLY_PW)
    r = client.post(f"/gifts/{g_id}/edit", data={"csrf_token": tok(client), "title": "Puzzle 1000",
                                                "recipient_id": f["Ava"], "giver_id": f["Luke"], "status": "arrived"})
    assert r.status_code == 302
    assert client.get(f"/gifts/{g_id}").status_code == 200


def test_only_admins_create_groups(app, client, family):
    login(client, "kelly", KELLY_PW)
    client.post("/people", data={"csrf_token": tok(client), "name": "Kelly & Luke", "is_group": "1",
                                 "member": [family["Luke"]]})
    with app.app_context():
        from giftstash.db import get_db
        db = get_db()
        row = db.execute("SELECT id, is_group FROM people WHERE name = 'Kelly & Luke'").fetchone()
        assert row["is_group"] == 0
        assert db.execute("SELECT COUNT(*) FROM group_members WHERE group_id = ?", (row["id"],)).fetchone()[0] == 0


def test_combine_never_moves_or_uses_someone_elses_label(app, client, family):
    f = family
    solo = gift(client, "Book", f["Ava"], f["Luke"])
    lukes = print_label(client, solo)
    login(client, "kelly", KELLY_PW)
    a, b = gift(client, "Ball", f["Ava"], f["Kelly"]), gift(client, "Bat", f["Ava"], f["Kelly"])
    assert client.post("/labels/combine", data={"csrf_token": tok(client), "box": [lukes], "gift": [a, b]}).status_code == 404
    client.post("/labels/combine", data={"csrf_token": tok(client), "gift": [a, b, solo]})
    ids = box_ids(app)
    assert ids["Book"] == lukes and ids["Ball"] == ids["Bat"] != lukes
    assert f'value="g{solo}"' not in client.get("/gifts/new").get_data(as_text=True)


def test_cannot_join_a_hidden_label_through_a_gift_on_it(app, client, family):
    f = family
    bike = gift(client, "Bike", f["West"], f["Mom & Dad"])
    book = gift(client, "Book", f["Ava"], f["Luke"])
    label = print_label(client, bike)
    client.post(f"/gifts/{book}/edit", data={"csrf_token": tok(client), "title": "Book", "status": "arrived",
                                             "recipient_id": f["Ava"], "giver_id": f["Luke"], "label_id": label})
    login(client, "kelly", KELLY_PW)
    mine = gift(client, "Ball", f["Ava"], f["Kelly"], label_id=f"g{bike}")  # Bike she sees; Book she doesn't
    assert box_ids(app)["Ball"] is None


def test_enter_on_labels_page_prints_instead_of_combining(authed):
    add_gift(authed, "Socks")
    html = authed.get("/labels").get_data(as_text=True)
    form = html[html.index('id="print-form"'):]
    first = re.search(r"<button[^>]*>", form).group(0)
    assert "formaction" not in first and 'type="submit"' in first


# --- gift tags --------------------------------------------------------------

def print_tag(client, gift_id):
    """Press "Print gift tag" on the gift page; returns the tag sheet's address."""
    r = client.post(f"/gifts/{gift_id}/tag", data={"csrf_token": tok(client)})
    assert r.status_code == 302 and "/tags/print?" in r.headers["Location"]
    return r.headers["Location"]


def test_gift_tag_shows_to_from_and_the_label_qr(app, client, family):
    f = family
    g_id = gift(client, "Bike", f["West"], f["Mom & Dad"])
    assert "Print gift tag" in client.get(f"/gifts/{g_id}").get_data(as_text=True)
    html = client.get(print_tag(client, g_id)).get_data(as_text=True)
    assert ">West</span>" in html and ">Mom &amp; Dad</span>" in html
    assert "Happy Holidays" in html and html.count('class="tag"') == 1
    rows = label_rows(app)
    assert len(rows) == 1 and rows[0]["label_printed_at"] is None  # a tag doesn't mark the box label printed
    assert client.get(f"/b/{rows[0]['token']}").headers["Location"] == f"/gifts/{g_id}"


def test_gift_tag_without_names_leaves_blank_lines(authed):
    html = authed.get(print_tag(authed, add_gift(authed, "Kite"))).get_data(as_text=True)
    assert html.count("&nbsp;</span>") == 2


def test_gift_tag_greeting_and_size_are_remembered(app, authed):
    g_id = add_gift(authed, "Kite")
    url = print_tag(authed, g_id)
    html = authed.get(url + "&custom=1&greeting=Merry+Christmas&size=4").get_data(as_text=True)
    assert "Merry Christmas" in html and "62 × 29 mm" in html and "size: 62.0mm 29.0mm" in html
    html = authed.get(url).get_data(as_text=True)
    assert "Merry Christmas" in html and "Happy Holidays" not in html
    html = authed.get(url + "&custom=1&greeting=").get_data(as_text=True)
    assert 'class="greeting"' not in html


def test_labels_page_prints_one_tag_per_ticked_gift(app, authed):
    a, b = add_gift(authed, "Socks"), add_gift(authed, "Lip balm")
    shared = print_label(authed, a)
    authed.post(f"/gifts/{b}/edit", data={"csrf_token": tok(authed), "title": "Lip balm", "status": "arrived",
                                          "label_id": shared})
    assert "Print gift tags" in authed.get("/labels").get_data(as_text=True)
    r = authed.post("/labels/tags", data={"csrf_token": tok(authed), "gift": [a, b]})
    assert r.status_code == 302 and "/tags/print?" in r.headers["Location"]
    html = authed.get(r.headers["Location"]).get_data(as_text=True)
    assert html.count('class="tag"') == 2  # a shared label still gets a tag per gift
    r = authed.post("/labels/tags", data={"csrf_token": tok(authed)})
    assert r.headers["Location"].endswith("/labels")
    assert "Tick at least one gift" in authed.get("/labels").get_data(as_text=True)


def test_gift_tags_follow_who_can_see_the_gift(app, client, family):
    f = family
    solo = gift(client, "Book", f["Ava"], f["Luke"])
    for_kelly = gift(client, "Necklace", f["Kelly"], f["Mom & Dad"])
    print_label(client, solo)
    login(client, "kelly", KELLY_PW)
    for g_id in (solo, for_kelly):  # Luke's own gift, and Kelly's surprise
        assert client.get(f"/tags/print?gift={g_id}").status_code == 404
        assert client.post(f"/gifts/{g_id}/tag", data={"csrf_token": tok(client)}).status_code == 404


def test_gift_tag_image_is_a_300dpi_png_of_the_right_size(app, authed, monkeypatch):
    from giftstash import tag_image
    encoded = []
    real_make = tag_image.segno.make
    monkeypatch.setattr(tag_image.segno, "make", lambda data, **kw: encoded.append(data) or real_make(data, **kw))
    g_id = add_gift(authed, "Kite")
    html = authed.get(print_tag(authed, g_id)).get_data(as_text=True)
    assert f"/tags/{g_id}/image.png" in html and "Use a printer app" in html
    token = label_rows(app)[0]["token"]
    for name, dims in (("3 × 2 in", (900, 600)), ("4 × 6 in (shipping)", (1200, 1800)), ("62 × 29 mm", (732, 343))):
        r = authed.get(f"/tags/{g_id}/image.png?size={size_id(app, name)}")
        assert r.status_code == 200 and r.mimetype == "image/png"
        assert png_size(r.data) == dims, name
    assert encoded and all(e.endswith(f"/b/{token}") for e in encoded)
    assert authed.get("/tags/999/image.png").status_code == 404


def test_gift_tag_image_draws_without_system_fonts(app, client, family, monkeypatch):
    """A server with none of the fonts (e.g. a bare Linux box) still gets a tag, in Pillow's own font."""
    from giftstash import tag_image
    monkeypatch.setattr(tag_image, "_font_file", lambda style: None)
    tag_image._font.cache_clear()
    try:
        g_id = gift(client, "Grandma's very long-named present", family["Ava"], family["Mom & Dad"])
        r = client.get(f"/tags/{g_id}/image.png")
        assert r.status_code == 200 and png_size(r.data) == (900, 600)
    finally:
        tag_image._font.cache_clear()


def test_gift_tag_image_follows_who_can_see_the_gift(app, client, family):
    f = family
    solo = gift(client, "Book", f["Ava"], f["Luke"])
    for_kelly = gift(client, "Necklace", f["Kelly"], f["Mom & Dad"])
    login(client, "kelly", KELLY_PW)
    for g_id in (solo, for_kelly):
        assert client.get(f"/tags/{g_id}/image.png").status_code == 404


def test_tag_from_prints_on_the_tag_but_the_giver_still_counts(app, client, family):
    f = family
    g_id = gift(client, "Necklace", f["Kelly"], f["Luke"], price="50", tag_from="Your elf")
    assert "tag says “Your elf”" in client.get(f"/gifts/{g_id}").get_data(as_text=True)
    html = client.get(print_tag(client, g_id)).get_data(as_text=True)
    assert ">Your elf</span>" in html and ">Luke</span>" not in html and ">Kelly</span>" in html
    with app.app_context():
        from giftstash.db import get_db
        assert get_db().execute("SELECT giver_id FROM gifts WHERE id = ?", (g_id,)).fetchone()[0] == f["Luke"]
        assert get_db().execute("SELECT COUNT(*) FROM people WHERE name = 'Your elf'").fetchone()[0] == 0
    assert "Your elf" not in client.get("/").get_data(as_text=True)  # dashboard: Luke gave it
    assert "Luke" in client.get("/gifts").get_data(as_text=True)
    # Clearing it puts the giver back on the tag.
    client.post(f"/gifts/{g_id}/edit", data={"csrf_token": tok(client), "title": "Necklace", "status": "arrived",
                                             "recipient_id": f["Kelly"], "giver_id": f["Luke"], "tag_from": ""})
    assert ">Luke</span>" in client.get(print_tag(client, g_id)).get_data(as_text=True)


def test_tag_from_is_in_the_tag_picture(app, authed, monkeypatch):
    from giftstash import tag_image
    drawn = []
    real = tag_image.ImageDraw.ImageDraw.text
    monkeypatch.setattr(tag_image.ImageDraw.ImageDraw, "text",
                        lambda self, xy, text, *a, **kw: drawn.append(text) or real(self, xy, text, *a, **kw))
    g_id = add_gift(authed, "Kite", tag_from="Your elf")
    assert authed.get(f"/tags/{g_id}/image.png").status_code == 200
    assert "Your elf" in drawn


def test_existing_database_gets_the_tag_from_column(tmp_path):
    import sqlite3
    from giftstash import db
    path = tmp_path / "old.db"
    conn = sqlite3.connect(path)
    conn.executescript(db.SCHEMA_V1)
    conn.executescript(db.SCHEMA_V2)
    conn.execute("PRAGMA user_version = 2")
    conn.close()
    db.init_db(str(path))
    conn = sqlite3.connect(path)
    assert "tag_from" in [r[1] for r in conn.execute("PRAGMA table_info(gifts)")]
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 3


# --- favicon and the Mac print tip ------------------------------------------

def test_favicon_works_signed_out_and_on_print_pages(app, client):
    setup_owner(app, client)
    g_id = add_gift(client, "Kite")
    for path in ("/", f"/tags/print?gift={g_id}", client.post(
            f"/gifts/{g_id}/label", data={"csrf_token": tok(client)}).headers.get("Location", "/labels")):
        assert 'rel="icon"' in client.get(path, follow_redirects=True).get_data(as_text=True)
    client.post("/logout", data={"csrf_token": tok(client)})
    href = re.search(r'rel="icon"[^>]*href="([^"]+)"', client.get("/login").get_data(as_text=True)).group(1)
    r = client.get(href)
    assert r.status_code == 200 and r.mimetype == "image/svg+xml"


def test_mac_print_tip_only_for_wide_labels(app, authed):
    g_id = add_gift(authed, "Kite")
    url = print_tag(authed, g_id)
    label = label_rows(app)[0]["id"]
    authed.post("/labels/sizes", data={"csrf_token": tok(authed), "size_width": "50", "size_height": "80",
                                       "size_unit": "mm"})
    with app.app_context():
        from giftstash.db import get_db
        tall = get_db().execute("SELECT id FROM label_sizes WHERE width = 50 AND height = 80").fetchone()["id"]
    for page in (url, f"/labels/print?box={label}"):
        assert "Chrome on a Mac?" in authed.get(page).get_data(as_text=True)
        assert "Chrome on a Mac?" not in authed.get(f"{page}&custom=1&size={tall}").get_data(as_text=True)
