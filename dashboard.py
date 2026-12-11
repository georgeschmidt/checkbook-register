"""The app's web server: Intake, Review, Ledger, Reports and Categories on one address.

Intake runs `register.py intake` (or `rerun`) as a subprocess, one at a time,
and the page polls its output. The Review page's API is in review_app.py.
Single-user, bound to localhost.
"""

import subprocess
import threading
import time

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

import config
import dates
import intake
import review_app


class Job:
    """The current (or last) intake run."""

    def __init__(self):
        self.lock = threading.Lock()
        self.proc: subprocess.Popen | None = None
        self.lines: list[str] = []
        self.title = ""
        self.running = False
        self.ok: bool | None = None            # None until a run has finished

    def start(self, title: str, args: list[str]) -> None:
        with self.lock:
            if self.running:
                raise HTTPException(409, "intake is already running")
            self.proc = intake.spawn(args)
            self.lines, self.title, self.running, self.ok = [], title, True, None
        threading.Thread(target=self._follow, daemon=True).start()

    def _follow(self) -> None:
        for line in self.proc.stdout:
            self.lines.append(line.rstrip())
        self.ok = self.proc.wait() == 0
        self.running = False

    def stop(self) -> None:
        if self.running and self.proc:
            self.proc.terminate()

    def state(self) -> dict:
        return {"title": self.title, "running": self.running, "ok": self.ok,
                "lines": list(self.lines)}


job = Job()


# --- app ------------------------------------------------------------------

class RerunBody(BaseModel):
    pages: list[str]


class SplitEdit(BaseModel):
    split_uid: str
    category: str | None = None
    notes: str | None = None


class CategoryRow(BaseModel):
    name: str = ""
    group: str = ""
    description: str = ""
    original: str = ""


class CategoriesBody(BaseModel):
    categories: list[CategoryRow]


def _db():
    import db
    conn = db.connect()
    db.init_db(conn)
    return conn


