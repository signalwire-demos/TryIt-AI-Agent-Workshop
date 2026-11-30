"""SQLite database layer for the Cabby taxi-booking demo (showcase port).

Ported from docs/signalwire-demos/cabby/database.py. The path is read at
call time (not import) via CABBY_DB_PATH, mirroring
experiences/utility/mock_utility_db.py, so tests can point it at a tmp
file by monkeypatching the env var before a query runs.
"""
import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path

_APP_ROOT = Path(__file__).resolve().parents[2]


def _db_path() -> str:
    return os.getenv("CABBY_DB_PATH", str(_APP_ROOT / "cabby.db"))


@contextmanager
def _connect():
    """Context manager that guarantees connection cleanup."""
    conn = sqlite3.connect(_db_path())
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        yield conn
    finally:
        conn.close()


class Database:
    """Same interface as the upstream demo's Database class, but the path
    is resolved fresh on every connection instead of pinned in __init__."""

    def _connect(self):
        return _connect()

    def initialize(self):
        """Create tables idempotently."""
        with _connect() as conn:
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS customers (
                    id            INTEGER PRIMARY KEY AUTOINCREMENT,
                    phone         TEXT UNIQUE NOT NULL,
                    name          TEXT NOT NULL,
                    home_address  TEXT,
                    home_lat      REAL,
                    home_lng      REAL,
                    work_address  TEXT,
                    work_lat      REAL,
                    work_lng      REAL,
                    created_at    TEXT NOT NULL DEFAULT (datetime('now'))
                );

                CREATE TABLE IF NOT EXISTS trips (
                    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
                    customer_id         INTEGER NOT NULL REFERENCES customers(id),
                    pickup_address      TEXT NOT NULL,
                    pickup_lat          REAL NOT NULL,
                    pickup_lng          REAL NOT NULL,
                    destination_address TEXT NOT NULL,
                    destination_lat     REAL NOT NULL,
                    destination_lng     REAL NOT NULL,
                    distance_meters     INTEGER,
                    duration_seconds    INTEGER,
                    fare_estimate       REAL,
                    status              TEXT NOT NULL DEFAULT 'pending'
                                        CHECK(status IN ('pending','confirmed','completed','cancelled')),
                    created_at          TEXT NOT NULL DEFAULT (datetime('now')),
                    updated_at          TEXT NOT NULL DEFAULT (datetime('now'))
                );

                CREATE INDEX IF NOT EXISTS idx_trips_customer_status ON trips(customer_id, status);
                CREATE INDEX IF NOT EXISTS idx_customers_phone ON customers(phone);
            """)
            conn.commit()

    def get_customer_by_phone(self, phone):
        """Look up customer by phone number."""
        with _connect() as conn:
            row = conn.execute(
                "SELECT * FROM customers WHERE phone = ?", (phone,)
            ).fetchone()
            return dict(row) if row else None

    def create_customer(self, phone, name):
        """Register a new customer, or update the name if the phone already exists."""
        with _connect() as conn:
            conn.execute(
                "INSERT INTO customers (phone, name) VALUES (?, ?) "
                "ON CONFLICT(phone) DO UPDATE SET name = excluded.name",
                (phone, name)
            )
            conn.commit()
            row = conn.execute(
                "SELECT * FROM customers WHERE phone = ?", (phone,)
            ).fetchone()
            return dict(row) if row else None

    def update_customer_address(self, customer_id, address_type, address, lat, lng):
        """Save home or work address for a customer."""
        if address_type not in ("home", "work"):
            raise ValueError("address_type must be 'home' or 'work'")
        with _connect() as conn:
            conn.execute(
                f"UPDATE customers SET {address_type}_address = ?, "
                f"{address_type}_lat = ?, {address_type}_lng = ? WHERE id = ?",
                (address, lat, lng, customer_id)
            )
            conn.commit()

    def create_trip(self, customer_id, pickup_address, pickup_lat, pickup_lng,
                    destination_address, destination_lat, destination_lng,
                    distance_meters, duration_seconds, fare_estimate):
        """Create a new trip booking."""
        with _connect() as conn:
            cursor = conn.execute(
                """INSERT INTO trips (customer_id, pickup_address, pickup_lat, pickup_lng,
                   destination_address, destination_lat, destination_lng,
                   distance_meters, duration_seconds, fare_estimate)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (customer_id, pickup_address, pickup_lat, pickup_lng,
                 destination_address, destination_lat, destination_lng,
                 distance_meters, duration_seconds, fare_estimate)
            )
            conn.commit()
            trip_id = cursor.lastrowid
            row = conn.execute("SELECT * FROM trips WHERE id = ?", (trip_id,)).fetchone()
            return dict(row) if row else None

    def get_recent_trips(self, customer_id, limit=5):
        """Get recent trips for a customer."""
        with _connect() as conn:
            rows = conn.execute(
                "SELECT * FROM trips WHERE customer_id = ? ORDER BY created_at DESC LIMIT ?",
                (customer_id, limit)
            ).fetchall()
            return [dict(r) for r in rows]

    def get_pending_trip(self, customer_id):
        """Get the current pending trip for a customer."""
        with _connect() as conn:
            row = conn.execute(
                "SELECT * FROM trips WHERE customer_id = ? AND status = 'pending' "
                "ORDER BY created_at DESC LIMIT 1",
                (customer_id,)
            ).fetchone()
            return dict(row) if row else None

    def cancel_trip(self, trip_id):
        """Cancel a pending trip."""
        with _connect() as conn:
            conn.execute(
                "UPDATE trips SET status = 'cancelled', updated_at = datetime('now') "
                "WHERE id = ? AND status = 'pending'",
                (trip_id,)
            )
            conn.commit()

    def get_all_bookings(self):
        """All trips joined with customer info, newest first — dashboard feed."""
        with _connect() as conn:
            rows = conn.execute(
                """SELECT t.id, t.pickup_address, t.destination_address,
                          t.distance_meters, t.duration_seconds, t.fare_estimate,
                          t.status, t.created_at, t.updated_at,
                          c.name AS customer_name, c.phone AS customer_phone
                   FROM trips t
                   JOIN customers c ON t.customer_id = c.id
                   ORDER BY t.created_at DESC"""
            ).fetchall()
            return [dict(r) for r in rows]


def ensure_db():
    """Create the schema idempotently. Mirrors mock_utility_db.ensure_db()'s
    call shape so CabbyAgent.__init__ can call it the same way."""
    db = Database()
    db.initialize()
    return db
