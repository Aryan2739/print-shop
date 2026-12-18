from io import BytesIO
from pathlib import Path

from fastapi.testclient import TestClient
from pypdf import PdfWriter
import pytest

import main


def make_pdf_bytes(num_pages: int) -> bytes:
    writer = PdfWriter()
    for _ in range(num_pages):
        writer.add_blank_page(width=200, height=200)
    buf = BytesIO()
    writer.write(buf)
    return buf.getvalue()


@pytest.fixture()
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db_path = tmp_path / "test_print_shop.db"
    upload_dir = tmp_path / "uploads"
    upload_dir.mkdir()

    monkeypatch.setattr(main, "DB_PATH", db_path)
    monkeypatch.setattr(main, "UPLOAD_DIR", upload_dir)
    main.init_db()

    with TestClient(main.app) as c:
        yield c


def test_pages_and_rates(client: TestClient):
    assert client.get("/").status_code == 200
    assert client.get("/shop").status_code == 200

    r = client.get("/api/rates")
    assert r.status_code == 200
    rates = r.json()
    assert rates["bw_single_per_page"] == 2.0

    updated = client.put(
        "/api/rates",
        json={
            "bw_single_per_page": 3.0,
            "bw_duplex_per_page": 2.0,
            "color_single_per_page": 12.0,
            "color_duplex_per_page": 9.0,
            "spiral_binding_fee": 40.0,
            "express_max_pages": 6,
            "aging_boost_minutes": 15,
        },
    )
    assert updated.status_code == 200
    assert updated.json()["bw_single_per_page"] == 3.0
    assert updated.json()["express_max_pages"] == 6


def test_preview_pages_validation(client: TestClient):
    pdf_bytes = make_pdf_bytes(3)
    res = client.post(
        "/api/jobs/preview-pages",
        files={"file": ("notes.pdf", pdf_bytes, "application/pdf")},
    )
    assert res.status_code == 200
    assert res.json() == {"filename": "notes.pdf", "page_count": 3}

    bad = client.post(
        "/api/jobs/preview-pages",
        files={"file": ("notes.txt", b"hello", "text/plain")},
    )
    assert bad.status_code == 400


def test_smart_queue_and_aging_promotion(client: TestClient):
    # Create a bulk job first (10 pages)
    bulk = client.post(
        "/api/jobs",
        data={
            "customer_name": "Bulk User",
            "copies": "1",
            "color_mode": "bw",
            "sides": "single",
            "binding": "false",
            "payment_mode": "upi",
            "payment_status": "paid",
        },
        files={"file": ("thesis.pdf", make_pdf_bytes(10), "application/pdf")},
    )
    assert bulk.status_code == 201
    bulk_job = bulk.json()
    assert bulk_job["token"] == "B-001"
    assert bulk_job["lane"] == "bulk"

    # Create an express job second (2 pages)
    express = client.post(
        "/api/jobs",
        data={
            "customer_name": "Express User",
            "copies": "1",
            "color_mode": "bw",
            "sides": "single",
            "binding": "false",
            "payment_mode": "card",
            "payment_status": "paid",
        },
        files={"file": ("ticket.pdf", make_pdf_bytes(2), "application/pdf")},
    )
    assert express.status_code == 201
    express_job = express.json()
    assert express_job["token"] == "E-001"
    assert express_job["lane"] == "express"

    # Express should be ahead of Bulk
    queue = client.get("/api/queue").json()
    assert [j["token"] for j in queue["jobs"]] == ["E-001", "B-001"]

    # Token lookup should reflect queue positions
    e_lookup = client.get("/api/jobs/e-001").json()
    assert e_lookup["queue_position"] == 1
    assert e_lookup["jobs_ahead"] == 0

    b_lookup = client.get("/api/jobs/B-001").json()
    assert b_lookup["queue_position"] == 2
    assert b_lookup["jobs_ahead"] == 1

    # Age the bulk job by 20 minutes -> promoted ahead of E-001
    with main.get_db() as conn:
        conn.execute(
            "UPDATE print_jobs SET created_at = datetime('now', '-20 minutes') WHERE token = 'B-001'"
        )
    queue_after = client.get("/api/queue").json()
    assert [j["token"] for j in queue_after["jobs"]] == ["B-001", "E-001"]
    assert queue_after["jobs"][0]["is_promoted"] is True


