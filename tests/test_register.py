import config
import db
import intake
import money
import splitprop


def entries(client):
    rows = client.get("/api/entries?status=all").json()
    return {f"p{e['page_sequence']}.{e['entry_index']}": e for e in rows}


def test_data_lives_outside_the_code(home):
    for d in config.ALL_DIRS:
        assert d.is_relative_to(home)
        assert not d.is_relative_to(config.ROOT)


def test_money():
    assert money.parse_cents("1,203 55") == 120355
    assert money.parse_cents("(54.20)") == -5420
    assert money.format_cents(-5420) == "-54.20"


def test_split_breakdown_from_notes(conn):
    got = splitprop.propose(conn, "Card", "Food 412.35 Misc 86.20 Books 47.50 Medical 310.95", -85700)
    assert [s["amount_cents"] for s in got] == [-41235, -8620, -4750, -31095]
    assert got[1]["category"] == "Misc"


def test_split_uses_the_alternative_reading(conn):
    got = splitprop.propose(conn, "Card", "Food 50.00 Misc 41.00 (possibly 47.00)", -9700)
    assert [s["amount_cents"] for s in got] == [-5000, -4700]


def test_unbalanced_entry_needs_an_adjustment(client):
    e = entries(client)
    assert len(e) == 5
    bad = e["p7.2"]
    url = f"/api/entries/{bad['row_uid']}"
    assert bad["status"] == "amounts" and bad["balance_ok"] == 0
    assert client.post(url + "/lock", json={}).status_code == 400
    assert client.post(url + "/approve", json={}).status_code == 409

    fix = next(f for f in bad["fixes"] if f["kind"] == "adjustment")
    client.post(url + "/edit", json={"adjustment": fix["adjustment"]})
    assert client.post(url + "/lock", json={}).json()["stage"] == "categories"
    # The amount can't change once locked.
    assert client.post(url + "/edit", json={"amount": "-1.00"}).status_code == 409

    rows = client.get("/api/ledger?status=all").json()["rows"]
    adj = [r for r in rows if r["split"] == "adj"]
    assert [(r["amount"], r["category"]) for r in adj] == [("6.45", "Misc")]


def unlock(client, e):
    assert client.post(f"/api/entries/{e['row_uid']}/unlock", json={}).status_code == 200


def approve(client, e, category):
    url = f"/api/entries/{e['row_uid']}"
    assert client.post(url + "/lock", json={"start_ok": True}).status_code == 200
    r = client.post(url + "/splits", json={"splits": [{"amount": e["amount"], "category": category}]})
    assert r.status_code == 200
    assert client.post(url + "/approve", json={}).status_code == 200


def test_approving_teaches_the_next_entry(client):
    e = entries(client)
    approve(client, e["p7.0"], "Groceries")           # Safeway
    later = entries(client)["p8.1"]                   # Safeway again
    assert later["splits"][0]["category"] == "Groceries"
    assert later["status"] == "categories"            # suggested, not approved


def test_approved_entry_returns_when_its_balance_breaks(client):
    e = entries(client)
    approve(client, e["p7.1"], "Utilities")
    first = f"/api/entries/{e['p7.0']['row_uid']}/edit"
    client.post(first, json={"balance": "1200.00"})
    assert entries(client)["p7.1"]["status"] == "amounts"
    client.post(first, json={"balance": e["p7.0"]["balance"]})
    assert entries(client)["p7.1"]["status"] == "approved"


def test_rerun_deletes_and_reloads_from_the_saved_reading(client, conn):
    approve(client, entries(client)["p7.0"], "Groceries")
    intake.rerun(conn, ["2024-03_p07.jpg"])
    e = entries(client)
    assert len(e) == 5
    assert e["p7.0"]["status"] == "amounts"            # nothing earlier to check against
    assert e["p8.1"]["splits"][0]["category"] != "Groceries"    # forgotten again
    assert list(config.DATA_DIR.glob("register.db.bak-rerun-*"))


