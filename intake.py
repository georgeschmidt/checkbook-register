"""Intake: take new photos all the way to "ready for review".

    straighten new photos -> Claude reads them -> load entries + balance check
    -> suggest splits and categories -> Claude suggests the rest

run() does all of it. rerun() deletes the entries of some pages and repeats
everything after the handwriting step from the saved page readings, to check
changed code.

The dashboard runs these as a subprocess (so it always uses the code on disk)
and shows the output live. Lines starting with "== " are step headings and
lines starting with "! " are problems.
"""

import io
import json
import os
import subprocess
import time
from pathlib import Path

import config
import dates
import db
import learn
import suggest

PROMPT_EXTRACT = "prompts/extract_register.md"
PROMPT_CATEGORIZE = "prompts/categorize.md"
MAX_PHOTO_BYTES = 40_000_000


class IntakeError(Exception):
    """Nothing was changed; the message says why."""


def say(text: str) -> None:
    print(text, flush=True)


# --- what there is to do ------------------------------------------------------

def new_photos() -> list[str]:
    """Photos in images/ with no page reading yet."""
    if not config.IMAGES_DIR.exists():
        return []
    read = {p.stem for d in (config.INBOX_DIR, config.INBOX_DONE_DIR) for p in d.glob("*.json")}
    return sorted(p.name for p in config.IMAGES_DIR.iterdir()
                  if p.is_file() and p.suffix.lower() in config.IMAGE_EXTS and p.stem not in read)


def save_photo(data: bytes) -> str:
    """Put a webcam photo (JPEG) in images/ and return its file name. The user
    has already turned it the right way up, so it also goes in originals/, which
    tells _straighten to leave it alone."""
    from PIL import Image
    try:
        with Image.open(io.BytesIO(data), formats=["JPEG"]) as im:
            im.load()
    except Exception as e:
        raise ValueError("this isn't a readable JPEG photo") from e
    originals = config.IMAGES_DIR / "originals"
    originals.mkdir(parents=True, exist_ok=True)
    stem = time.strftime("webcam_%Y%m%d_%H%M%S")
    n = 1
    while True:
        name = f"{stem}.jpg" if n == 1 else f"{stem}_{n}.jpg"
        try:
            with open(originals / name, "xb") as f:        # never over another photo
                f.write(data)
            break
        except FileExistsError:
            n += 1
    part = config.IMAGES_DIR / f"{name}.part"              # intake never sees half a photo
    part.write_bytes(data)
    part.replace(config.IMAGES_DIR / name)
    return name


def saved_readings() -> dict[str, Path]:
    """{source_page: its saved reading in inbox/done/}"""
    out = {}
    for path in config.INBOX_DONE_DIR.glob("*.json"):
        try:
            page = json.loads(path.read_text(encoding="utf-8"))
            out[Path(page["source_image"]).name] = path
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return out


# --- Claude -------------------------------------------------------------------

def _claude(prompt_path: str, timeout: int, progress=None) -> bool:
    """Run the Claude CLI on a prompt file; `progress()` is called every few
    seconds. Returns True if it finished."""
    exe = config.find_claude()
    if not exe:
        say(f"! Couldn't find the '{config.CLAUDE_CMD}' program, so this step was skipped. "
            "Install Claude Code, or run the matching skill there by hand.")
        return False
    argv = [exe, "-p", "--permission-mode", config.CLAUDE_PERMISSION_MODE,
            "--effort", config.CLAUDE_EFFORT]
    if exe.lower().endswith((".cmd", ".bat")):   # Windows shim needs cmd /c
        argv = ["cmd", "/c", *argv]
    prompt = (config.ROOT / prompt_path).read_text(encoding="utf-8")
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        proc = subprocess.Popen(argv, cwd=str(config.HOME), stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                encoding="utf-8", errors="replace", creationflags=flags)
    except OSError as e:
        say(f"! Couldn't start Claude: {e}")
        return False
    deadline = time.monotonic() + timeout
    out, text = None, prompt
    while out is None:
        try:
            out, _ = proc.communicate(input=text, timeout=3)
        except subprocess.TimeoutExpired:
            text = None                        # already sent; just keep waiting
            if progress:
                progress()
            if time.monotonic() > deadline:
                proc.kill()
                out, _ = proc.communicate()
                say(f"! Claude was stopped after {timeout // 60} minutes.")
                return False
    if progress:
        progress()
    if out.strip():
        say(out.strip())
    if proc.returncode:
        say(f"! Claude stopped with an error (code {proc.returncode}).")
    return proc.returncode == 0


