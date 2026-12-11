"""Checkbook register: command-line entry point.

Subcommands (thin dispatcher; each cmd_* does one stage):

    register dashboard   the web app: Intake, Review, Ledger, Categories
    register intake      new photos -> ready for review (all the steps below up to review)
    register rerun       delete pages' entries and load them again from the saved readings
    register init        create dirs + db; seed categories from data/categories.txt
    register prep        rotate/normalise images/ to horizontal (run before extract)
    register ingest      process inbox/*.json -> db; run balance check
    register propose-splits  propose split breakdowns from entry descriptions
    register export-csv      write the ledger to a CSV file
    register review      the web app, opened at the Review page
    register categorize  suggest categories for unreviewed rows; escalate to Claude
    register apply-cats  re-ingest Claude's category replies from inbox-cat/
    register push        write approved+categorized rows to the Google Sheet
    register status      show counts, balance failures, page problems
    register drop-page   remove a page (duplicate photo / bad read) from the db

Run `python register.py <cmd> -h` for per-command options.
"""

import argparse
import sys
from pathlib import Path

# Trust the operating system's certificate store (Windows/macOS) instead of
# Python's bundled list, so HTTPS works behind antivirus TLS scanning (e.g. AVG
# Web Shield re-signs Google's traffic with its own root CA).
try:
    import truststore
    truststore.inject_into_ssl()
except ImportError:
    pass

import config
import db


def _connect():
    conn = db.connect()
    db.init_db(conn)
    return conn


def cmd_init(args) -> int:
    config.ensure_dirs()
    conn = _connect()

    # Seed categories from data/categories.txt ("Name | Group | description").
    # Only a starting point: after this, edit categories on the Categories page.
    seed = config.CATEGORIES_SEED
    if not seed.exists():
        # Write a starter file the user can edit, then load it below.
        seed.write_text(
            "# One category per line:  Name | Group | optional description\n"
            "Groceries | Living | supermarkets, food\n"
            "Utilities | Living | power, water, gas, internet\n"
            "Rent/Mortgage | Housing |\n"
            "Dining | Discretionary | restaurants, takeout\n"
            "Income | Income | deposits, paychecks\n"
            "Transfer | Transfers | between accounts\n"
            "Misc | Other | anything else, balance adjustments\n"
            "Uncategorized | |\n",
            encoding="utf-8",
        )
        print(f"Wrote starter category list (edit it, re-run init): {seed}")

    seeded = 0
    for line in seed.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = [p.strip() for p in line.split("|")]
        name = parts[0]
        group = parts[1] if len(parts) > 1 else ""
        desc = parts[2] if len(parts) > 2 else ""
        if name:
            db.upsert_category(conn, name, desc, group)
            seeded += 1
    conn.commit()

    print(f"Data folder:   {config.HOME}")
    print(f"  db:          {config.DB_PATH}")
    print(f"  images:      {config.IMAGES_DIR}")
    print(f"  inbox:       {config.INBOX_DIR}")
    print(f"  categories:  {len(db.active_categories(conn))} active"
          + (f" ({seeded} seeded)" if seeded else ""))
    conn.close()
    return 0


def cmd_ingest(args) -> int:
    import ingest
    conn = _connect()
    summary = ingest.ingest_all(conn, reingest=args.reingest)
    conn.close()

    print(f"Files processed:    {summary['files']}")
    print(f"Pages skipped (dup):{summary['pages_skipped']}")
    print(f"Rows added:         {summary['rows_added']}")
    print(f"Rows duplicate:     {summary['rows_duplicate']}")
    bal = summary["balance"]
    print(f"Balance check:      {bal['ok']} ok / {bal['failed']} failed / "
          f"{bal['skipped']} not-checkable")
    if summary["page_problems"]:
        print(f"\nPage problems ({len(summary['page_problems'])}):")
        for msg in summary["page_problems"]:
            print(f"  ! {msg}")
    for err in summary["errors"]:
        print(f"  ! {err}", file=sys.stderr)
    return 0


def cmd_prep(args) -> int:
    import imageprep
    report = imageprep.prep_images(rotate=args.rotate, backup=not args.no_backup)
    if not report:
        print(f"No images found in {config.IMAGES_DIR}")
        return 0
    for r in report:
        flag = "rotated" if r["changed"] else "ok"
        print(f"  {r['file']:24} {r['before']} -> {r['after']}  ({flag})")
    if not args.no_backup:
        print(f"Originals backed up to {config.IMAGES_DIR / 'originals'}")
    return 0


def cmd_google_login(args) -> int:
    import sheets
    sheets.login(port=args.port)
    return 0