def test_pages_and_export(client):
    for path in ("/", "/review", "/ledger", "/reports", "/categories"):
        assert client.get(path).status_code == 200
    assert "Safeway" in client.get("/api/export.csv?status=all").text


def test_only_typing_changes_a_written_balance(client):
    e = entries(client)
    url = f"/api/entries/{e['p7.1']['row_uid']}/edit"
    unlock(client, e["p7.1"])
    client.post(url, json={"balance": "1093.55"})      # off by 10, and undone right after
    client.post(f"/api/entries/{e['p7.2']['row_uid']}/edit", json={"balance": "1043.55"})
    before = entries(client)
    assert before["p7.1"]["fixes"][0]["kind"] == "note"
    for x in before.values():
        assert all("balance" not in f for f in x["fixes"])

    fix = next(f for f in before["p7.1"]["fixes"] if f["kind"] == "adjustment")
    client.post(url, json={"adjustment": fix["adjustment"]})
    after = entries(client)
    assert {k: x["balance"] for k, x in after.items()} == {k: x["balance"] for k, x in before.items()}


def test_confidence_follows_a_correction_above(client, conn):
    import confidence
    import suggest
    e = entries(client)
    above = f"/api/entries/{e['p8.0']['row_uid']}/edit"
    unlock(client, e["p8.0"])
    client.post(above, json={"balance": "3020.00"})         # misread: p8.1 is now off too
    suggest.refresh(conn)
    assert "doesn't match" in entries(client)["p8.1"]["score"]["why"]

    client.post(above, json={"balance": "3050.00"})
    assert "balance matches" in entries(client)["p8.1"]["score"]["why"]
    # The track record still judges the numbers as they were first scored.
    assert confidence.load(conn.execute(
        "SELECT * FROM transactions WHERE row_uid = ?",
        (e["p8.1"]["row_uid"],)).fetchone())["balance_read"]


def test_matching_entries_skip_totals(client):
    e = entries(client)
    assert {k: x["status"] for k, x in e.items()} == {
        "p7.0": "amounts",                              # no earlier balance
        "p7.1": "categories", "p7.2": "amounts",        # p7.2 is off by 6.45
        "p8.0": "categories", "p8.1": "categories"}

    url = f"/api/entries/{e['p7.1']['row_uid']}"
    client.post(url + "/unlock", json={})               # asked for, so it stays
    assert entries(client)["p7.1"]["status"] == "amounts"
    assert client.post(url + "/lock", json={}).json()["stage"] == "categories"

    # Correcting one entry clears the next one as well.
    client.post(url + "/unlock", json={})
    client.post(url + "/edit", json={"balance": "1090.00"})
    client.post(url + "/edit", json={"balance": "1083.55"})
    client.post(f"/api/entries/{e['p7.2']['row_uid']}/edit", json={"balance": "1043.55"})
    assert entries(client)["p7.2"]["status"] == "categories"
    assert entries(client)["p8.0"]["status"] == "amounts"


def test_void_without_a_balance_has_nothing_to_check(client):
    e = entries(client)["p7.1"]
    url = f"/api/entries/{e['row_uid']}"
    client.post(url + "/unlock", json={})
    client.post(url + "/edit", json={"amount": "0.00", "balance": ""})
    assert client.post(url + "/lock", json={}).json()["stage"] == "categories"