def test_status_lifecycle_history_stats_and_qr(client: TestClient):
    res = client.post(
        "/api/jobs",
        data={
            "customer_name": "Aryan",
            "copies": "2",
            "color_mode": "color",
            "sides": "single",
            "binding": "false",
            "payment_mode": "upi",
            "payment_status": "paid",
            "payment_ref": "UTR998877",
        },
        files={"file": ("slides.pdf", make_pdf_bytes(2), "application/pdf")},
    )
    assert res.status_code == 201
    job = res.json()
    assert job["payment_mode"] == "upi"
    assert job["payment_status"] == "paid"
    assert job["payment_ref"] == "UTR998877"
    stored_path = Path(job["stored_filepath"])
    assert stored_path.exists()

    # Blank name rejected
    blank = client.post(
        "/api/jobs",
        data={"customer_name": "   "},
        files={"file": ("slides.pdf", make_pdf_bytes(1), "application/pdf")},
    )
    assert blank.status_code == 400

    # Mark printing -> ready -> picked_up (paid)
    assert client.patch(f"/api/jobs/{job['id']}/status", json={"status": "printing"}).status_code == 200
    assert client.patch(f"/api/jobs/{job['id']}/status", json={"status": "ready"}).status_code == 200
    picked = client.patch(
        f"/api/jobs/{job['id']}/status",
        json={"status": "picked_up", "payment_status": "paid"},
    )
    assert picked.status_code == 200
    assert picked.json()["stored_filepath"] is None
    assert not stored_path.exists()

    # History and stats
    history = client.get("/api/history").json()
    assert len(history["jobs"]) == 1
    assert history["jobs"][0]["token"] == job["token"]

    stats = client.get("/api/stats").json()
    assert stats["active_count"] == 0
    assert stats["completed_today"] == 1
    assert stats["revenue_today"] == 40.0
    assert stats["pages_today"] == 4

    # QR SVG
    qr = client.get("/api/qr?url=http://localhost:8000/")
    assert qr.status_code == 200
    assert qr.headers["content-type"].startswith("image/svg+xml")
    assert "<svg" in qr.text


def test_token_never_collides_with_previous_days(client: TestClient):
    with main.get_db() as conn:
        conn.execute(
            """
            INSERT INTO print_jobs (
                token, customer_name, original_filename, page_count,
                copies, color_mode, sides, binding, lane, total_price,
                status, created_at, updated_at
            ) VALUES (
                'E-001', 'Old User', 'old.pdf', 1,
                1, 'bw', 'single', 0, 'express', 2.0,
                'picked_up', '2026-11-19 10:00:00', '2026-11-19 10:05:00'
            )
            """
        )

    res = client.post(
        "/api/jobs",
        data={
            "customer_name": "New User",
            "copies": "1",
            "color_mode": "bw",
            "sides": "single",
            "binding": "false",
            "payment_mode": "upi",
            "payment_status": "paid",
        },
        files={"file": ("new.pdf", make_pdf_bytes(1), "application/pdf")},
    )
    assert res.status_code == 201
    assert res.json()["token"] == "E-002"


def test_mandatory_online_payment_and_shop_pin(client: TestClient, monkeypatch: pytest.MonkeyPatch):
    # Unpaid job is rejected
    unpaid = client.post(
        "/api/jobs",
        data={
            "customer_name": "Unpaid User",
            "payment_mode": "upi",
            "payment_status": "unpaid",
        },
        files={"file": ("doc.pdf", make_pdf_bytes(1), "application/pdf")},
    )
    assert unpaid.status_code == 400

    # Cash mode is rejected
    cash = client.post(
        "/api/jobs",
        data={
            "customer_name": "Cash User",
            "payment_mode": "cash",
            "payment_status": "paid",
        },
        files={"file": ("doc.pdf", make_pdf_bytes(1), "application/pdf")},
    )
    assert cash.status_code == 422

    # Optional SHOP_PIN protection
    monkeypatch.setenv("SHOP_PIN", "4321")
    rates_payload = {
        "bw_single_per_page": 2.0,
        "bw_duplex_per_page": 1.5,
        "color_single_per_page": 10.0,
        "color_duplex_per_page": 8.0,
        "spiral_binding_fee": 30.0,
        "express_max_pages": 5,
        "aging_boost_minutes": 10,
        "upi_id": "printshop@upi",
    }
    assert client.put("/api/rates", json=rates_payload).status_code == 401
    assert client.put("/api/rates", json=rates_payload, headers={"X-Shop-Pin": "4321"}).status_code == 200