def cmd_check_sheet(args) -> int:
    import sheets
    info = sheets.check(sheet_id=args.sheet or "", tab=args.tab or "")
    print(f"Connected to sheet: {info['title']!r}")
    print(f"  service account: {info['service_account']}")
    print(f"  existing tabs:   {info['tabs']}")
    print(f"  push target tab: {info['target_tab']}"
          + ("" if info["target_tab"] in info["tabs"] else "  (will be created)"))
    return 0


def cmd_review(args) -> int:
    import dashboard
    dashboard.serve("/review")
    return 0


def cmd_dashboard(args) -> int:
    import dashboard
    dashboard.serve()
    return 0


def cmd_intake(args) -> int:
    import intake
    conn = _connect()
    intake.run(conn)
    conn.close()
    return 0


def cmd_rerun(args) -> int:
    import intake
    conn = _connect()
    try:
        intake.rerun(conn, args.pages)
    except intake.IntakeError as e:
        print(f"! {e} Nothing was changed.")
        return 1
    finally:
        conn.close()
    return 0


def cmd_categorize(args) -> int:
    import categorize
    import confidence
    conn = _connect()
    summary = categorize.run(conn)
    confidence.score_all(conn)
    conn.close()
    print(f"Considered:  {summary['considered']} (simple uncategorized entries)")
    print(f"Auto-applied:{summary['accepted']}")
    print(f"Suggested:   {summary['suggested']} (confirm in review)")
    print(f"Escalated:   {summary['escalated']} entr(y/ies) need Claude")
    if summary["escalation_file"]:
        print(f"  -> wrote {summary['escalation_file']}")
        print("     Run the 'categorize-register' Claude skill, then: "
              "register apply-cats")
    return 0


def cmd_propose_splits(args) -> int:
    import splitprop
    conn = _connect()
    import confidence
    summary = splitprop.run(conn)
    confidence.score_all(conn)
    conn.close()
    print(f"Examined:  {summary['considered']} needs-review entr(y/ies) not yet split by hand")
    print(f"Proposed:  {summary['proposed']} split breakdown(s) (confirm in review)")
    if summary["unbalanced"]:
        print(f"  of which {summary['unbalanced']} don't add up as read "
              "(probably a misread digit; the split notes say by how much)")
    print(f"Learned:   {summary['learned_labels']} label -> category pairs from your confirmed splits")
    return 0


def cmd_export_csv(args) -> int:
    import ledger
    conn = _connect()
    text = ledger.export_csv(conn, args.status)
    conn.close()
    out = args.out or f"register-{args.status}.csv"
    with open(out, "w", encoding="utf-8-sig", newline="") as f:   # BOM: Excel reads UTF-8
        f.write(text)
    print(f"Wrote {max(0, text.count(chr(10)) - 1)} row(s) to {out}")
    return 0


def cmd_apply_cats(args) -> int:
    import categorize
    conn = _connect()
    replies = sorted(config.INBOX_CAT_DIR.glob("*.reply.json"))
    if not replies:
        print(f"No *.reply.json files in {config.INBOX_CAT_DIR}")
        conn.close()
        return 0
    total_applied = total_rejected = 0
    for path in replies:
        result = categorize.apply_claude_suggestions(conn, path)
        total_applied += result["applied"]
        total_rejected += result["rejected"]
        done = path.with_suffix(".done")
        path.replace(done)
        for item in result["rejected_items"]:
            if "row_uid" in item:
                print(f"  ! rejected entry {item['row_uid']}: "
                      f"{item.get('reason', 'invalid')}")
            else:
                print(f"  ! rejected {item.get('payee')!r} -> "
                      f"{item.get('category')!r} (not in active category list)")
    import confidence
    confidence.score_all(conn)
    conn.close()
    print(f"Applied: {total_applied}   Rejected: {total_rejected}")
    return 0


def cmd_push(args) -> int:
    import sheets
    conn = _connect()
    result = sheets.push(conn, sheet_id=args.sheet or "", tab=args.tab or "")
    conn.close()
    print(f"Appended:          {result['appended']}")
    print(f"Skipped (existing):{result['skipped_existing']}")
    if result["uncategorized"]:
        print(f"  ! {result['uncategorized']} approved entr(y/ies) have an "
              "uncategorized split (run: register categorize)")
    if result.get("mismatched"):
        print(f"  ! {result['mismatched']} approved entr(y/ies) have splits that "
              "don't sum to the entry total (fix in review)")
    return 0