def test_report(client):
    e = entries(client)
    approve(client, e["p7.0"], "Groceries")             # 2024-03-01   -54.20
    approve(client, e["p7.1"], "Utilities")             # 2024-03-03  -120.00
    approve(client, e["p8.0"], "Income")                # 2024-03-08 +2000.00
    approve(client, e["p8.1"], "Groceries")             # 2024-03-10   -63.10

    r = client.get("/api/report?start=2024-01-01&end=2024-12-31").json()
    cats = [c for g in r["groups"] for c in g["categories"]]
    assert [(c["category"], c["net"]) for c in cats] == [
        ("Income", 200000), ("Groceries", -11730), ("Utilities", -12000)]  # group, then name
    assert [x["date"] for x in cats[1]["lines"]] == ["2024-03-01", "2024-03-10"]
    assert r["total"] == {"count": 4, "debit": -23730, "credit": 200000, "net": 176270}
    assert r["waiting"] == 1                            # p7.2 isn't approved

    # Both ends are included.
    r = client.get("/api/report?start=2024-03-03&end=2024-03-08").json()
    assert r["total"]["count"] == 2
    assert client.get("/api/report?start=2025-01-01").json()["groups"] == []
    assert client.get("/api/report?start=2024-03-03&end=2024-03-01").status_code == 400
    assert client.get("/api/report?start=March").status_code == 400

    text = client.get("/api/report.csv?view=transactions").text
    assert text.count("Groceries") == 2 and "-63.10" in text
    assert "Living,Groceries,2,-117.30,0.00,-117.30" in client.get("/api/report.csv").text

    # Without a date it can't be in any range, so it's listed, not dropped.
    client.post(f"/api/entries/{e['p8.1']['row_uid']}/edit", json={"date": ""})
    assert entries(client)["p8.1"]["status"] == "amounts"
    r = client.get("/api/report?start=2024-01-01").json()
    assert r["total"]["count"] == 3
    assert [(x["where"], x["amount"]) for x in r["undated"]] == [("p8.1", -6310)]


def test_report_counts_adjustments(client):
    e = entries(client)["p7.2"]
    fix = next(f for f in e["fixes"] if f["kind"] == "adjustment")
    client.post(f"/api/entries/{e['row_uid']}/edit", json={"adjustment": fix["adjustment"]})
    approve(client, e, "Dining")
    r = client.get("/api/report").json()
    assert {c["category"]: c["net"] for g in r["groups"] for c in g["categories"]} == {
        "Dining": -4000, "Misc": 645}


def test_date_forms():
    import dates
    assert dates.parse("2026-05-11") == "2026-05-11"
    assert dates.parse("5/11/2026") == dates.parse("5-11-26") == "2026-05-11"
    assert dates.parse("5/11") is None                  # no year to go by
    assert dates.parse("5/11", "2026-05-15") == "2026-05-11"
    assert dates.parse("12/30", "2026-01-02") == "2025-12-30"
    assert dates.parse("1/2", "2025-12-30") == "2026-01-02"
    assert dates.parse("9/1", "2026-03-01") is None     # too far away to be sure
    for bad in ("5/?", "2/30/2026", "", None, "May", "20260511"):
        assert dates.parse(bad, "2026-05-15") is None


def test_incomplete_date_waits_in_totals(client, conn):
    e = entries(client)
    approve(client, e["p7.1"], "Utilities")
    url = f"/api/entries/{e['p7.1']['row_uid']}"
    client.post(url + "/edit", json={"date": ""})
    assert entries(client)["p7.1"]["status"] == "amounts"
    assert client.post(url + "/lock", json={}).status_code == 400
    assert client.post(url + "/edit", json={"date": "3/?"}).status_code == 400

    client.post(url + "/edit", json={"date": "3/4"})    # the year comes from its neighbours
    x = entries(client)["p7.1"]
    assert (x["date"], x["status"]) == ("2024-03-04", "approved")
    assert client.get("/api/intake").status_code == 200


