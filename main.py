import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from io import BytesIO
import json
import os
from pathlib import Path
import sqlite3
from typing import Literal
import uuid

from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, Response, StreamingResponse
from pydantic import BaseModel, Field
from pypdf import PdfReader
import segno

BASE_DIR = Path(__file__).resolve().parent
DB_PATH = BASE_DIR / "print_shop.db"
SCHEMA_PATH = BASE_DIR / "schema.sql"
UPLOAD_DIR = BASE_DIR / "uploads"
UPLOAD_DIR.mkdir(exist_ok=True)
MAX_UPLOAD_BYTES = 25 * 1024 * 1024


def require_shop_pin(x_shop_pin: str | None = Header(default=None)) -> None:
    expected = os.getenv("SHOP_PIN", "").strip()
    if expected and x_shop_pin != expected:
        raise HTTPException(status_code=401, detail="Invalid or missing Shopkeeper PIN.")


class EventBroker:
    """In-memory pub/sub broker for Server-Sent Events (SSE)."""

    def __init__(self) -> None:
        self._subscribers: set[asyncio.Queue[str]] = set()

    def subscribe(self) -> asyncio.Queue[str]:
        queue: asyncio.Queue[str] = asyncio.Queue(maxsize=64)
        self._subscribers.add(queue)
        return queue

    def unsubscribe(self, queue: asyncio.Queue[str]) -> None:
        self._subscribers.discard(queue)

    def publish(self, event_type: str, payload: dict | None = None) -> None:
        message = json.dumps({"type": event_type, **(payload or {})})
        for queue in list(self._subscribers):
            if queue.full():
                try:
                    queue.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            try:
                queue.put_nowait(message)
            except asyncio.QueueFull:
                pass


broker = EventBroker()


def get_db() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db() -> None:
    if not SCHEMA_PATH.exists():
        raise FileNotFoundError(f"Missing schema file: {SCHEMA_PATH}")
    with get_db() as conn:
        conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
        cols = {
            row["name"]
            for row in conn.execute("PRAGMA table_info(print_jobs)").fetchall()
        }
        if "payment_mode" not in cols:
            conn.execute(
                "ALTER TABLE print_jobs ADD COLUMN payment_mode TEXT NOT NULL DEFAULT 'cash'"
            )
        if "payment_ref" not in cols:
            conn.execute("ALTER TABLE print_jobs ADD COLUMN payment_ref TEXT")

        rate_cols = {
            row["name"]
            for row in conn.execute("PRAGMA table_info(shop_rates)").fetchall()
        }
        if "upi_id" not in rate_cols:
            conn.execute(
                "ALTER TABLE shop_rates ADD COLUMN upi_id TEXT NOT NULL DEFAULT 'printshop@upi'"
            )


@asynccontextmanager
async def lifespan(_: FastAPI):
    init_db()
    yield


app = FastAPI(title="Smart Print Shop Queue API", lifespan=lifespan)


class StatusUpdate(BaseModel):
    status: Literal["queued", "printing", "ready", "picked_up", "cancelled"]
    payment_status: Literal["unpaid", "paid"] | None = None


class RatesUpdate(BaseModel):
    bw_single_per_page: float = Field(..., gt=0, le=1000)
    bw_duplex_per_page: float = Field(..., gt=0, le=1000)
    color_single_per_page: float = Field(..., gt=0, le=1000)
    color_duplex_per_page: float = Field(..., gt=0, le=1000)
    spiral_binding_fee: float = Field(..., ge=0, le=5000)
    express_max_pages: int = Field(..., ge=1, le=100)
    aging_boost_minutes: int = Field(..., ge=1, le=240)
    upi_id: str = Field("printshop@upi", min_length=3, max_length=100)


@app.get("/", include_in_schema=False)
def serve_customer_page():
    return FileResponse(BASE_DIR / "index.html")


@app.get("/shop", include_in_schema=False)
def serve_shop_dashboard():
    return FileResponse(BASE_DIR / "shop.html")


def count_pdf_pages(file_bytes: bytes) -> int:
    try:
        reader = PdfReader(BytesIO(file_bytes))
        if reader.is_encrypted:
            raise HTTPException(
                status_code=400,
                detail="PDF is password-protected. Please upload an unlocked PDF.",
            )
        pages = len(reader.pages)
        if pages <= 0:
            raise HTTPException(status_code=400, detail="PDF has 0 pages.")
        return pages
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(
            status_code=400, detail=f"Could not read PDF file: {exc}"
        ) from exc


