import sqlite3
import os
import logging
from flask import g
from werkzeug.security import generate_password_hash


def validate_meter_reading_order(db, household_id, meter_reading, reading_date, reading_id=None):
    rows = db.execute(
        """
        SELECT id, meter_reading, reading_date
        FROM readings
        WHERE household_id = ?
        ORDER BY reading_date, id
        """,
        (household_id,),
    ).fetchall()
    target_key = (reading_date, reading_id if reading_id is not None else float("inf"))
    previous = None
    next_reading = None
    for row in rows:
        if row["id"] == reading_id:
            continue
        key = (row["reading_date"], row["id"])
        if key < target_key:
            previous = row
        elif key > target_key:
            next_reading = row
            break

    if previous and meter_reading < float(previous["meter_reading"]):
        raise ValueError(
            "Meter reading cannot be lower than the previous reading "
            f"({float(previous['meter_reading']):.2f} kWh)."
        )
    if next_reading and meter_reading > float(next_reading["meter_reading"]):
        raise ValueError(
            "Meter reading cannot be higher than the next reading "
            f"({float(next_reading['meter_reading']):.2f} kWh)."
        )


def recalculate_household_usage(db, household_id):
    rows = db.execute(
        """
        SELECT id, meter_reading, reading_date, notes
        FROM readings
        WHERE household_id = ?
        ORDER BY reading_date, id
        """,
        (household_id,),
    ).fetchall()
    previous_meter_reading = 0
    is_baseline = None
    updates = []
    for row in rows:
        meter_reading = float(row["meter_reading"])
        if previous_meter_reading is not None and meter_reading < previous_meter_reading:
            raise ValueError(
                f"Reading on {row['reading_date']} ({meter_reading:.2f} kWh) is below "
                f"the previous meter reading ({previous_meter_reading:.2f} kWh)."
            )
        if is_baseline is None:
            # A brand-new meter starts at 0, so the first reading of a
            # household is its usage unless it is an explicit baseline
            # reading (seed data marks those with a "baseline" note).
            is_baseline = "baseline" in str(row["notes"] or "").lower()
            kwh_used = 0 if is_baseline else round(meter_reading, 2)
        else:
            kwh_used = round(meter_reading - previous_meter_reading, 2)
        updates.append((kwh_used, row["id"]))
        previous_meter_reading = meter_reading
    db.executemany("UPDATE readings SET kwh_used = ? WHERE id = ?", updates)


def get_db(database):
    if "db" not in g:
        g.db = sqlite3.connect(database)
        g.db.row_factory = sqlite3.Row
    return g.db


def close_db(error=None):
    db = g.pop("db", None)
    if db is not None:
        db.close()