def cmd_status(args) -> int:
    import balance_check
    conn = _connect()
    import workflow
    counts = workflow.counts(conn)
    print("Transactions by status:")
    for k in workflow.STAGES:
        print(f"  {'totals' if k == 'amounts' else k:13} {counts.get(k, 0)}")

    fails = balance_check.failures(conn)
    if fails:
        print(f"\nBalance mismatches ({len(fails)}):")
        for r in fails[:20]:
            print(f"  p{r['page_sequence']}.{r['entry_index']} "
                  f"{(r['payee'] or '')[:24]:24} bal={r['balance_cents']}")
        if len(fails) > 20:
            print(f"  ... and {len(fails) - 20} more")

    split_bad = balance_check.split_mismatches(conn)
    if split_bad:
        print(f"\nSplit-sum mismatches ({len(split_bad)}):")
        for r in split_bad[:20]:
            print(f"  p{r['page_sequence']}.{r['entry_index']} "
                  f"{(r['payee'] or '')[:24]:24} total={r['amount_cents']}")
        if len(split_bad) > 20:
            print(f"  ... and {len(split_bad) - 20} more")

    problems = balance_check.page_problems(conn)
    if problems:
        print(f"\nPage problems ({len(problems)}):")
        for msg in problems:
            print(f"  ! {msg}")
    conn.close()
    return 0


def cmd_drop_page(args) -> int:
    conn = _connect()
    for name in args.pages:
        n = db.delete_page(conn, name)
        print(f"{name}: removed {n} entries" if n else f"{name}: no such page")
    conn.commit()
    import balance_check
    import learn
    balance_check.reconcile(conn)
    learn.rebuild_rules(conn)
    conn.close()
    print("Re-extract a dropped page by moving its JSON out of inbox/done/.")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="register", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("init", help="create dirs + db; seed categories").set_defaults(func=cmd_init)

    pp_prep = sub.add_parser("prep", help="rotate/normalise images/ to horizontal")
    pp_prep.add_argument("--rotate", default="auto",
                         choices=["auto", "exif", "cw", "ccw", "180", "raw"],
                         help="rotation mode (default: auto)")
    pp_prep.add_argument("--no-backup", action="store_true",
                         help="do not back up originals to images/originals/")
    pp_prep.set_defaults(func=cmd_prep)

    pi = sub.add_parser("ingest", help="process inbox/*.json into the db")
    pi.add_argument("--reingest", action="store_true",
                    help="ignore page dedupe and re-import")
    pi.set_defaults(func=cmd_ingest)

    sub.add_parser("review", help="the web app, opened at the Review page").set_defaults(func=cmd_review)
    sub.add_parser("dashboard", help="the web app: Intake, Review, Ledger, Categories").set_defaults(func=cmd_dashboard)
    sub.add_parser("intake", help="take new photos all the way to ready for review").set_defaults(func=cmd_intake)
    pr = sub.add_parser("rerun", help="delete pages' entries and load them again from the saved readings")
    pr.add_argument("pages", nargs="+", help="source image name, e.g. IMG_0001.jpg")
    pr.set_defaults(func=cmd_rerun)

    sub.add_parser("propose-splits", help="heuristically propose split breakdowns from descriptions").set_defaults(func=cmd_propose_splits)
    sub.add_parser("categorize", help="suggest categories for unreviewed rows").set_defaults(func=cmd_categorize)
    sub.add_parser("apply-cats", help="apply Claude category replies").set_defaults(func=cmd_apply_cats)

    pg = sub.add_parser("google-login", help="redo Google sign-in from another computer (via the SSH tunnel)")
    pg.add_argument("--port", type=int, default=config.REVIEW_PORT,
                    help="local port Google redirects to (default: the review port, already tunneled)")
    pg.set_defaults(func=cmd_google_login)

    pc = sub.add_parser("check-sheet", help="verify Google Sheet access (read-only)")
    pc.add_argument("--sheet", help="sheet id (overrides REGISTER_SHEET_ID)")
    pc.add_argument("--tab", help="worksheet/tab name (default Register)")
    pc.set_defaults(func=cmd_check_sheet)

    pp = sub.add_parser("push", help="write approved rows to the Google Sheet")
    pp.add_argument("--sheet", help="sheet id (overrides REGISTER_SHEET_ID)")
    pp.add_argument("--tab", help="worksheet/tab name (default Register)")
    pp.set_defaults(func=cmd_push)

    sub.add_parser("status", help="counts, balance failures, page problems").set_defaults(func=cmd_status)
    pe = sub.add_parser("export-csv", help="write the ledger (one row per split) to a CSV file")
    pe.add_argument("--status", default="approved",
                    help="approved (default), needs_review, pushed, rejected, active or all")
    pe.add_argument("--out", help="output file (default register-<status>.csv)")
    pe.set_defaults(func=cmd_export_csv)

    pd = sub.add_parser("drop-page", help="remove a page and its entries from the db")
    pd.add_argument("pages", nargs="+", help="source image name, e.g. IMG_0001.jpg")
    pd.set_defaults(func=cmd_drop_page)
    return p


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
