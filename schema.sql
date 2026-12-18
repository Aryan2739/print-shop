-- Print Shop Smart Queue - SQLite Schema

PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;

-- Configurable shop pricing (in INR or local currency)
CREATE TABLE IF NOT EXISTS shop_rates (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    bw_single_per_page REAL NOT NULL DEFAULT 2.0,
    bw_duplex_per_page REAL NOT NULL DEFAULT 1.5,
    color_single_per_page REAL NOT NULL DEFAULT 10.0,
    color_duplex_per_page REAL NOT NULL DEFAULT 8.0,
    spiral_binding_fee REAL NOT NULL DEFAULT 30.0,
    express_max_pages INTEGER NOT NULL DEFAULT 5,
    aging_boost_minutes INTEGER NOT NULL DEFAULT 10,
    upi_id TEXT NOT NULL DEFAULT 'printshop@upi'
);

INSERT OR IGNORE INTO shop_rates (id) VALUES (1);

-- Print jobs table
CREATE TABLE IF NOT EXISTS print_jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    token TEXT NOT NULL UNIQUE,              -- e.g., E-001 (Express) or B-001 (Bulk)
    customer_name TEXT NOT NULL,
    customer_phone TEXT,
    original_filename TEXT NOT NULL,
    stored_filepath TEXT,                    -- Cleared after pickup to save disk space
    page_count INTEGER NOT NULL CHECK (page_count > 0),
    copies INTEGER NOT NULL DEFAULT 1 CHECK (copies > 0),
    color_mode TEXT NOT NULL CHECK (color_mode IN ('bw', 'color')),
    sides TEXT NOT NULL CHECK (sides IN ('single', 'duplex')),
    binding INTEGER NOT NULL DEFAULT 0 CHECK (binding IN (0, 1)),
    lane TEXT NOT NULL CHECK (lane IN ('express', 'bulk')),
    total_price REAL NOT NULL CHECK (total_price >= 0),
    payment_mode TEXT NOT NULL DEFAULT 'cash' CHECK (payment_mode IN ('cash', 'upi', 'card')),
    payment_status TEXT NOT NULL DEFAULT 'unpaid' CHECK (payment_status IN ('unpaid', 'paid')),
    payment_ref TEXT,
    status TEXT NOT NULL DEFAULT 'queued' CHECK (status IN ('queued', 'printing', 'ready', 'picked_up', 'cancelled')),
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);

-- Indexes for fast queue ordering and token lookups
CREATE INDEX IF NOT EXISTS idx_jobs_status_lane ON print_jobs (status, lane, created_at);
CREATE INDEX IF NOT EXISTS idx_jobs_token ON print_jobs (token);