def fetch_rates(conn: sqlite3.Connection) -> dict:
    row = conn.execute("SELECT * FROM shop_rates WHERE id = 1").fetchone()
    if not row:
        conn.execute("INSERT OR IGNORE INTO shop_rates (id) VALUES (1)")
        row = conn.execute("SELECT * FROM shop_rates WHERE id = 1").fetchone()
    return dict(row)


def calculate_quote(
    conn: sqlite3.Connection,
    page_count: int,
    copies: int,
    color_mode: str,
    sides: str,
    binding: bool,
) -> tuple[float, str]:
    rates = fetch_rates(conn)
    rate_map = {
        ("bw", "single"): rates["bw_single_per_page"],
        ("bw", "duplex"): rates["bw_duplex_per_page"],
        ("color", "single"): rates["color_single_per_page"],
        ("color", "duplex"): rates["color_duplex_per_page"],
    }
    per_page = rate_map[(color_mode, sides)]

    total_pages = page_count * copies
    total_price = round(
        (total_pages * per_page) + (rates["spiral_binding_fee"] if binding else 0.0),
        2,
    )
    lane = (
        "express"
        if (total_pages <= rates["express_max_pages"] and not binding)
        else "bulk"
    )
    return total_price, lane


def generate_token(conn: sqlite3.Connection, lane: str) -> str:
    prefix = "E" if lane == "express" else "B"
    rows = conn.execute(
        "SELECT token FROM print_jobs WHERE lane = ?",
        (lane,),
    ).fetchall()
    max_num = 0
    for row in rows:
        parts = row["token"].split("-")
        if len(parts) == 2 and parts[1].isdigit():
            max_num = max(max_num, int(parts[1]))
    return f"{prefix}-{max_num + 1:03d}"


def build_sorted_queue(conn: sqlite3.Connection) -> tuple[int, list[dict]]:
    rates = fetch_rates(conn)
    aging_minutes = rates["aging_boost_minutes"]
    rows = conn.execute(
        """
        SELECT * FROM print_jobs
        WHERE status IN ('queued', 'printing', 'ready')
        """
    ).fetchall()

    now = datetime.now(timezone.utc)
    status_order = {"printing": 0, "ready": 1, "queued": 2}
    enriched: list[tuple[tuple, dict]] = []

    for row in rows:
        created = datetime.strptime(row["created_at"], "%Y-%m-%d %H:%M:%S").replace(
            tzinfo=timezone.utc
        )
        wait_minutes = max(0.0, (now - created).total_seconds() / 60.0)
        is_promoted = row["lane"] == "bulk" and wait_minutes >= aging_minutes
        effective_lane = 0 if (row["lane"] == "express" or is_promoted) else 1

        job_dict = dict(row)
        job_dict["wait_minutes"] = round(wait_minutes, 1)
        job_dict["is_promoted"] = is_promoted

        key = (status_order[row["status"]], effective_lane, row["created_at"], row["id"])
        enriched.append((key, job_dict))

    enriched.sort(key=lambda item: item[0])
    return aging_minutes, [item[1] for item in enriched]


@app.get("/api/rates")
def get_rates():
    with get_db() as conn:
        return fetch_rates(conn)


@app.put("/api/rates", dependencies=[Depends(require_shop_pin)])
def update_rates(payload: RatesUpdate):
    with get_db() as conn:
        conn.execute(
            """
            UPDATE shop_rates
            SET bw_single_per_page = ?,
                bw_duplex_per_page = ?,
                color_single_per_page = ?,
                color_duplex_per_page = ?,
                spiral_binding_fee = ?,
                express_max_pages = ?,
                aging_boost_minutes = ?,
                upi_id = ?
            WHERE id = 1
            """,
            (
                payload.bw_single_per_page,
                payload.bw_duplex_per_page,
                payload.color_single_per_page,
                payload.color_duplex_per_page,
                payload.spiral_binding_fee,
                payload.express_max_pages,
                payload.aging_boost_minutes,
                payload.upi_id.strip(),
            ),
        )
        updated = fetch_rates(conn)
    broker.publish("rates_updated", updated)
    return updated