def _straighten(photos: list[str]) -> None:
    import imageprep
    for name in photos:
        # A backup of the original means it was straightened before.
        if (config.IMAGES_DIR / "originals" / name).exists():
            continue
        try:
            for r in imageprep.prep_images(only={name}):
                say(f"{name}: {'rotated' if r['changed'] else 'already straight'}")
        except Exception as e:                 # an unreadable file mustn't stop the rest
            say(f"! {name}: couldn't open this photo ({e})")


def _read(photos: list[str]) -> None:
    seen = set()

    def progress():
        left = set(new_photos())
        for name in photos:
            if name not in left and name not in seen:
                seen.add(name)
                say(f"Read {name} ({len(seen)} of {len(photos)})")

    _claude(PROMPT_EXTRACT, max(2400, 1200 * len(photos)), progress)
    for name in photos:
        if name in new_photos():
            say(f"! {name} has no reading. If Claude says it's a duplicate, move it to "
                "images/duplicates/; otherwise run Intake again.")


def _load(conn) -> None:
    import ingest
    s = ingest.ingest_all(conn)
    say(f"Loaded {s['rows_added']} entries from {s['files']} page(s)")
    if s["pages_skipped"]:
        say(f"Skipped {s['pages_skipped']} page(s) that were already loaded")
    for err in s["errors"]:
        say(f"! {err}")


def _suggest(conn) -> None:
    say("== Suggest splits and categories")
    s = suggest.refresh(conn, escalate=True)
    cats = s["categories"]
    say(f"Splits found in the notes: {s['splits']['proposed']}")
    say(f"Categories from what you've approved before: {cats['accepted'] + cats['suggested']}")
    if cats["escalated"]:
        say(f"== Ask Claude about the other {cats['escalated']}")
        import categorize
        reply = config.INBOX_CAT_DIR / "needs-category.reply.json"
        reply.unlink(missing_ok=True)          # never apply an older run's answers
        _claude(PROMPT_CATEGORIZE, 900)
        if reply.exists():
            try:
                r = categorize.apply_claude_suggestions(conn, reply)
                reply.replace(reply.with_suffix(".done"))
                say(f"Suggestions added: {r['applied']}"
                    + (f", not usable: {r['rejected']}" if r["rejected"] else ""))
            except (ValueError, AttributeError, TypeError, KeyError) as e:
                say(f"! Claude's answer couldn't be read: {e}")
        else:
            say("! No suggestions came back. These entries can still be reviewed by hand.")
        suggest.refresh(conn)


def _finish(conn) -> None:
    import workflow
    n = workflow.counts(conn)
    say("== Ready for review")
    say(f"Totals to check: {n['amounts']}   Categories to check: {n['categories']}")


# --- entry points -------------------------------------------------------------

def run(conn) -> None:
    config.ensure_dirs()
    photos = new_photos()
    if photos:
        say(f"== Straighten {len(photos)} new photo(s)")
        _straighten(photos)
        say("== Read the handwriting (several minutes per page)")
        _read(photos)
    else:
        say("No new photos in " + str(config.IMAGES_DIR))
    say("== Load entries and check balances")
    _load(conn)
    _suggest(conn)
    _finish(conn)


def rerun(conn, pages: list[str]) -> None:
    """Delete these pages' entries and load them again from the saved readings."""
    import balance_check
    import ingest
    import schema
    known = {r["source_page"] for r in conn.execute("SELECT source_page FROM pages")}
    readings = saved_readings()
    for name in pages:
        if name not in known:
            raise IntakeError(f"{name} isn't a page in the register.")
        if name not in readings:
            raise IntakeError(f"{name} has no saved reading, so it can't be re-run.")
        try:
            schema.load_page(readings[name])
        except schema.SchemaError as e:
            raise IntakeError(f"{name} can't be re-run: {e}") from e

    say("== Back up the register")
    say(str(db.backup(conn, "rerun")))
    say(f"== Delete and reload {len(pages)} page(s)")
    try:
        for name in pages:
            gone = db.delete_page(conn, name)
            new = ingest._ingest_file(conn, readings[name], reingest=True)
            say(f"{name}: deleted {gone}, loaded {new['added']}")
        conn.commit()
    except Exception:
        conn.rollback()                        # all pages or none
        raise
    dates.fill(conn)
    balance_check.reconcile(conn)
    learn.rebuild_rules(conn)                  # forget what the deleted entries taught
    _suggest(conn)
    _finish(conn)


# --- running it from the dashboard ----------------------------------------------

def spawn(args: list[str]) -> subprocess.Popen:
    """`register.py <args>` as a subprocess with its output on a pipe."""
    import sys
    env = {**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUNBUFFERED": "1"}
    return subprocess.Popen(
        [sys.executable, str(config.ROOT / "register.py"), *args],
        cwd=str(config.ROOT), env=env, stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        encoding="utf-8", errors="replace",
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