def create_app() -> FastAPI:
    app = FastAPI(title="Register")
    _db().close()                              # create or migrate the database

    @app.middleware("http")
    async def no_store(request, call_next):
        resp = await call_next(request)
        resp.headers["Cache-Control"] = "no-store, max-age=0"
        return resp

    @app.get("/api/intake")
    def intake_overview():
        """New photos, the pages already in, page warnings, track record."""
        import balance_check
        import confidence
        import workflow
        conn = _db()
        try:
            readings = intake.saved_readings()
            pages = {r["source_page"]: {"page": r["source_page"], "number": r["page_sequence"],
                                        "entries": 0, "approved": 0, "first": "", "last": "",
                                        "can_rerun": r["source_page"] in readings}
                     for r in conn.execute("SELECT * FROM pages ORDER BY page_sequence")}
            for row, _splits, stage in workflow.staged(conn):
                p = pages.get(row["source_page"])
                if p is None:
                    continue
                p["entries"] += 1
                p["approved"] += stage in ("approved", "pushed")
                if dates.is_full(row["date"]):
                    p["first"] = p["first"] or row["date"]
                    p["last"] = row["date"]
            return {"new_photos": intake.new_photos(), "images_dir": str(config.IMAGES_DIR),
                    "pages": list(pages.values()), "counts": workflow.counts(conn),
                    "problems": balance_check.page_problems(conn),
                    "track_record": confidence.track_record(conn)}
        finally:
            conn.close()

    @app.get("/api/intake/job")
    def intake_job():
        return job.state()

    @app.post("/api/intake/photo")
    async def intake_photo(request: Request):
        """A webcam photo, as the JPEG itself. Insisting on this content type
        also keeps other websites from posting here."""
        if request.headers.get("content-type") != "image/jpeg":
            raise HTTPException(415, "send a JPEG photo")
        data = bytearray()
        async for chunk in request.stream():
            data += chunk
            if len(data) > intake.MAX_PHOTO_BYTES:
                raise HTTPException(413, "this photo is too large")
        try:
            return {"name": intake.save_photo(bytes(data))}
        except ValueError as e:
            raise HTTPException(400, str(e))

    @app.post("/api/intake/run")
    def intake_run():
        job.start("Intake", ["intake"])
        return job.state()

    @app.post("/api/intake/rerun")
    def intake_rerun(body: RerunBody):
        known = {p["page"] for p in intake_overview()["pages"] if p["can_rerun"]}
        if not body.pages or not set(body.pages) <= known:
            raise HTTPException(400, "choose pages that can be re-run")
        job.start(f"Re-run of {len(body.pages)} page(s)", ["rerun", "--", *body.pages])
        return job.state()

    @app.on_event("shutdown")
    def _cleanup():
        job.stop()

    app.include_router(review_app.router)

    static_dir = config.ROOT / "static"

    @app.get("/")
    def index():
        return FileResponse(str(static_dir / "dashboard.html"))

    # --- ledger + categories ---------------------------------------------

    @app.get("/ledger")
    def ledger_page():
        return FileResponse(str(static_dir / "ledger.html"))

    @app.get("/categories")
    def categories_page():
        return FileResponse(str(static_dir / "categories.html"))

    @app.get("/api/ledger")
    def ledger_data(status: str = "active"):
        import ledger
        conn = _db()
        try:
            return {"rows": ledger.ledger_rows(conn, status),
                    "categories": ledger.categories(conn)}
        except ValueError as e:
            raise HTTPException(400, str(e))
        finally:
            conn.close()

    @app.post("/api/ledger/split")
    def ledger_edit(body: SplitEdit):
        import ledger
        conn = _db()
        try:
            return ledger.set_split(conn, body.split_uid, body.category, body.notes,
                                    fields=body.model_fields_set - {"split_uid"})
        except KeyError as e:
            raise HTTPException(404, str(e))
        except ValueError as e:
            raise HTTPException(400, str(e))
        finally:
            conn.close()

    @app.get("/api/export.csv")
    def export_ledger(status: str = "approved"):
        import ledger
        conn = _db()
        try:
            text = ledger.export_csv(conn, status)
        except ValueError as e:
            raise HTTPException(400, str(e))
        finally:
            conn.close()
        name = f"register-{status}-{time.strftime('%Y%m%d')}.csv"
        return Response(content="\ufeff" + text, media_type="text/csv; charset=utf-8",
                        headers={"Content-Disposition": f'attachment; filename="{name}"'})

    @app.get("/reports")
    def reports_page():
        return FileResponse(str(static_dir / "report.html"))

    def _report(start: str, end: str) -> dict:
        import report
        conn = _db()
        try:
            return report.build(conn, start, end)
        except ValueError as e:
            raise HTTPException(400, str(e))
        finally:
            conn.close()

    @app.get("/api/report")
    def report_data(start: str = "", end: str = ""):
        return _report(start, end)

    @app.get("/api/report.csv")
    def report_csv(view: str = "summary", start: str = "", end: str = ""):
        import report
        data = _report(start, end)
        try:
            text = report.to_csv(data, view)
        except ValueError as e:
            raise HTTPException(400, str(e))
        dates = "-to-".join(d for d in (data["start"], data["end"]) if d) or "all-dates"
        return Response(content="\ufeff" + text, media_type="text/csv; charset=utf-8",
                        headers={"Content-Disposition":
                                 f'attachment; filename="{view}-{dates}.csv"'})

    @app.get("/api/categories")
    def categories_data():
        import ledger
        conn = _db()
        try:
            return {"categories": ledger.categories(conn)}
        finally:
            conn.close()

    @app.post("/api/categories")
    def categories_save(body: CategoriesBody):
        import ledger
        conn = _db()
        try:
            return ledger.save_categories(conn, [c.model_dump() for c in body.categories])
        except ValueError as e:
            raise HTTPException(400, str(e))
        finally:
            conn.close()

    @app.get("/api/categories.csv")
    def categories_export():
        import ledger
        conn = _db()
        try:
            text = ledger.categories_csv(conn)
        finally:
            conn.close()
        return Response(content="\ufeff" + text, media_type="text/csv; charset=utf-8",
                        headers={"Content-Disposition": 'attachment; filename="categories.csv"'})

    app.mount("/static", StaticFiles(directory=str(static_dir)), name="static")
    return app


def serve(page: str = "/") -> None:
    import uvicorn
    import confidence
    conn = _db()
    dates.fill(conn)
    confidence.score_all(conn)                 # an update may score differently
    conn.close()
    url = f"http://{config.DASHBOARD_HOST}:{config.DASHBOARD_PORT}"
    print(f"Dashboard running at {url}  (Ctrl+C to stop)")
    if config.DASHBOARD_OPEN_BROWSER:
        try:
            import webbrowser
            webbrowser.open(url + page)
        except Exception:
            pass
    uvicorn.run(create_app(), host=config.DASHBOARD_HOST, port=config.DASHBOARD_PORT,
                log_level="warning")