async def read_and_validate_pdf(file: UploadFile) -> tuple[bytes, int]:
    if not file.filename or not file.filename.lower().endswith(".pdf"):
        raise HTTPException(status_code=400, detail="Only PDF files are supported.")
    data = await file.read()
    if len(data) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="PDF file exceeds 25 MB limit.")
    page_count = count_pdf_pages(data)
    return data, page_count


@app.post("/api/jobs/preview-pages")
async def preview_pdf_pages(file: UploadFile = File(...)):
    """Count pages before confirming upload."""
    _, page_count = await read_and_validate_pdf(file)
    return {"filename": file.filename, "page_count": page_count}


@app.post("/api/jobs", status_code=201)
async def create_print_job(
    customer_name: str = Form(...),
    customer_phone: str | None = Form(None),
    copies: int = Form(1, ge=1, le=500),
    color_mode: Literal["bw", "color"] = Form("bw"),
    sides: Literal["single", "duplex"] = Form("single"),
    binding: bool = Form(False),
    payment_mode: Literal["upi", "card"] = Form("upi"),
    payment_status: Literal["unpaid", "paid"] = Form("unpaid"),
    payment_ref: str | None = Form(None),
    file: UploadFile = File(...),
):
    clean_name = customer_name.strip()
    if not clean_name:
        raise HTTPException(status_code=400, detail="Customer name is required.")
    if payment_status != "paid":
        raise HTTPException(
            status_code=400,
            detail="Online payment confirmation is required before issuing a token.",
        )

    data, page_count = await read_and_validate_pdf(file)

    safe_name = f"{uuid.uuid4().hex}.pdf"
    dest_path = UPLOAD_DIR / safe_name
    dest_path.write_bytes(data)

    with get_db() as conn:
        total_price, lane = calculate_quote(
            conn, page_count, copies, color_mode, sides, binding
        )
        token = generate_token(conn, lane)
        cursor = conn.execute(
            """
            INSERT INTO print_jobs (
                token, customer_name, customer_phone, original_filename,
                stored_filepath, page_count, copies, color_mode, sides,
                binding, lane, total_price, payment_mode, payment_status, payment_ref
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                token,
                clean_name,
                customer_phone.strip() if customer_phone else None,
                file.filename,
                str(dest_path),
                page_count,
                copies,
                color_mode,
                sides,
                int(binding),
                lane,
                total_price,
                payment_mode,
                payment_status,
                payment_ref.strip() if payment_ref else None,
            ),
        )
        job_id = cursor.lastrowid
        job = dict(
            conn.execute("SELECT * FROM print_jobs WHERE id = ?", (job_id,)).fetchone()
        )

    broker.publish("job_created", {"token": job["token"], "lane": job["lane"]})
    return job


@app.get("/api/queue")
def get_smart_queue():
    """Return active jobs sorted by Express priority with anti-starvation aging."""
    with get_db() as conn:
        aging_minutes, sorted_jobs = build_sorted_queue(conn)
    return {
        "count": len(sorted_jobs),
        "aging_boost_minutes": aging_minutes,
        "jobs": sorted_jobs,
    }


@app.get("/api/history")
def get_job_history(limit: int = Query(50, ge=1, le=200)):
    """Return recently completed or cancelled print jobs."""
    with get_db() as conn:
        rows = conn.execute(
            """
            SELECT * FROM print_jobs
            WHERE status IN ('picked_up', 'cancelled')
            ORDER BY updated_at DESC, id DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
    return {"jobs": [dict(r) for r in rows]}


@app.get("/api/stats")
def get_daily_stats():
    """Return today's queue and revenue summary."""
    with get_db() as conn:
        row = conn.execute(
            """
            SELECT
                SUM(CASE WHEN status IN ('queued', 'printing', 'ready') THEN 1 ELSE 0 END) AS active_count,
                SUM(CASE WHEN status = 'picked_up' AND date(updated_at) = date('now') THEN 1 ELSE 0 END) AS completed_today,
                SUM(CASE WHEN status = 'cancelled' AND date(updated_at) = date('now') THEN 1 ELSE 0 END) AS cancelled_today,
                COALESCE(SUM(CASE WHEN payment_status = 'paid' AND date(updated_at) = date('now') THEN total_price ELSE 0 END), 0) AS revenue_today,
                COALESCE(SUM(CASE WHEN status != 'cancelled' AND date(created_at) = date('now') THEN page_count * copies ELSE 0 END), 0) AS pages_today
            FROM print_jobs
            """
        ).fetchone()
    return {
        "active_count": row["active_count"] or 0,
        "completed_today": row["completed_today"] or 0,
        "cancelled_today": row["cancelled_today"] or 0,
        "revenue_today": round(float(row["revenue_today"] or 0.0), 2),
        "pages_today": row["pages_today"] or 0,
    }


@app.get("/api/jobs/{token}")
def get_job_by_token(token: str):
    clean_token = token.strip().upper()
    with get_db() as conn:
        job = conn.execute(
            "SELECT * FROM print_jobs WHERE token = ?", (clean_token,)
        ).fetchone()
        if not job:
            raise HTTPException(status_code=404, detail="Token not found.")
        job_dict = dict(job)
        _, sorted_jobs = build_sorted_queue(conn)

    queued_only = [j for j in sorted_jobs if j["status"] == "queued"]
    printing_count = sum(1 for j in sorted_jobs if j["status"] == "printing")

    if job_dict["status"] == "queued":
        idx = next(
            (i for i, j in enumerate(queued_only) if j["token"] == clean_token), None
        )
        job_dict["queue_position"] = (idx + 1) if idx is not None else None
        job_dict["jobs_ahead"] = (printing_count + idx) if idx is not None else None
    elif job_dict["status"] == "printing":
        job_dict["queue_position"] = 0
        job_dict["jobs_ahead"] = 0
    else:
        job_dict["queue_position"] = None
        job_dict["jobs_ahead"] = None

    return job_dict


@app.get("/api/jobs/{job_id}/file")
def download_job_pdf(job_id: int):
    """Serve the PDF to the shopkeeper's browser for 1-click printing."""
    with get_db() as conn:
        job = conn.execute(
            "SELECT original_filename, stored_filepath FROM print_jobs WHERE id = ?",
            (job_id,),
        ).fetchone()
    if not job or not job["stored_filepath"]:
        raise HTTPException(status_code=404, detail="File not available.")
    path = Path(job["stored_filepath"])
    if not path.exists():
        raise HTTPException(status_code=404, detail="File missing on disk.")
    return FileResponse(path, media_type="application/pdf", filename=job["original_filename"])


@app.patch("/api/jobs/{job_id}/status", dependencies=[Depends(require_shop_pin)])
def update_job_status(job_id: int, payload: StatusUpdate):
    with get_db() as conn:
        job = conn.execute("SELECT * FROM print_jobs WHERE id = ?", (job_id,)).fetchone()
        if not job:
            raise HTTPException(status_code=404, detail="Job not found.")

        stored_path = job["stored_filepath"]
        if payload.status in ("picked_up", "cancelled") and stored_path:
            file_path = Path(stored_path)
            if file_path.exists():
                os.remove(file_path)
            stored_path = None

        payment_status = payload.payment_status or job["payment_status"]
        conn.execute(
            """
            UPDATE print_jobs
            SET status = ?, payment_status = ?, stored_filepath = ?, updated_at = datetime('now')
            WHERE id = ?
            """,
            (payload.status, payment_status, stored_path, job_id),
        )
        updated = dict(
            conn.execute("SELECT * FROM print_jobs WHERE id = ?", (job_id,)).fetchone()
        )

    broker.publish(
        "job_updated",
        {"token": updated["token"], "status": updated["status"]},
    )
    return updated


@app.get("/api/qr")
def generate_qr_svg(request: Request, url: str | None = None):
    """Generate a crisp SVG QR code for the customer upload URL."""
    target = (url or str(request.base_url)).strip()
    qr = segno.make(target, error="m")
    buf = BytesIO()
    qr.save(buf, kind="svg", scale=6, border=2, dark="#111827")
    return Response(content=buf.getvalue(), media_type="image/svg+xml")


@app.get("/api/events")
async def stream_events(request: Request):
    """Server-Sent Events stream for real-time queue and token updates."""
    queue = broker.subscribe()

    async def event_generator():
        try:
            yield 'data: {"type": "connected"}\n\n'
            while True:
                if await request.is_disconnected():
                    break
                try:
                    msg = await asyncio.wait_for(queue.get(), timeout=25.0)
                    yield f"data: {msg}\n\n"
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"
        finally:
            broker.unsubscribe(queue)

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