def test_fill_completes_old_and_new_dates(client, conn):
    import dates
    uid = {k: x["row_uid"] for k, x in entries(client).items()}
    for k, text in (("p7.0", None), ("p7.1", "3/3"), ("p7.2", "3/5/2024"), ("p8.0", "3/?")):
        conn.execute("UPDATE transactions SET date = ? WHERE row_uid = ?", (text, uid[k]))
    conn.commit()
    assert client.get("/api/intake").status_code == 200   # odd text must not break a page
    assert dates.fill(conn) == 3
    e = entries(client)
    assert [e[k]["date"] for k in ("p7.0", "p7.1", "p7.2", "p8.0")] == [
        "2024-03-01", "2024-03-03", "2024-03-05", "3/?"]
    assert e["p8.0"]["needs_date"] and e["p8.0"]["status"] == "amounts"

    # A new register has no year anywhere: dating one entry dates the rest.
    conn.execute("UPDATE transactions SET date = NULL")
    conn.commit()
    assert dates.fill(conn) == 0
    client.post(f"/api/entries/{uid['p7.0']}/edit", json={"date": "3/1/2024"})
    assert not any(x["needs_date"] for x in entries(client).values())


def test_intake_notes_stay_out_of_notes_and_reports(client, conn):
    e = entries(client)["p8.0"]
    conn.execute("UPDATE transactions SET intake_notes = 'digit unclear' WHERE row_uid = ?",
                 (e["row_uid"],))
    conn.commit()
    approve(client, e, "Income")

    def row():
        return next(r for r in client.get("/api/ledger?status=all").json()["rows"]
                    if r["entry_uid"] == e["row_uid"])
    assert (row()["notes"], row()["intake_notes"]) == ("", "digit unclear")
    client.post("/api/ledger/split", json={"split_uid": row()["split_uid"], "notes": "March pay"})
    assert (row()["notes"], row()["intake_notes"]) == ("March pay", "digit unclear")
    text = client.get("/api/report.csv?view=transactions").text + client.get("/api/report").text
    assert "March pay" in text and "digit unclear" not in text


def test_a_near_miss_breakdown_writes_no_note(conn):
    got = splitprop.propose(conn, "Card", "Food 50.00 Misc 41.00", -9700)
    assert len(got) == 2 and not any(s.get("notes") for s in got)


def test_old_notes_become_intake_notes(client, conn):
    conn.execute("ALTER TABLE transactions RENAME COLUMN intake_notes TO notes")
    conn.execute("UPDATE transactions SET notes = 'as read'")
    conn.execute("UPDATE splits SET notes = 'typed'")
    conn.execute("UPDATE splits SET notes = 'breakdown as read adds to 1.00, total is 2.00 "
                 "(short by 1.00): check a digit' WHERE rowid = (SELECT MIN(rowid) FROM splits)")
    conn.commit()
    db.init_db(conn)
    db.init_db(conn)                                    # a second start changes nothing
    assert {r["intake_notes"] for r in conn.execute("SELECT * FROM transactions")} == {"as read"}
    notes = [r["notes"] for r in conn.execute("SELECT notes FROM splits ORDER BY rowid")]
    assert notes[0] is None and set(notes[1:]) == {"typed"}
    assert len(list(config.DB_PATH.parent.glob("*.bak-notes-*"))) == 1


def test_webcam_photo(client):
    import io
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (30, 40), "white").save(buf, "JPEG")      # upright, taller than wide
    jpeg = {"content-type": "image/jpeg"}

    def send(data, headers=jpeg):
        return client.post("/api/intake/photo", content=data, headers=headers)
    names = [send(buf.getvalue()).json()["name"] for _ in range(2)]
    assert len(set(names)) == 2                                # same second, no overwriting
    assert set(names) <= set(client.get("/api/intake").json()["new_photos"])
    intake._straighten(names)                                  # the user's rotation stands
    assert all((config.IMAGES_DIR / n).read_bytes() == buf.getvalue() for n in names)

    before = sorted(config.IMAGES_DIR.rglob("*"))
    assert send(b"not a photo").status_code == 400
    assert send(buf.getvalue(), {"content-type": "text/plain"}).status_code == 415
    assert sorted(config.IMAGES_DIR.rglob("*")) == before
