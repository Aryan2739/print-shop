# PrintQueue — Smart Print Shop Queue

A lightweight FastAPI + SQLite web application for managing print shop queues over local Wi-Fi. Customers upload PDFs, get an instant price quote, optionally complete UPI/Card payment before receiving their token, and track their live queue position.

## Features

- **Smart Priority Queue:** Separates quick **Express** jobs from **Bulk** jobs, with automatic anti-starvation aging promotion after a configurable wait time.
- **Instant PDF Page Counting:** Counts pages server-side via `pypdf` before confirming an order.
- **Payment Mode & Pre-Token Payment:** Supports Cash at Counter, UPI / QR (with scannable `upi://pay` QR generation), and Card, requiring payment confirmation before issuing tokens for digital payments.
- **Live Updates (SSE):** Real-time updates via Server-Sent Events (`/api/events`) for both the customer token tracker and the shopkeeper dashboard.
- **Shopkeeper Dashboard (`/shop`):**
  - Active Queue with `Promoted` badges, wait times, 1-click PDF viewing/printing, and status controls (`Printing`, `Ready`, `Picked Up`, `Cancel`).
  - Daily stats bar (Active Jobs, Completed Today, Revenue Today, Pages Today) and optional sound alerts for new jobs.
  - Completed/Cancelled **History** tab.
  - **Rates & QR** tab to edit per-page pricing, binding fee, Express page threshold, aging boost minutes, Shop UPI ID, and printable counter QR code.

## Setup & Run

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
uvicorn main:app --reload --host 0.0.0.0 --port 8000
```

- **Customer Upload & Tracker:** `http://localhost:8000/`
- **Shopkeeper Dashboard:** `http://localhost:8000/shop`
- **API Docs:** `http://localhost:8000/docs`

## Running Tests

```powershell
pytest -v
```

## Note on Public Deployment

This app is designed for **local shop Wi-Fi** use. If you deploy it to the open internet, add authentication for `/shop` and admin endpoints, upload size/rate limits, server-side payment gateway verification, and HTTPS.