def init_db(database):
    database_dir = os.path.dirname(database)
    if database_dir:
        os.makedirs(database_dir, exist_ok=True)
    db = sqlite3.connect(database)
    db.row_factory = sqlite3.Row
    db.executescript(
        """
        CREATE TABLE IF NOT EXISTS utility_providers (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            contact TEXT,
            address TEXT,
            status TEXT NOT NULL DEFAULT 'pending',
            user_id INTEGER UNIQUE,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY(user_id) REFERENCES users(id)
        );
        CREATE TABLE IF NOT EXISTS households (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            address TEXT,
            city TEXT,
            current_rate REAL DEFAULT 12.0,
            utility_provider_id INTEGER,
            join_code TEXT UNIQUE,
            created_by_user_id INTEGER,
            FOREIGN KEY(utility_provider_id) REFERENCES utility_providers(id)
        );
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            username TEXT UNIQUE NOT NULL,
            email TEXT UNIQUE,
            password_hash TEXT NOT NULL,
            role TEXT NOT NULL,
            household_id INTEGER,
            is_active INTEGER NOT NULL DEFAULT 1,
            FOREIGN KEY(household_id) REFERENCES households(id)
        );
        CREATE TABLE IF NOT EXISTS readings (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            household_id INTEGER NOT NULL,
            meter_reading REAL NOT NULL,
            kwh_used REAL NOT NULL,
            reading_date TEXT NOT NULL,
            notes TEXT,
            verification_status TEXT NOT NULL DEFAULT 'pending',
            FOREIGN KEY(household_id) REFERENCES households(id)
        );
        CREATE TABLE IF NOT EXISTS bills (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            household_id INTEGER NOT NULL,
            billing_month TEXT NOT NULL,
            kwh_used REAL NOT NULL,
            amount REAL NOT NULL,
            status TEXT DEFAULT 'unpaid',
            FOREIGN KEY(household_id) REFERENCES households(id)
        );
        CREATE TABLE IF NOT EXISTS pipeline_runs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            started_at TEXT,
            finished_at TEXT,
            status TEXT,
            summary TEXT
        );
        CREATE TABLE IF NOT EXISTS pipeline_stages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            run_id INTEGER,
            stage_name TEXT,
            status TEXT,
            records_in INTEGER,
            records_out INTEGER,
            errors INTEGER,
            runtime_ms INTEGER,
            FOREIGN KEY(run_id) REFERENCES pipeline_runs(id)
        );
        CREATE TABLE IF NOT EXISTS electricity_rates (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            utility_provider_id INTEGER,
            household_id INTEGER,
            rate_per_kwh REAL NOT NULL,
            effective_date TEXT NOT NULL,
            created_by INTEGER,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY(utility_provider_id) REFERENCES utility_providers(id),
            FOREIGN KEY(household_id) REFERENCES households(id),
            FOREIGN KEY(created_by) REFERENCES users(id)
        );
        CREATE TABLE IF NOT EXISTS rate_proposals (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            utility_provider_id INTEGER NOT NULL,
            rate_per_kwh REAL NOT NULL CHECK(rate_per_kwh >= 0),
            effective_date TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending'
                CHECK(status IN ('pending', 'approved', 'rejected')),
            submitted_by INTEGER NOT NULL,
            reviewed_by INTEGER,
            reviewed_at TEXT,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY(utility_provider_id) REFERENCES utility_providers(id),
            FOREIGN KEY(submitted_by) REFERENCES users(id),
            FOREIGN KEY(reviewed_by) REFERENCES users(id)
        );
        CREATE TABLE IF NOT EXISTS system_logs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER,
            username TEXT,
            action TEXT NOT NULL,
            details TEXT,
            level TEXT NOT NULL DEFAULT 'info',
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY(user_id) REFERENCES users(id)
        );
        CREATE TABLE IF NOT EXISTS appliances (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL UNIQUE,
            wattage REAL NOT NULL,
            is_active INTEGER NOT NULL DEFAULT 1
        );
        CREATE TABLE IF NOT EXISTS household_appliances (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            household_id INTEGER NOT NULL,
            name TEXT NOT NULL,
            wattage REAL NOT NULL CHECK(wattage > 0),
            hours_per_day REAL NOT NULL CHECK(hours_per_day >= 0 AND hours_per_day <= 24),
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY(household_id) REFERENCES households(id) ON DELETE CASCADE
        );
        CREATE INDEX IF NOT EXISTS idx_household_appliances_household
        ON household_appliances(household_id);
        CREATE TABLE IF NOT EXISTS saving_suggestions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT NOT NULL,
            description TEXT NOT NULL,
            is_active INTEGER NOT NULL DEFAULT 1,
            utility_provider_id INTEGER REFERENCES utility_providers(id),
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        );
        """
    )
    existing_columns = {
        table: {row[1] for row in db.execute(f"PRAGMA table_info({table})")}
        for table in ("users", "households", "readings")
    }
    if "is_active" not in existing_columns["users"]:
        db.execute("ALTER TABLE users ADD COLUMN is_active INTEGER NOT NULL DEFAULT 1")
    if "utility_provider_id" not in existing_columns["households"]:
        db.execute("ALTER TABLE households ADD COLUMN utility_provider_id INTEGER")
    if "created_by_user_id" not in existing_columns["households"]:
        db.execute("ALTER TABLE households ADD COLUMN created_by_user_id INTEGER")
    if "join_code" not in existing_columns["households"]:
        # SQLite cannot ALTER TABLE ADD COLUMN with UNIQUE, so add it plain.
        db.execute("ALTER TABLE households ADD COLUMN join_code TEXT")
    # Repair existing databases too: older schemas or interrupted migrations
    # can already have the column while leaving existing households unassigned.
    import secrets as _secrets
    for row in db.execute("SELECT id FROM households WHERE join_code IS NULL OR join_code = ''").fetchall():
        db.execute(
            "UPDATE households SET join_code = ? WHERE id = ?",
            (_secrets.token_hex(4).upper(), row["id"]),
        )
    db.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_households_join_code ON households(join_code)")
    if "email" not in existing_columns["users"]:
        db.execute("ALTER TABLE users ADD COLUMN email TEXT")
        db.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_users_email ON users(email)")
    if "verification_status" not in existing_columns["readings"]:
        db.execute("ALTER TABLE readings ADD COLUMN verification_status TEXT NOT NULL DEFAULT 'pending'")
    db.execute("UPDATE users SET role = 'household_member' WHERE role = 'household'")
    db.execute("UPDATE users SET is_active = 0 WHERE role = 'utility'")
    suggestion_columns = {
        row[1] for row in db.execute("PRAGMA table_info(saving_suggestions)")
    }
    if "utility_provider_id" not in suggestion_columns:
        db.execute("ALTER TABLE saving_suggestions ADD COLUMN utility_provider_id INTEGER")
    db.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_saving_suggestions_provider
        ON saving_suggestions(utility_provider_id, is_active)
        """
    )
    db.commit()
    if db.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 0:
        seed_database(db)
    households = db.execute(
        "SELECT DISTINCT household_id FROM readings ORDER BY household_id"
    ).fetchall()
    for household in households:
        household_id = household["household_id"]
        try:
            recalculate_household_usage(db, household_id)
        except ValueError as exc:
            logging.getLogger(__name__).error(
                "Could not recalculate readings for household %s: %s",
                household_id,
                exc,
            )
    db.commit()
    db.close()


def seed_database(db):
    import random
    import secrets
    from datetime import date, timedelta

    households = []
    for i in range(1, 21):
        cur = db.execute(
            "INSERT INTO households(name,address,city,current_rate,join_code) VALUES (?, ?, ?, ?, ?)",
            (f"Household {i:02d}", f"Block {i}, Poblacion", "Urdaneta City", 12.0 + (i % 4) * 0.25, secrets.token_hex(4).upper()),
        )
        households.append(cur.lastrowid)

    users = []
    for i, household_id in enumerate(households):
        users.append((f"Homeowner {i+1:02d}", f"household{i+1:02d}", "house123", "homeowner", household_id, f"household{i+1:02d}@example.com"))
    for name, username, password, role, household_id, email in users:
        db.execute(
            "INSERT INTO users(name,username,email,password_hash,role,household_id) VALUES (?, ?, ?, ?, ?, ?)",
            (name, username, email, generate_password_hash(password), role, household_id),
        )

    random.seed(42)
    today = date.today()
    for household_id in households:
        baseline = random.randint(1000, 1300)
        baseline_date = today - timedelta(days=180)
        db.execute(
            "INSERT INTO readings(household_id,meter_reading,kwh_used,reading_date,notes) VALUES (?, ?, 0, ?, ?)",
            (household_id, float(baseline), baseline_date.isoformat(), "Seed baseline reading"),
        )
        previous = baseline
        current_rate = db.execute(
            "SELECT current_rate FROM households WHERE id = ?", (household_id,)
        ).fetchone()[0]
        for month in range(6):
            used = random.randint(110, 330)
            previous += used
            day = today - timedelta(days=30 * (5 - month))
            db.execute(
                "INSERT INTO readings(household_id,meter_reading,kwh_used,reading_date,notes) VALUES (?, ?, ?, ?, ?)",
                (household_id, float(previous), float(used), day.isoformat(), "Seed sample reading"),
            )
            amount = round(used * current_rate, 2)
            db.execute(
                "INSERT INTO bills(household_id,billing_month,kwh_used,amount,status) VALUES (?, ?, ?, ?, ?)",
                (household_id, day.strftime("%Y-%m"), float(used), amount, "paid" if month % 2 else "unpaid"),
            )
    db.commit()
