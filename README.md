# PrintQueue — Smart Print Shop Queue

A lightweight FastAPI + SQLite web application for managing print shop queues. Customers upload PDFs, get an instant price quote, complete mandatory online payment (UPI or Card) before receiving their token, and track their live queue position.

## Live Demo (Render)

- **Customer Upload & Tracker:** https://print-shop-3l0u.onrender.com/
- **Shopkeeper Dashboard:** https://print-shop-3l0u.onrender.com/shop
- **API Docs:** https://print-shop-3l0u.onrender.com/docs

> Note: Hosted on Render's free tier—the first request after inactivity may take ~50 seconds to wake up.

## Demo Video

https://github.com/Aryan2739/print-shop/raw/main/assets/printqueue-brag.mp4

> [Watch / Download Demo Video (1080p MP4)](assets/printqueue-brag.mp4)

## Features

- **Smart Priority Queue:** Separates quick **Express** jobs from **Bulk** jobs, with automatic anti-starvation aging promotion after a configurable wait time.
- **Instant PDF Page Counting:** Counts pages server-side via `pypdf` before confirming an order (25 MB upload limit).
- **Mandatory Online Payment & Sample QR:** Requires online payment confirmation (`UPI / QR` with a scannable sample `upi://pay` QR code, or `Card`) before issuing a token number.
- **Live Updates (SSE):** Real-time updates via Server-Sent Events (`/api/events`) for both the customer token tracker and the shopkeeper dashboard.
- **Shopkeeper Dashboard (`/shop`):**
  - Active Queue with `Promoted` badges, wait times, 1-click PDF viewing/printing, and status controls (`Printing`, `Ready`, `Picked Up`, `Cancel`).
  - Daily stats bar (Active Jobs, Completed Today, Revenue Today, Pages Today) and optional sound alerts for new jobs.
  - Completed/Cancelled **History** tab.
  - **Rates & QR** tab to edit per-page pricing, binding fee, Express page threshold, aging boost minutes, Shop UPI ID, and printable counter QR code.

## Setup & Run Locally

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
uvicorn main:app --reload --host 0.0.0.0 --port 8000
```

- **Customer Upload & Tracker:** `http://localhost:8000/`
- **Shopkeeper Dashboard:** `http://localhost:8000/shop`
- **API Docs:** `http://localhost:8000/docs`


