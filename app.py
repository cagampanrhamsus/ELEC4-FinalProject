import os
import sqlite3
import math
from functools import wraps
from datetime import date, datetime
from dotenv import load_dotenv
from flask import Flask, flash, jsonify, render_template, request, session, redirect, url_for, send_file
from werkzeug.security import generate_password_hash, check_password_hash

from db import (
    close_db,
    get_db,
    init_db,
    recalculate_household_usage,
    validate_meter_reading_order,
)
from pipeline.run import run_pipeline
from services.weather import get_weather
from models.usage import ElectricityReading

load_dotenv()

app = Flask(__name__)
app.config["SECRET_KEY"] = os.getenv("SECRET_KEY", "development-only-change-me")
app.config["DATABASE"] = os.getenv("DATABASE_PATH", os.path.join(app.root_path, "data", "usage.db"))
app.teardown_appcontext(close_db)
HOMEOWNER_ROLES = ("homeowner",)
HOUSEHOLD_ROLES = ("homeowner", "household_member")


class PipelineError(Exception):
    pass


def login_required(role=None):
    def decorator(view):
        @wraps(view)
        def wrapped(*args, **kwargs):
            user = session.get("user")
            if not user:
                return redirect(url_for("login"))
            db = get_db(app.config["DATABASE"])
            account = db.execute(
                "SELECT id, username, role, name, is_active FROM users WHERE id = ?",
                (user.get("id"),),
            ).fetchone()
            if not account or not account["is_active"]:
                session.clear()
                flash("This account is unavailable or inactive.", "error")
                return redirect(url_for("login"))
            if account["role"] == "utility":
                session.clear()
                flash("Utility provider access has been retired.", "error")
                return redirect(url_for("login"))
            session["user"] = {
                "id": account["id"],
                "username": account["username"],
                "role": account["role"],
                "name": account["name"],
            }
            if role and account["role"] not in (role if isinstance(role, tuple) else (role,)):
                return jsonify({"error": "Forbidden"}), 403
            return view(*args, **kwargs)
        return wrapped
    return decorator


def _admin_log(db, action, details="", level="info"):
    user = session.get("user", {})
    db.execute(
        "INSERT INTO system_logs(user_id, username, action, details, level, created_at) VALUES (?, ?, ?, ?, ?, ?)",
        (
            user.get("id"),
            user.get("username"),
            action,
            details,
            level,
            datetime.now().isoformat(timespec="seconds"),
        ),
    )


def _admin_redirect(section, message, category="success"):
    flash(message, category)
    endpoints = {
        "dashboard": "admin_page",
        "users": "admin_users_page",
        "appliances": "admin_appliances_page",
        "rates": "admin_rates_page",
        "readings": "admin_readings_page",
        "bills": "admin_bills_page",
        "reports": "admin_reports_page",
        "suggestions": "admin_suggestions_page",
        "settings": "admin_settings_page",
    }
    return redirect(url_for(endpoints.get(section, "admin_page")))


def _required_number(value, label, minimum=None):
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{label} must be a number.") from exc
    if not math.isfinite(number) or (minimum is not None and number < minimum):
        raise ValueError(f"{label} must be at least {minimum}.")
    return number


def _current_household_id(db):
    row = db.execute(
        "SELECT household_id FROM users WHERE id = ? AND role IN ('homeowner', 'household_member')",
        (session["user"]["id"],),
    ).fetchone()
    return row["household_id"] if row else None


def _managed_household_id(db, requested_id=None):
    """Return a household this homeowner is allowed to manage."""
    current_id = _current_household_id(db)
    try:
        household_id = int(requested_id) if requested_id else current_id
    except (TypeError, ValueError):
        return None
    if not household_id:
        return None
    row = db.execute(
        "SELECT id FROM households WHERE id = ? AND (id = ? OR created_by_user_id = ?)",
        (household_id, current_id, session["user"]["id"]),
    ).fetchone()
    return row["id"] if row else None


def _managed_households(db):
    current_id = _current_household_id(db)
    if session["user"]["role"] == "homeowner":
        return db.execute(
            "SELECT id, name, join_code, city FROM households WHERE id = ? OR created_by_user_id = ? ORDER BY id",
            (current_id, session["user"]["id"]),
        ).fetchall()
    return db.execute(
        "SELECT id, name, join_code, city FROM households WHERE id = ?",
        (current_id,),
    ).fetchall() if current_id else []


def _current_utility_provider(db):
    return db.execute(
        """
        SELECT p.*
        FROM utility_providers p
        JOIN users u ON u.id = p.user_id
        WHERE u.id = ? AND u.role = 'utility' AND p.status = 'approved'
        """,
        (session["user"]["id"],),
    ).fetchone()


def _household_rate(db, household_id):
    household = db.execute(
        "SELECT current_rate FROM households WHERE id = ?",
        (household_id,),
    ).fetchone()
    if not household:
        return 0.0
    rate = db.execute(
        """
        SELECT rate_per_kwh
        FROM electricity_rates
        WHERE effective_date <= ?
          AND (household_id = ? OR
               (household_id IS NULL AND utility_provider_id IS NULL))
        ORDER BY CASE
            WHEN household_id = ? THEN 0
            ELSE 1
        END, effective_date DESC, id DESC
        LIMIT 1
        """,
        (
            date.today().isoformat(),
            household_id,
            household_id,
        ),
    ).fetchone()
    return float(rate["rate_per_kwh"] if rate else household["current_rate"] or 0)


@app.before_request
def ensure_database():
    if not getattr(app, "_database_ready", False):
        database_dir = os.path.dirname(app.config["DATABASE"])
        if database_dir:
            os.makedirs(database_dir, exist_ok=True)
        init_db(app.config["DATABASE"])
        app._database_ready = True


@app.route("/")
@login_required()
def dashboard():
    if session["user"]["role"] == "admin":
        return redirect(url_for("admin_page"))
    db = get_db(app.config["DATABASE"])
    user_id = session["user"]["id"]
    role = session["user"]["role"]
    household_id = None
    if role in HOUSEHOLD_ROLES:
        household_id = _current_household_id(db)
        today = date.today().isoformat()
        month = today[:7]
        if role == "homeowner":
            household_groups = []
            for home in _managed_households(db):
                hid = home["id"]
                monthly = db.execute(
                    "SELECT COALESCE(SUM(kwh_used), 0) FROM readings WHERE household_id = ? AND substr(reading_date, 1, 7) = ?",
                    (hid, month),
                ).fetchone()[0]
                daily = db.execute(
                    "SELECT COALESCE(SUM(kwh_used), 0) FROM readings WHERE household_id = ? AND reading_date = ?",
                    (hid, today),
                ).fetchone()[0]
                rate = _household_rate(db, hid)
                latest = db.execute(
                    "SELECT * FROM readings WHERE household_id = ? ORDER BY reading_date DESC, id DESC LIMIT 4",
                    (hid,),
                ).fetchall()
                household_groups.append({
                    "household": home, "daily_kwh": daily, "monthly_kwh": monthly,
                    "rate": rate, "estimated_bill": monthly * rate, "readings": latest,
                })
            return render_template(
                "household_dashboard.html", household_groups=household_groups,
                month=month, today=today,
            )
        household = db.execute("SELECT * FROM households WHERE id = ?", (household_id,)).fetchone()
        daily_kwh = db.execute(
            "SELECT COALESCE(SUM(kwh_used), 0) FROM readings WHERE household_id = ? AND reading_date = ?",
            (household_id, today),
        ).fetchone()[0] if household_id else 0
        monthly_kwh = db.execute(
            "SELECT COALESCE(SUM(kwh_used), 0) FROM readings WHERE household_id = ? AND substr(reading_date, 1, 7) = ?",
            (household_id, month),
        ).fetchone()[0] if household_id else 0
        rate = _household_rate(db, household_id) if household_id else 0
        readings = db.execute(
            "SELECT * FROM readings WHERE household_id = ? ORDER BY reading_date DESC, id DESC LIMIT 8",
            (household_id,),
        ).fetchall() if household_id else []
        return render_template(
            "household_dashboard.html",
            household=household,
            readings=readings,
            daily_kwh=daily_kwh,
            monthly_kwh=monthly_kwh,
            rate=rate,
            estimated_bill=monthly_kwh * rate,
            month=month,
            today=today,
        )
    if role == "utility":
        provider = _current_utility_provider(db)
        if provider:
            metrics = {
                "households": db.execute(
                    "SELECT COUNT(*) FROM households WHERE utility_provider_id = ?",
                    (provider["id"],),
                ).fetchone()[0],
                "consumption": db.execute(
                    """
                    SELECT COALESCE(SUM(r.kwh_used), 0)
                    FROM readings r JOIN households h ON h.id = r.household_id
                    WHERE h.utility_provider_id = ?
                    """,
                    (provider["id"],),
                ).fetchone()[0],
                "pending_readings": db.execute(
                    """
                    SELECT COUNT(*)
                    FROM readings r JOIN households h ON h.id = r.household_id
                    WHERE h.utility_provider_id = ? AND r.verification_status = 'pending'
                    """,
                    (provider["id"],),
                ).fetchone()[0],
                "bills": db.execute(
                    """
                    SELECT COALESCE(SUM(b.amount), 0)
                    FROM bills b JOIN households h ON h.id = b.household_id
                    WHERE h.utility_provider_id = ?
                    """,
                    (provider["id"],),
                ).fetchone()[0],
            }
            recent_readings = db.execute(
                """
                SELECT r.*, h.name AS household_name
                FROM readings r JOIN households h ON h.id = r.household_id
                WHERE h.utility_provider_id = ?
                ORDER BY r.reading_date DESC, r.id DESC LIMIT 8
                """,
                (provider["id"],),
            ).fetchall()
        else:
            metrics = {"households": 0, "consumption": 0, "pending_readings": 0, "bills": 0}
            recent_readings = []
        return render_template(
            "utility_dashboard.html",
            provider=provider,
            metrics=metrics,
            recent_readings=recent_readings,
        )
    if role in ("admin", "utility"):
        readings = db.execute("SELECT * FROM readings ORDER BY reading_date DESC, id DESC LIMIT 20").fetchall()
        households = db.execute("SELECT * FROM households ORDER BY name").fetchall()
    else:
        readings = db.execute(
            "SELECT * FROM readings WHERE household_id = ? ORDER BY reading_date DESC, id DESC LIMIT 20",
            (household_id,),
        ).fetchall()
        households = db.execute("SELECT * FROM households WHERE id = ?", (household_id,)).fetchall()
    today = date.today().isoformat()
    month = today[:7]
    monthly_kwh = db.execute(
        """
        SELECT COALESCE(SUM(kwh_used), 0)
        FROM readings
        WHERE household_id = ? AND substr(reading_date, 1, 7) = ?
        """,
        (household_id, month),
    ).fetchone()[0] if household_id else 0
    rate = _household_rate(db, household_id) if household_id else 0
    return render_template(
        "dashboard.html",
        readings=readings,
        households=households,
        monthly_kwh=monthly_kwh,
        rate=rate,
        estimated_bill=monthly_kwh * rate,
    )


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        db = get_db(app.config["DATABASE"])
        user = db.execute("SELECT * FROM users WHERE username = ?", (username,)).fetchone()
        if not user or not check_password_hash(user["password_hash"], password):
            db.execute(
                "INSERT INTO system_logs(username, action, details, level, created_at) VALUES (?, ?, ?, ?, ?)",
                (username, "Login failed", "Invalid username or password", "warning", datetime.now().isoformat(timespec="seconds")),
            )
            db.commit()
            return render_template("login.html", error="Invalid username or password.")
        if user["role"] == "utility":
            db.execute(
                "INSERT INTO system_logs(user_id, username, action, details, level, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                (
                    user["id"],
                    username,
                    "Login blocked",
                    "Utility provider access has been retired",
                    "warning",
                    datetime.now().isoformat(timespec="seconds"),
                ),
            )
            db.commit()
            return render_template("login.html", error="Utility provider accounts are no longer supported.")
        if not user["is_active"]:
            db.execute(
                "INSERT INTO system_logs(user_id, username, action, details, level, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                (user["id"], username, "Login blocked", "Account is inactive or awaiting approval", "warning", datetime.now().isoformat(timespec="seconds")),
            )
            db.commit()
            return render_template("login.html", error="This account is inactive or awaiting approval.")
        session["user"] = {"id": user["id"], "username": user["username"], "role": user["role"], "name": user["name"]}
        _admin_log(db, "Login", "Signed in")
        db.commit()
        return redirect(url_for("dashboard"))
    return render_template("login.html")


@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("login"))


@app.route("/register", methods=["GET", "POST"])
def register():
    if request.method == "POST":
        name = request.form.get("name", "").strip()
        email = request.form.get("email", "").strip().lower()
        username = request.form.get("username", "").strip().lower()
        password = request.form.get("password", "")
        household_name = request.form.get("household_name", "").strip()
        address = request.form.get("address", "").strip()
        city = request.form.get("city", "").strip() or "Urdaneta City"
        if not name or len(username) < 3 or len(password) < 6:
            return render_template("register.html", error="Enter a name, 3-character username, and 6-character password.")
        if "@" not in email or "." not in email.split("@")[-1]:
            return render_template("register.html", error="Enter a valid email address.")
        if not household_name:
            return render_template("register.html", error="Enter a household name for your household profile.")
        db = get_db(app.config["DATABASE"])
        if db.execute("SELECT id FROM users WHERE username = ?", (username,)).fetchone():
            return render_template("register.html", error="Username already exists.")
        if db.execute("SELECT id FROM users WHERE email = ?", (email,)).fetchone():
            return render_template("register.html", error="Email is already registered.")
        import secrets
        join_code = secrets.token_hex(4).upper()
        cursor = db.execute(
            "INSERT INTO households(name, address, city, current_rate, join_code) VALUES (?, ?, ?, ?, ?)",
            (household_name, address or "New address", city, 12.0, join_code),
        )
        db.execute(
            "INSERT INTO users(name, username, email, password_hash, role, household_id) VALUES (?, ?, ?, ?, ?, ?)",
            (name, username, email, generate_password_hash(password), "homeowner", cursor.lastrowid),
        )
        db.commit()
        flash(
            "Account created. Your household joining code is " + join_code +
            " — share it so household members can join your household.",
            "success",
        )
        return redirect(url_for("login"))
    return render_template("register.html")


@app.route("/join", methods=["GET", "POST"])
def join_household():
    if request.method == "POST":
        name = request.form.get("name", "").strip()
        email = request.form.get("email", "").strip().lower()
        username = request.form.get("username", "").strip().lower()
        password = request.form.get("password", "")
        join_code = request.form.get("join_code", "").strip().upper()
        if not name or len(username) < 3 or len(password) < 6:
            return render_template("join.html", error="Enter a name, 3-character username, and 6-character password.")
        if "@" not in email or "." not in email.split("@")[-1]:
            return render_template("join.html", error="Enter a valid email address.")
        db = get_db(app.config["DATABASE"])
        household = db.execute(
            "SELECT id, name FROM households WHERE join_code = ?", (join_code,)
        ).fetchone()
        if not household:
            return render_template("join.html", error="Invalid household joining code.")
        if db.execute("SELECT id FROM users WHERE username = ?", (username,)).fetchone():
            return render_template("join.html", error="Username already exists.")
        if db.execute("SELECT id FROM users WHERE email = ?", (email,)).fetchone():
            return render_template("join.html", error="Email is already registered.")
        db.execute(
            "INSERT INTO users(name, username, email, password_hash, role, household_id) VALUES (?, ?, ?, ?, ?, ?)",
            (name, username, email, generate_password_hash(password), "household_member", household["id"]),
        )
        _admin_log(db, "Household member joined", f"{username} joined {household['name']} via joining code")
        db.commit()
        flash("You joined " + household["name"] + ". Sign in to view household information.", "success")
        return redirect(url_for("login"))
    return render_template("join.html", join_code=request.args.get("join_code", "").strip().upper())


@app.route("/register-provider", methods=["GET", "POST"])
def register_provider():
    flash("Utility provider accounts are no longer supported. Create a homeowner account instead.", "error")
    return redirect(url_for("register"))


@app.route("/readings")
@login_required(("admin", "homeowner", "household_member"))
def readings_page():
    db = get_db(app.config["DATABASE"])
    households = _managed_households(db) if session["user"]["role"] in HOUSEHOLD_ROLES else []
    selected = _managed_household_id(db, request.args.get("household_id")) if session["user"]["role"] in HOUSEHOLD_ROLES else None
    if not selected and households:
        selected = households[0]["id"]
    return render_template("readings.html", households=households, selected_household_id=selected)


@app.route("/utility/households")
@login_required(("utility",))
def utility_households_page():
    db = get_db(app.config["DATABASE"])
    provider = _current_utility_provider(db)
    if not provider:
        flash("Your utility account is not linked to an approved provider. Contact an administrator.", "error")
        return redirect(url_for("dashboard"))
    households = db.execute(
        """
        SELECT h.*, GROUP_CONCAT(u.name, ', ') AS account_names
        FROM households h
        LEFT JOIN users u ON u.household_id = h.id AND u.role = 'household'
        WHERE h.utility_provider_id = ?
        GROUP BY h.id
        ORDER BY h.name
        """,
        (provider["id"],),
    ).fetchall()
    return render_template("utility_households.html", provider=provider, households=households)


@app.route("/utility/readings", methods=["GET", "POST"])
@login_required(("utility",))
def utility_readings_page():
    db = get_db(app.config["DATABASE"])
    provider = _current_utility_provider(db)
    if not provider:
        flash("Your utility account is not linked to an approved provider. Contact an administrator.", "error")
        return redirect(url_for("dashboard"))
    if request.method == "POST":
        try:
            reading_id = int(request.form.get("id", ""))
            status = request.form.get("status", "")
            if status not in ("verified", "rejected"):
                raise ValueError("Choose approve or reject for this reading.")
            cursor = db.execute(
                """
                UPDATE readings SET verification_status = ?
                WHERE id = ? AND household_id IN (
                    SELECT id FROM households WHERE utility_provider_id = ?
                )
                """,
                (status, reading_id, provider["id"]),
            )
            if not cursor.rowcount:
                raise ValueError("Reading not found for this provider.")
            _admin_log(db, "Reading verification changed", f"Reading id {reading_id}: {status}")
            db.commit()
            flash(f"Reading {status}.", "success")
        except ValueError as exc:
            db.rollback()
            flash(str(exc), "error")
        return redirect(url_for("utility_readings_page"))
    readings = db.execute(
        """
        SELECT r.*, h.name AS household_name
        FROM readings r JOIN households h ON h.id = r.household_id
        WHERE h.utility_provider_id = ?
        ORDER BY CASE r.verification_status WHEN 'pending' THEN 0 ELSE 1 END,
                 r.reading_date DESC, r.id DESC
        LIMIT 500
        """,
        (provider["id"],),
    ).fetchall()
    return render_template("utility_readings.html", provider=provider, readings=readings)


@app.route("/utility/rates", methods=["GET", "POST"])
@login_required(("utility",))
def utility_rates_page():
    db = get_db(app.config["DATABASE"])
    provider = _current_utility_provider(db)
    if not provider:
        flash("Your utility account is not linked to an approved provider. Contact an administrator.", "error")
        return redirect(url_for("dashboard"))
    if request.method == "POST":
        try:
            rate = _required_number(request.form.get("rate_per_kwh"), "Rate", 0.0001)
            effective_date = request.form.get("effective_date", "")
            date.fromisoformat(effective_date)
            if effective_date < date.today().isoformat():
                raise ValueError("A proposed rate must take effect today or on a future date.")
            db.execute(
                """
                INSERT INTO rate_proposals(utility_provider_id, rate_per_kwh, effective_date, submitted_by)
                VALUES (?, ?, ?, ?)
                """,
                (provider["id"], rate, effective_date, session["user"]["id"]),
            )
            _admin_log(db, "Rate change proposed", f"{rate:.4f}/kWh effective {effective_date}")
            db.commit()
            flash("Rate proposal sent to an administrator for approval.", "success")
        except ValueError as exc:
            db.rollback()
            flash(str(exc), "error")
        return redirect(url_for("utility_rates_page"))
    households = db.execute(
        "SELECT id, name, current_rate FROM households WHERE utility_provider_id = ? ORDER BY name",
        (provider["id"],),
    ).fetchall()
    current_rates = [
        {"household_name": household["name"], "rate_per_kwh": _household_rate(db, household["id"])}
        for household in households
    ]
    rates = db.execute(
        """
        SELECT r.*, h.name AS household_name
        FROM electricity_rates r
        LEFT JOIN households h ON h.id = r.household_id
        WHERE (r.utility_provider_id = ? AND r.household_id IS NULL)
           OR (r.household_id IN (
                SELECT id FROM households WHERE utility_provider_id = ?
           ))
           OR (r.utility_provider_id IS NULL AND r.household_id IS NULL)
        ORDER BY r.effective_date DESC, r.id DESC
        """,
        (provider["id"], provider["id"]),
    ).fetchall()
    proposals = db.execute(
        "SELECT * FROM rate_proposals WHERE utility_provider_id = ? ORDER BY created_at DESC, id DESC",
        (provider["id"],),
    ).fetchall()
    return render_template(
        "utility_rates.html",
        provider=provider,
        current_rates=current_rates,
        rates=rates,
        proposals=proposals,
        today=date.today().isoformat(),
    )


@app.route("/utility/bills")
@login_required(("utility",))
def utility_bills_page():
    db = get_db(app.config["DATABASE"])
    provider = _current_utility_provider(db)
    if not provider:
        flash("Your utility account is not linked to an approved provider. Contact an administrator.", "error")
        return redirect(url_for("dashboard"))
    bills = db.execute(
        """
        SELECT b.*, h.name AS household_name
        FROM bills b JOIN households h ON h.id = b.household_id
        WHERE h.utility_provider_id = ?
        ORDER BY b.billing_month DESC, b.id DESC
        """,
        (provider["id"],),
    ).fetchall()
    return render_template("utility_bills.html", provider=provider, bills=bills)


@app.route("/utility/reports")
@login_required(("utility",))
def utility_reports_page():
    db = get_db(app.config["DATABASE"])
    provider = _current_utility_provider(db)
    if not provider:
        flash("Your utility account is not linked to an approved provider. Contact an administrator.", "error")
        return redirect(url_for("dashboard"))
    monthly_reports = db.execute(
        """
        SELECT substr(r.reading_date, 1, 7) AS month, SUM(r.kwh_used) AS consumption,
               COUNT(*) AS reading_count, COUNT(DISTINCT r.household_id) AS household_count
        FROM readings r JOIN households h ON h.id = r.household_id
        WHERE h.utility_provider_id = ?
        GROUP BY substr(r.reading_date, 1, 7)
        ORDER BY month DESC LIMIT 24
        """,
        (provider["id"],),
    ).fetchall()
    household_reports = db.execute(
        """
        SELECT substr(r.reading_date, 1, 7) AS month, h.name AS household_name,
               SUM(r.kwh_used) AS consumption
        FROM readings r JOIN households h ON h.id = r.household_id
        WHERE h.utility_provider_id = ?
        GROUP BY substr(r.reading_date, 1, 7), h.id
        ORDER BY month DESC, h.name
        LIMIT 300
        """,
        (provider["id"],),
    ).fetchall()
    max_usage = max((report["consumption"] for report in monthly_reports), default=0)
    return render_template(
        "utility_reports.html",
        provider=provider,
        monthly_reports=monthly_reports,
        household_reports=household_reports,
        max_usage=max_usage,
    )


@app.route("/utility/suggestions", methods=["GET", "POST"])
@login_required(("utility",))
def utility_suggestions_page():
    db = get_db(app.config["DATABASE"])
    provider = _current_utility_provider(db)
    if not provider:
        flash("Your utility account is not linked to an approved provider. Contact an administrator.", "error")
        return redirect(url_for("dashboard"))
    if request.method == "POST":
        action = request.form.get("action", "")
        try:
            if action == "create":
                title = request.form.get("title", "").strip()
                description = request.form.get("description", "").strip()
                if not title or not description:
                    raise ValueError("Enter a title and recommendation.")
                db.execute(
                    """
                    INSERT INTO saving_suggestions(title, description, utility_provider_id)
                    VALUES (?, ?, ?)
                    """,
                    (title, description, provider["id"]),
                )
                message = "Saving recommendation published."
            elif action == "update":
                suggestion_id = int(request.form.get("id", ""))
                title = request.form.get("title", "").strip()
                description = request.form.get("description", "").strip()
                is_active = int(request.form.get("is_active", ""))
                if not title or not description or is_active not in (0, 1):
                    raise ValueError("Enter a title, recommendation, and valid visibility.")
                cursor = db.execute(
                    """
                    UPDATE saving_suggestions SET title = ?, description = ?, is_active = ?
                    WHERE id = ? AND utility_provider_id = ?
                    """,
                    (title, description, is_active, suggestion_id, provider["id"]),
                )
                if not cursor.rowcount:
                    raise ValueError("Recommendation not found for this provider.")
                message = "Recommendation updated."
            elif action == "delete":
                suggestion_id = int(request.form.get("id", ""))
                cursor = db.execute(
                    "DELETE FROM saving_suggestions WHERE id = ? AND utility_provider_id = ?",
                    (suggestion_id, provider["id"]),
                )
                if not cursor.rowcount:
                    raise ValueError("Recommendation not found for this provider.")
                message = "Recommendation deleted."
            else:
                raise ValueError("Unknown recommendation action.")
            _admin_log(db, "Provider saving suggestion updated", message)
            db.commit()
            flash(message, "success")
        except ValueError as exc:
            db.rollback()
            flash(str(exc), "error")
        return redirect(url_for("utility_suggestions_page"))
    suggestions = db.execute(
        """
        SELECT * FROM saving_suggestions
        WHERE utility_provider_id = ?
        ORDER BY created_at DESC, id DESC
        """,
        (provider["id"],),
    ).fetchall()
    return render_template("utility_suggestions.html", provider=provider, suggestions=suggestions)


@app.route("/utility/settings", methods=["GET", "POST"])
@login_required(("utility",))
def utility_settings_page():
    db = get_db(app.config["DATABASE"])
    user = db.execute(
        "SELECT id, name, username FROM users WHERE id = ? AND role = 'utility'",
        (session["user"]["id"],),
    ).fetchone()
    if not user:
        return jsonify({"error": "Provider account not found"}), 404
    provider = _current_utility_provider(db)
    profile = dict(user)
    if provider:
        profile.update(
            provider_id=provider["id"],
            organization=provider["name"],
            contact=provider["contact"] or "",
            address=provider["address"] or "",
        )
    else:
        profile.update(provider_id=None, organization="", contact="", address="")
    error = None
    if request.method == "POST":
        name = request.form.get("name", "").strip()
        username = request.form.get("username", "").strip().lower()
        organization = request.form.get("organization", "").strip()
        contact = request.form.get("contact", "").strip()
        address = request.form.get("address", "").strip()
        password = request.form.get("password", "")
        profile.update(
            name=name,
            username=username,
            organization=organization,
            contact=contact,
            address=address,
        )
        if not name or len(username) < 3 or (provider and not organization):
            error = "Enter your name, a username of at least 3 characters, and an organization name."
        elif db.execute(
            "SELECT id FROM users WHERE username = ? AND id != ?",
            (username, user["id"]),
        ).fetchone():
            error = "That username is already in use."
        elif password and len(password) < 6:
            error = "New passwords must be at least 6 characters."
        else:
            db.execute("UPDATE users SET name = ?, username = ? WHERE id = ?", (name, username, user["id"]))
            if provider:
                db.execute(
                    "UPDATE utility_providers SET name = ?, contact = ?, address = ? WHERE id = ?",
                    (organization, contact, address, provider["id"]),
                )
            if password:
                db.execute(
                    "UPDATE users SET password_hash = ? WHERE id = ?",
                    (generate_password_hash(password), user["id"]),
                )
            _admin_log(db, "Provider profile updated", "Utility provider profile settings changed")
            db.commit()
            session["user"]["name"] = name
            session["user"]["username"] = username
            flash("Provider profile updated.", "success")
            return redirect(url_for("utility_settings_page"))
    return render_template(
        "utility_settings.html",
        profile=profile,
        has_provider=provider is not None,
        error=error,
    )


@app.route("/household/appliances", methods=["GET", "POST"])
@login_required(HOUSEHOLD_ROLES)
def household_appliances_page():
    db = get_db(app.config["DATABASE"])
    households = _managed_households(db)
    requested_id = request.form.get("household_id") if request.method == "POST" else request.args.get("household_id")
    household_id = _managed_household_id(db, requested_id)
    if not household_id and request.method == "GET" and households:
        household_id = households[0]["id"]
    if request.method == "POST" and not household_id:
        flash("Choose a household you manage.", "error")
        return redirect(url_for("household_appliances_page"))
    if request.method == "POST":
        if session["user"]["role"] == "household_member":
            flash("Household members can view appliances but only homeowners can manage them.", "error")
            return redirect(url_for("household_appliances_page"))
        if not household_id:
            flash("This account is not assigned to a household.", "error")
            return redirect(url_for("household_appliances_page"))
        action = request.form.get("action", "")
        try:
            if action == "add":
                name = request.form.get("name", "").strip()
                wattage = _required_number(request.form.get("wattage"), "Wattage", 0.000001)
                hours = _required_number(request.form.get("hours_per_day"), "Daily hours", 0)
                if not name or hours > 24:
                    raise ValueError("Enter an appliance name and daily hours between 0 and 24.")
                db.execute(
                    """
                    INSERT INTO household_appliances(household_id, name, wattage, hours_per_day)
                    VALUES (?, ?, ?, ?)
                    """,
                    (household_id, name, wattage, hours),
                )
                message = "Appliance added."
            elif action == "update":
                appliance_id = int(request.form.get("id", ""))
                name = request.form.get("name", "").strip()
                wattage = _required_number(request.form.get("wattage"), "Wattage", 0.000001)
                hours = _required_number(request.form.get("hours_per_day"), "Daily hours", 0)
                if not name or hours > 24:
                    raise ValueError("Enter an appliance name and daily hours between 0 and 24.")
                cursor = db.execute(
                    """
                    UPDATE household_appliances
                    SET name = ?, wattage = ?, hours_per_day = ?
                    WHERE id = ? AND household_id = ?
                    """,
                    (name, wattage, hours, appliance_id, household_id),
                )
                if not cursor.rowcount:
                    flash("Appliance not found.", "error")
                    return redirect(url_for("household_appliances_page"))
                message = "Appliance updated."
            elif action == "delete":
                appliance_id = int(request.form.get("id", ""))
                cursor = db.execute(
                    "DELETE FROM household_appliances WHERE id = ? AND household_id = ?",
                    (appliance_id, household_id),
                )
                if not cursor.rowcount:
                    flash("Appliance not found.", "error")
                    return redirect(url_for("household_appliances_page"))
                message = "Appliance deleted."
            else:
                raise ValueError("Unknown appliance action.")
        except ValueError as exc:
            flash(str(exc), "error")
            return redirect(url_for("household_appliances_page"))
        db.commit()
        flash(message, "success")
        return redirect(url_for("household_appliances_page", household_id=household_id))

    appliances = db.execute(
        "SELECT * FROM household_appliances WHERE household_id = ? ORDER BY name",
        (household_id,),
    ).fetchall() if household_id else []
    daily_kwh = sum(item["wattage"] * item["hours_per_day"] / 1000 for item in appliances)
    rate = _household_rate(db, household_id) if household_id else 0
    return render_template(
        "household_appliances.html",
        appliances=appliances,
        households=households,
        selected_household_id=household_id,
        daily_kwh=daily_kwh,
        monthly_kwh=daily_kwh * 30,
        rate=rate,
    )


@app.route("/household/estimator", methods=["GET", "POST"])
@login_required(HOUSEHOLD_ROLES)
def household_estimator_page():
    db = get_db(app.config["DATABASE"])
    households = _managed_households(db)
    requested_id = request.form.get("household_id") if request.method == "POST" else request.args.get("household_id")
    household_id = _managed_household_id(db, requested_id)
    if request.method == "POST" and session["user"]["role"] == "homeowner" and not household_id:
        flash("Choose a household you manage.", "error")
        return redirect(url_for("household_estimator_page"))
    if not household_id and request.method == "GET" and households:
        household_id = households[0]["id"]
    household = db.execute("SELECT name FROM households WHERE id = ?", (household_id,)).fetchone() if household_id else None
    rate = _household_rate(db, household_id) if household_id else 0
    appliance_usage = db.execute(
        """
        SELECT COALESCE(SUM(wattage * hours_per_day * 30 / 1000), 0)
        FROM household_appliances
        WHERE household_id = ?
        """,
        (household_id,),
    ).fetchone()[0] if household_id else 0
    usage = appliance_usage
    estimate_basis = "appliance usage projected over 30 days"
    error = None
    estimated_bill = usage * rate
    if request.method == "POST":
        if session["user"]["role"] == "household_member":
            return jsonify({"error": "Household members can view but cannot change bill estimates"}), 403
        try:
            usage = _required_number(request.form.get("monthly_kwh"), "Monthly usage", 0)
            estimated_bill = usage * rate
            estimate_basis = "manually entered monthly usage"
        except ValueError as exc:
            error = str(exc)
    return render_template(
        "household_estimator.html",
        usage=usage,
        rate=rate,
        estimated_bill=estimated_bill,
        estimate_basis=estimate_basis,
        error=error,
        households=households,
        selected_household_id=household_id,
        selected_household_name=household["name"] if household else "Unassigned",
    )


@app.route("/household/trends")
@login_required(HOUSEHOLD_ROLES)
def household_trends_page():
    db = get_db(app.config["DATABASE"])
    households = _managed_households(db)
    household_id = _managed_household_id(db, request.args.get("household_id"))
    if not household_id and households:
        household_id = _current_household_id(db) or households[0]["id"]
    trends = db.execute(
        """
        SELECT substr(reading_date, 1, 7) AS billing_month, SUM(kwh_used) AS consumption
        FROM readings
        WHERE household_id = ?
        GROUP BY substr(reading_date, 1, 7)
        ORDER BY billing_month DESC
        LIMIT 12
        """,
        (household_id,),
    ).fetchall() if household_id else []
    trends = list(reversed(trends))
    max_usage = max((row["consumption"] for row in trends), default=0)
    return render_template(
        "household_trends.html", trends=trends, max_usage=max_usage,
        households=households, selected_household_id=household_id,
    )


@app.route("/household/suggestions")
@login_required(HOUSEHOLD_ROLES)
def household_suggestions_page():
    db = get_db(app.config["DATABASE"])
    household_id = _current_household_id(db)
    rate = _household_rate(db, household_id) if household_id else 0

    appliances = db.execute(
        """
        SELECT name, wattage, hours_per_day
        FROM household_appliances
        WHERE household_id = ?
        ORDER BY wattage * hours_per_day DESC
        """,
        (household_id,),
    ).fetchall() if household_id else []

    monthly_meter_kwh = db.execute(
        """
        SELECT COALESCE(SUM(kwh_used), 0)
        FROM readings
        WHERE household_id = ? AND substr(reading_date, 1, 7) = ?
        """,
        (household_id, date.today().isoformat()[:7]),
    ).fetchone()[0] if household_id else 0

    tips = _build_saving_suggestions(appliances, monthly_meter_kwh, rate)
    general_tips = db.execute(
        """
        SELECT title, description FROM saving_suggestions
        WHERE is_active = 1 AND utility_provider_id IS NULL
        ORDER BY title
        """
    ).fetchall()
    return render_template(
        "household_suggestions.html", tips=tips, general_tips=general_tips
    )


def _build_saving_suggestions(appliances, monthly_meter_kwh, rate):
    """Generate personalized energy-saving tips from real household data."""
    tips = []

    # 1. High-consumption appliances (top loads, projected monthly kWh).
    ranked = [
        {
            "name": a["name"],
            "wattage": float(a["wattage"]),
            "hours": float(a["hours_per_day"]),
            "monthly_kwh": round(float(a["wattage"]) * float(a["hours_per_day"]) * 30 / 1000, 1),
        }
        for a in appliances
    ]
    total_appliance_kwh = round(sum(item["monthly_kwh"] for item in ranked), 1)
    high_loads = [item for item in ranked if item["monthly_kwh"] >= 20]

    if high_loads:
        names = ", ".join(item["name"] for item in high_loads[:3])
        total_high_kwh = round(sum(item["monthly_kwh"] for item in high_loads), 1)
        tips.append({
            "title": "Appliances with high electricity consumption",
            "description": (
                f"{names} account for {total_high_kwh:.1f} kWh of your projected "
                f"{total_appliance_kwh:.1f} kWh monthly usage — that's "
                f"{total_high_kwh / total_appliance_kwh * 100:.0f}% of your household load. "
                "These are your biggest saving opportunities."
            ),
            "top_appliances": high_loads,
        })
    elif ranked:
        names = ", ".join(item["name"] for item in ranked[:3])
        tips.append({
            "title": "Your heaviest appliances",
            "description": (
                f"No appliance exceeds 20 kWh/month, but {names} use the most of your "
                f"{total_appliance_kwh:.1f} kWh projected monthly load."
            ),
            "top_appliances": ranked[:3],
        })

    # 2. Ways to reduce usage — actionable advice per heavy appliance.
    for item in high_loads[:2]:
        daily_kwh = item["monthly_kwh"] / 30
        cut = round(item["monthly_kwh"] * 0.2, 1)  # 20% runtime reduction
        tips.append({
            "title": f"Reduce {item['name']} usage",
            "description": (
                f"Running {item['name']} ({item['wattage']:.0f} W for {item['hours']:.1f} h/day) "
                f"costs about {daily_kwh:.1f} kWh/day. Trimming its runtime by 20% "
                f"would save roughly {cut:.1f} kWh each month."
            ),
            "top_appliances": [],
        })

    # 3. Meter readings vs appliance projection.
    if monthly_meter_kwh > 0:
        if total_appliance_kwh > 0:
            ratio = monthly_meter_kwh / total_appliance_kwh
            if ratio > 1.15:
                tips.append({
                    "title": "Actual usage is above your appliance estimate",
                    "description": (
                        f"Your meter shows {monthly_meter_kwh:.1f} kWh this month versus a "
                        f"{total_appliance_kwh:.1f} kWh appliance projection. Extra consumption "
                        "likely comes from devices not listed in Appliance Management — "
                        "add them there to get sharper estimates and tips."
                    ),
                    "top_appliances": [],
                })
            elif ratio < 0.85:
                tips.append({
                    "title": "Good news — usage is below your appliance estimate",
                    "description": (
                        f"Your meter shows {monthly_meter_kwh:.1f} kWh this month versus a "
                        f"{total_appliance_kwh:.1f} kWh projection. You are already conserving — "
                        "keep it up."
                    ),
                    "top_appliances": [],
                })
        tips.append({
            "title": "Track month-over-month consumption",
            "description": (
                f"You recorded {monthly_meter_kwh:.1f} kWh so far this month. "
                "Compare it with Monthly Trends to see whether your usage is trending "
                "up or down, and record readings regularly to keep the comparison accurate."
            ),
            "top_appliances": [],
        })

    # 4. Potential bill savings at 10% / 20% household-wide reductions.
    if total_appliance_kwh > 0 and rate:
        for percent in (10, 20):
            saved_kwh = round(total_appliance_kwh * percent / 100, 1)
            saved_php = round(saved_kwh * rate, 2)
            tips.append({
                "title": f"Potential savings at a {percent}% reduction",
                "description": (
                    f"Cutting every appliance's runtime by {percent}% would save about "
                    f"{saved_kwh:.1f} kWh per month — roughly ₱{saved_php:.2f} at the "
                    f"current ₱{rate:.2f}/kWh rate."
                ),
                "top_appliances": [],
            })

    if not tips:
        tips.append({
            "title": "Add appliances to get personalized tips",
            "description": (
                "There is not enough data yet. Add your appliances in Appliance Management "
                "and record meter readings, and this page will highlight your biggest "
                "consumers and potential savings."
            ),
            "top_appliances": [],
        })
    return tips


@app.route("/household/settings", methods=["GET", "POST"])
@login_required(HOUSEHOLD_ROLES)
def household_settings_page():
    db = get_db(app.config["DATABASE"])
    user_id = session["user"]["id"]
    user = db.execute(
        """
        SELECT u.id, u.name, u.username, u.household_id, h.name AS household_name,
               h.address, h.city
        FROM users u LEFT JOIN households h ON h.id = u.household_id
        WHERE u.id = ?
        """,
        (user_id,),
    ).fetchone()
    if not user:
        return jsonify({"error": "Account not found"}), 404
    profile = dict(user)
    is_homeowner = session["user"]["role"] in HOMEOWNER_ROLES
    error = None
    if request.method == "POST":
        name = request.form.get("name", "").strip()
        username = request.form.get("username", "").strip().lower()
        household_name = request.form.get("household_name", "").strip()
        address = request.form.get("address", "").strip()
        city = request.form.get("city", "").strip()
        password = request.form.get("password", "")
        profile.update(
            name=name,
            username=username,
            household_name=household_name,
            address=address,
            city=city,
        )
        if not name or len(username) < 3 or (is_homeowner and user["household_id"] and not household_name):
            error = "Enter a name, a username with at least 3 characters, and a household name when applicable."
        elif db.execute(
            "SELECT id FROM users WHERE username = ? AND id != ?",
            (username, user_id),
        ).fetchone():
            error = "That username is already in use."
        elif password and len(password) < 6:
            error = "New passwords must be at least 6 characters."
        else:
            db.execute("UPDATE users SET name = ?, username = ? WHERE id = ?", (name, username, user_id))
            if is_homeowner and user["household_id"]:
                db.execute(
                    "UPDATE households SET name = ?, address = ?, city = ? WHERE id = ?",
                    (household_name, address, city, user["household_id"]),
                )
            if password:
                db.execute(
                    "UPDATE users SET password_hash = ? WHERE id = ?",
                    (generate_password_hash(password), user_id),
                )
            db.commit()
            session["user"]["name"] = name
            session["user"]["username"] = username
            flash("Profile updated.", "success")
            return redirect(url_for("household_settings_page"))
    return render_template(
        "household_settings.html",
        profile=profile,
        error=error,
        is_homeowner=is_homeowner,
    )


@app.route("/household/members", methods=["GET", "POST"])
@login_required(HOMEOWNER_ROLES)
def household_members_page():
    db = get_db(app.config["DATABASE"])
    household_id = _current_household_id(db)
    if not household_id:
        flash("This homeowner account is not assigned to a household.", "error")
        return redirect(url_for("dashboard"))
    if request.method == "POST":
        action = request.form.get("action", "")
        try:
            if action == "create_household":
                household_name = request.form.get("household_name", "").strip()
                if not household_name:
                    raise ValueError("Enter a name for the new household.")
                import secrets
                current = db.execute(
                    "SELECT address, city, current_rate FROM households WHERE id = ?",
                    (household_id,),
                ).fetchone()
                db.execute(
                    "INSERT INTO households(name, address, city, current_rate, join_code, created_by_user_id) VALUES (?, ?, ?, ?, ?, ?)",
                    (household_name, current["address"], current["city"], current["current_rate"], secrets.token_hex(4).upper(), session["user"]["id"]),
                )
                _admin_log(db, "Household created", household_name)
                message = "Household created. You can now add its members below."
            elif action == "create":
                target_household_id = _managed_household_id(db, request.form.get("household_id"))
                if not target_household_id:
                    raise ValueError("Choose a household you manage.")
                name = request.form.get("name", "").strip()
                username = request.form.get("username", "").strip().lower()
                password = request.form.get("password", "")
                if not name or len(username) < 3 or len(password) < 6:
                    raise ValueError("Provide a name, a username with at least 3 characters, and a password with at least 6.")
                if db.execute("SELECT id FROM users WHERE username = ?", (username,)).fetchone():
                    raise ValueError("That username is already in use.")
                cursor = db.execute(
                    """
                    INSERT INTO users(name, username, password_hash, role, household_id)
                    VALUES (?, ?, ?, 'household_member', ?)
                    """,
                    (name, username, generate_password_hash(password), target_household_id),
                )
                _admin_log(db, "Household member added", f"{username} (user id {cursor.lastrowid})")
                message = "Household member account created."
            elif action == "update":
                target_household_id = _managed_household_id(db, request.form.get("household_id"))
                if not target_household_id:
                    raise ValueError("Choose a household you manage.")
                member_id = int(request.form.get("id", ""))
                name = request.form.get("name", "").strip()
                username = request.form.get("username", "").strip().lower()
                password = request.form.get("password", "")
                member = db.execute(
                    """
                    SELECT id FROM users
                    WHERE id = ? AND role = 'household_member' AND household_id = ?
                    """,
                    (member_id, target_household_id),
                ).fetchone()
                if not member:
                    raise ValueError("Household member not found.")
                if not name or len(username) < 3:
                    raise ValueError("Enter a name and a username with at least 3 characters.")
                if db.execute(
                    "SELECT id FROM users WHERE username = ? AND id != ?",
                    (username, member_id),
                ).fetchone():
                    raise ValueError("That username is already in use.")
                if password and len(password) < 6:
                    raise ValueError("New passwords must be at least 6 characters.")
                db.execute(
                    "UPDATE users SET name = ?, username = ? WHERE id = ? AND household_id = ?",
                    (name, username, member_id, target_household_id),
                )
                if password:
                    db.execute(
                        "UPDATE users SET password_hash = ? WHERE id = ? AND household_id = ?",
                        (generate_password_hash(password), member_id, target_household_id),
                    )
                _admin_log(db, "Household member updated", f"{username} (user id {member_id})")
                message = "Household member account updated."
            elif action == "set_active":
                target_household_id = _managed_household_id(db, request.form.get("household_id"))
                if not target_household_id:
                    raise ValueError("Choose a household you manage.")
                member_id = int(request.form.get("id", ""))
                is_active = int(request.form.get("is_active", ""))
                if is_active not in (0, 1):
                    raise ValueError("Choose a valid account status.")
                cursor = db.execute(
                    """
                    UPDATE users SET is_active = ?
                    WHERE id = ? AND role = 'household_member' AND household_id = ?
                    """,
                    (is_active, member_id, target_household_id),
                )
                if not cursor.rowcount:
                    raise ValueError("Household member not found.")
                _admin_log(
                    db,
                    "Household member status changed",
                    f"User id {member_id}: {'active' if is_active else 'inactive'}",
                )
                message = "Household member status updated."
            else:
                raise ValueError("Unknown household member action.")
            db.commit()
            flash(message, "success")
        except ValueError as exc:
            db.rollback()
            flash(str(exc), "error")
        except sqlite3.IntegrityError:
            db.rollback()
            flash("The username is already in use.", "error")
        return redirect(url_for("household_members_page"))

    managed_households = db.execute(
        "SELECT id, name, join_code FROM households WHERE id = ? OR created_by_user_id = ? ORDER BY id",
        (household_id, session["user"]["id"]),
    ).fetchall()
    household_groups = []
    for managed in managed_households:
        members = db.execute(
            "SELECT id, name, username, is_active FROM users WHERE role = 'household_member' AND household_id = ? ORDER BY name",
            (managed["id"],),
        ).fetchall()
        household_groups.append({"household": managed, "members": members})
    return render_template("household_members.html", household_groups=household_groups)


@app.route("/bills")
@login_required(("admin", "homeowner", "household_member"))
def bills_page():
    db = get_db(app.config["DATABASE"])
    if session["user"]["role"] in HOUSEHOLD_ROLES:
        household_id = _current_household_id(db)
        rows = db.execute(
            "SELECT * FROM bills WHERE household_id = ? ORDER BY billing_month DESC, id DESC",
            (household_id,),
        ).fetchall() if household_id else []
    else:
        rows = db.execute("SELECT * FROM bills ORDER BY billing_month DESC").fetchall()
    return render_template("bills.html", bills=rows)


@app.route("/pipeline")
@login_required(("admin", "homeowner", "household_member"))
def pipeline_page():
    db = get_db(app.config["DATABASE"])
    runs = db.execute("SELECT * FROM pipeline_runs ORDER BY id DESC LIMIT 10").fetchall()
    return render_template("pipeline.html", runs=runs)


@app.route("/admin")
@login_required(("admin",))
def admin_page():
    db = get_db(app.config["DATABASE"])
    metrics = {
        "households": db.execute("SELECT COUNT(*) FROM households").fetchone()[0],
        "household_accounts": db.execute(
            "SELECT COUNT(*) FROM users WHERE role IN ('homeowner', 'household_member') AND is_active=1"
        ).fetchone()[0],
        "consumption": db.execute("SELECT COALESCE(SUM(kwh_used), 0) FROM readings").fetchone()[0],
        "bills": db.execute("SELECT COALESCE(SUM(amount), 0) FROM bills").fetchone()[0],
    }
    return render_template("admin.html", metrics=metrics)


@app.route("/admin/users")
@login_required(("admin",))
def admin_users_page():
    db = get_db(app.config["DATABASE"])
    users = db.execute(
        """
        SELECT u.*, h.name AS household_name
        FROM users u LEFT JOIN households h ON h.id=u.household_id
        WHERE u.role IN ('homeowner', 'household_member')
        ORDER BY u.role, u.username
        """
    ).fetchall()
    households = db.execute("SELECT id, name FROM households ORDER BY name").fetchall()
    return render_template("admin_users.html", users=users, households=households)


@app.route("/admin/appliances")
@login_required(("admin",))
def admin_appliances_page():
    db = get_db(app.config["DATABASE"])
    appliances = db.execute("SELECT * FROM appliances ORDER BY name").fetchall()
    return render_template("admin_appliances.html", appliances=appliances)


@app.route("/admin/rates")
@login_required(("admin",))
def admin_rates_page():
    db = get_db(app.config["DATABASE"])
    rates = db.execute(
        """
        SELECT r.*, h.name AS household_name
        FROM electricity_rates r
        LEFT JOIN households h ON h.id=r.household_id
        WHERE r.utility_provider_id IS NULL
        ORDER BY r.effective_date DESC, r.id DESC
        """
    ).fetchall()
    return render_template(
        "admin_rates.html",
        rates=rates,
        today=date.today().isoformat(),
    )


@app.route("/admin/readings")
@login_required(("admin",))
def admin_readings_page():
    db = get_db(app.config["DATABASE"])
    readings = db.execute(
        """
        SELECT r.*, h.name AS household_name
        FROM readings r JOIN households h ON h.id=r.household_id
        ORDER BY r.reading_date DESC, r.id DESC LIMIT 200
        """
    ).fetchall()
    return render_template("admin_readings.html", readings=readings)


@app.route("/admin/bills")
@login_required(("admin",))
def admin_bills_page():
    db = get_db(app.config["DATABASE"])
    bills = db.execute(
        """
        SELECT b.*, h.name AS household_name
        FROM bills b JOIN households h ON h.id=b.household_id
        ORDER BY b.billing_month DESC, b.id DESC LIMIT 200
        """
    ).fetchall()
    return render_template("admin_bills.html", bills=bills)


@app.route("/admin/reports")
@login_required(("admin",))
def admin_reports_page():
    db = get_db(app.config["DATABASE"])
    monthly_reports = db.execute(
        """
        SELECT substr(reading_date, 1, 7) AS month, SUM(kwh_used) AS consumption,
               COUNT(*) AS reading_count
        FROM readings GROUP BY substr(reading_date, 1, 7)
        ORDER BY month DESC LIMIT 24
        """
    ).fetchall()
    return render_template("admin_reports.html", monthly_reports=monthly_reports)


@app.route("/admin/suggestions")
@login_required(("admin",))
def admin_suggestions_page():
    db = get_db(app.config["DATABASE"])
    suggestions = db.execute(
        """
        SELECT s.*, p.name AS provider_name
        FROM saving_suggestions s
        LEFT JOIN utility_providers p ON p.id = s.utility_provider_id
        ORDER BY s.id DESC
        """
    ).fetchall()
    return render_template("admin_suggestions.html", suggestions=suggestions)


@app.route("/admin/settings")
@login_required(("admin",))
def admin_settings_page():
    return render_template("admin_settings.html")


@app.route("/admin/action", methods=["POST"])
@login_required(("admin",))
def admin_action():
    db = get_db(app.config["DATABASE"])
    action = request.form.get("action", "")
    section = request.form.get("section", "overview")
    updated_profile = None
    try:
        if action == "create_user":
            name = request.form.get("name", "").strip()
            username = request.form.get("username", "").strip().lower()
            password = request.form.get("password", "")
            role = request.form.get("role", "")
            household_id = request.form.get("household_id") or None
            if not name or len(username) < 3 or len(password) < 6 or role not in ("homeowner", "household_member"):
                raise ValueError("Provide a name, valid username, password, and account type.")
            if not household_id:
                raise ValueError("Select a household for the account.")
            household_id = int(household_id)
            if not db.execute("SELECT id FROM households WHERE id=?", (household_id,)).fetchone():
                raise ValueError("Selected household was not found.")
            db.execute(
                "INSERT INTO users(name, username, password_hash, role, household_id) VALUES (?, ?, ?, ?, ?)",
                (name, username, generate_password_hash(password), role, household_id),
            )
            _admin_log(db, "User created", f"{username} ({role})")
            section, message = "users", "User account created."

        elif action == "update_user":
            user_id = int(request.form.get("id", ""))
            existing_user = db.execute("SELECT id, role FROM users WHERE id=?", (user_id,)).fetchone()
            if not existing_user:
                raise ValueError("User account was not found.")
            if existing_user["role"] == "admin" or user_id == session["user"]["id"]:
                raise ValueError("Administrator accounts cannot be changed here.")
            name = request.form.get("name", "").strip()
            username = request.form.get("username", "").strip().lower()
            role = request.form.get("role", "")
            household_id = request.form.get("household_id") or None
            password = request.form.get("password", "")
            if not name or len(username) < 3 or role not in ("homeowner", "household_member"):
                raise ValueError("Provide a name, valid username, and role.")
            if not household_id:
                raise ValueError("Select a household for the account.")
            household_id = int(household_id)
            if not db.execute("SELECT id FROM households WHERE id=?", (household_id,)).fetchone():
                raise ValueError("Selected household was not found.")
            db.execute(
                "UPDATE users SET name=?, username=?, role=?, household_id=? WHERE id=?",
                (name, username, role, household_id, user_id),
            )
            if password:
                if len(password) < 6:
                    raise ValueError("New passwords must be at least 6 characters.")
                db.execute("UPDATE users SET password_hash=? WHERE id=?", (generate_password_hash(password), user_id))
            _admin_log(db, "User updated", f"{username} (user id {user_id})")
            section, message = "users", "User account updated."

        elif action == "set_user_active":
            user_id = int(request.form.get("id", ""))
            is_active = int(request.form.get("is_active", ""))
            user = db.execute("SELECT role, is_active FROM users WHERE id=?", (user_id,)).fetchone()
            if not user or is_active not in (0, 1):
                raise ValueError("User account was not found.")
            if user["role"] == "utility" and is_active:
                raise ValueError("Utility provider accounts have been retired.")
            if user_id == session["user"]["id"] and not is_active:
                raise ValueError("You cannot deactivate your own account.")
            if user["role"] == "admin" and user["is_active"] and not is_active:
                active_admins = db.execute(
                    "SELECT COUNT(*) FROM users WHERE role='admin' AND is_active=1"
                ).fetchone()[0]
                if active_admins <= 1:
                    raise ValueError("At least one active administrator must remain.")
            db.execute("UPDATE users SET is_active=? WHERE id=?", (is_active, user_id))
            _admin_log(db, "User status changed", f"User id {user_id}: {'active' if is_active else 'deactivated'}")
            section, message = "users", "User status updated."

        elif action == "delete_user":
            user_id = int(request.form.get("id", ""))
            user = db.execute("SELECT username, role, is_active FROM users WHERE id=?", (user_id,)).fetchone()
            if not user:
                raise ValueError("User account was not found.")
            if user_id == session["user"]["id"]:
                raise ValueError("You cannot delete your own account.")
            if user["role"] == "admin" and user["is_active"]:
                active_admins = db.execute(
                    "SELECT COUNT(*) FROM users WHERE role='admin' AND is_active=1"
                ).fetchone()[0]
                if active_admins <= 1:
                    raise ValueError("At least one active administrator must remain.")
            provider = db.execute("SELECT id FROM utility_providers WHERE user_id=?", (user_id,)).fetchone()
            if provider:
                assigned = db.execute(
                    "SELECT COUNT(*) FROM households WHERE utility_provider_id=?", (provider["id"],)
                ).fetchone()[0]
                if assigned:
                    raise ValueError("Reassign this provider's households before deleting its account.")
                db.execute("DELETE FROM utility_providers WHERE id=?", (provider["id"],))
            db.execute("DELETE FROM users WHERE id=?", (user_id,))
            _admin_log(db, "User deleted", f"{user['username']} (user id {user_id})")
            section, message = "users", "User account deleted."

        elif action in ("create_household", "update_household"):
            household_id = request.form.get("id")
            name = request.form.get("name", "").strip()
            address = request.form.get("address", "").strip()
            city = request.form.get("city", "").strip()
            rate = _required_number(request.form.get("rate"), "Rate", 0)
            provider_id = request.form.get("utility_provider_id") or None
            if not name:
                raise ValueError("Household name is required.")
            if provider_id and not db.execute(
                "SELECT id FROM utility_providers WHERE id=? AND status='approved'", (provider_id,)
            ).fetchone():
                raise ValueError("Select an approved utility provider.")
            if action == "create_household":
                db.execute(
                    "INSERT INTO households(name, address, city, current_rate, utility_provider_id) VALUES (?, ?, ?, ?, ?)",
                    (name, address, city, rate, provider_id),
                )
                _admin_log(db, "Household created", name)
                message = "Household created."
            else:
                db.execute(
                    "UPDATE households SET name=?, address=?, city=?, current_rate=?, utility_provider_id=? WHERE id=?",
                    (name, address, city, rate, provider_id, int(household_id)),
                )
                _admin_log(db, "Household updated", f"{name} (household id {household_id})")
                message = "Household details updated."
            section = "households"

        elif action == "delete_household":
            household_id = int(request.form.get("id", ""))
            has_data = db.execute(
                """
                SELECT (SELECT COUNT(*) FROM users WHERE household_id=?) +
                       (SELECT COUNT(*) FROM readings WHERE household_id=?) +
                       (SELECT COUNT(*) FROM bills WHERE household_id=?)
                """,
                (household_id, household_id, household_id),
            ).fetchone()[0]
            if has_data:
                raise ValueError("A household with accounts, readings, or bills cannot be deleted.")
            db.execute("DELETE FROM households WHERE id=?", (household_id,))
            _admin_log(db, "Household deleted", f"Household id {household_id}")
            section, message = "households", "Household deleted."

        elif action == "create_provider":
            name = request.form.get("name", "").strip()
            if not name:
                raise ValueError("Provider name is required.")
            db.execute(
                "INSERT INTO utility_providers(name, contact, address, status) VALUES (?, ?, ?, 'pending')",
                (name, request.form.get("contact", "").strip(), request.form.get("address", "").strip()),
            )
            _admin_log(db, "Provider application added", name)
            section, message = "providers", "Provider application added for review."

        elif action == "update_provider":
            provider_id = int(request.form.get("id", ""))
            name = request.form.get("name", "").strip()
            if not name:
                raise ValueError("Provider name is required.")
            db.execute(
                "UPDATE utility_providers SET name=?, contact=?, address=? WHERE id=?",
                (name, request.form.get("contact", "").strip(), request.form.get("address", "").strip(), provider_id),
            )
            _admin_log(db, "Provider updated", f"{name} (provider id {provider_id})")
            section, message = "providers", "Provider details updated."

        elif action == "provider_decision":
            provider_id = int(request.form.get("id", ""))
            decision = request.form.get("decision", "")
            if decision not in ("approved", "rejected"):
                raise ValueError("Choose approve or reject.")
            provider = db.execute(
                "SELECT name, user_id FROM utility_providers WHERE id=?", (provider_id,)
            ).fetchone()
            if not provider:
                raise ValueError("Provider application was not found.")
            db.execute("UPDATE utility_providers SET status=? WHERE id=?", (decision, provider_id))
            if provider["user_id"]:
                db.execute(
                    "UPDATE users SET is_active=? WHERE id=?",
                    (1 if decision == "approved" else 0, provider["user_id"]),
                )
            _admin_log(db, f"Provider {decision}", provider["name"])
            section, message = "providers", f"Provider {decision}."

        elif action == "delete_provider":
            provider_id = int(request.form.get("id", ""))
            provider = db.execute(
                "SELECT name, user_id FROM utility_providers WHERE id=?", (provider_id,)
            ).fetchone()
            if not provider:
                raise ValueError("Provider was not found.")
            assigned = db.execute(
                "SELECT COUNT(*) FROM households WHERE utility_provider_id=?", (provider_id,)
            ).fetchone()[0]
            if assigned:
                raise ValueError("Reassign this provider's households before deleting it.")
            if provider["user_id"]:
                db.execute("UPDATE users SET is_active=0 WHERE id=?", (provider["user_id"],))
            db.execute("DELETE FROM utility_providers WHERE id=?", (provider_id,))
            _admin_log(db, "Provider deleted", provider["name"])
            section, message = "providers", "Provider deleted."

        elif action == "create_rate":
            rate = _required_number(request.form.get("rate_per_kwh"), "Rate", 0)
            effective_date = request.form.get("effective_date", "")
            date.fromisoformat(effective_date)
            scope = request.form.get("scope", "")
            provider_id = request.form.get("utility_provider_id") or None
            household_id = request.form.get("household_id") or None
            if scope == "provider" and not provider_id:
                raise ValueError("Select a utility provider.")
            if scope == "household" and not household_id:
                raise ValueError("Select a household.")
            if scope not in ("global", "provider", "household"):
                raise ValueError("Select a valid rate scope.")
            provider_id = int(provider_id) if scope == "provider" else None
            household_id = int(household_id) if scope == "household" else None
            if provider_id and not db.execute(
                "SELECT id FROM utility_providers WHERE id=? AND status='approved'", (provider_id,)
            ).fetchone():
                raise ValueError("Select an approved utility provider.")
            if household_id and not db.execute(
                "SELECT id FROM households WHERE id=?", (household_id,)
            ).fetchone():
                raise ValueError("Selected household was not found.")
            db.execute(
                """
                INSERT INTO electricity_rates(utility_provider_id, household_id, rate_per_kwh, effective_date, created_by)
                VALUES (?, ?, ?, ?, ?)
                """,
                (provider_id, household_id, rate, effective_date, session["user"]["id"]),
            )
            if effective_date <= date.today().isoformat():
                if scope == "global":
                    db.execute("UPDATE households SET current_rate=?", (rate,))
                elif provider_id:
                    db.execute(
                        "UPDATE households SET current_rate=? WHERE utility_provider_id=?",
                        (rate, provider_id),
                    )
                else:
                    db.execute("UPDATE households SET current_rate=? WHERE id=?", (rate, household_id))
            _admin_log(db, "Electricity rate set", f"{rate:.4f}/kWh effective {effective_date} ({scope})")
            section, message = "rates", "Electricity rate saved."

        elif action in ("approve_rate_proposal", "reject_rate_proposal"):
            proposal_id = int(request.form.get("id", ""))
            proposal = db.execute(
                """
                SELECT rp.*, p.status AS provider_status
                FROM rate_proposals rp
                JOIN utility_providers p ON p.id = rp.utility_provider_id
                WHERE rp.id = ? AND rp.status = 'pending'
                """,
                (proposal_id,),
            ).fetchone()
            if not proposal:
                raise ValueError("Pending rate proposal was not found.")
            if action == "approve_rate_proposal":
                if proposal["provider_status"] != "approved":
                    raise ValueError("Only an approved provider can have a rate proposal approved.")
                db.execute(
                    """
                    INSERT INTO electricity_rates(
                        utility_provider_id, rate_per_kwh, effective_date, created_by
                    ) VALUES (?, ?, ?, ?)
                    """,
                    (
                        proposal["utility_provider_id"],
                        proposal["rate_per_kwh"],
                        proposal["effective_date"],
                        session["user"]["id"],
                    ),
                )
                if proposal["effective_date"] <= date.today().isoformat():
                    db.execute(
                        "UPDATE households SET current_rate = ? WHERE utility_provider_id = ?",
                        (proposal["rate_per_kwh"], proposal["utility_provider_id"]),
                    )
                result_status = "approved"
                message = "Rate proposal approved and added to the rate schedule."
            else:
                result_status = "rejected"
                message = "Rate proposal rejected."
            updated = db.execute(
                """
                UPDATE rate_proposals
                SET status = ?, reviewed_by = ?, reviewed_at = ?
                WHERE id = ? AND status = 'pending'
                """,
                (
                    result_status,
                    session["user"]["id"],
                    datetime.now().isoformat(timespec="seconds"),
                    proposal_id,
                ),
            )
            if not updated.rowcount:
                raise ValueError("Rate proposal was already reviewed.")
            _admin_log(
                db,
                f"Rate proposal {result_status}",
                f"Proposal {proposal_id} from provider {proposal['utility_provider_id']}",
            )
            section = "rates"

        elif action in ("update_rate", "delete_rate"):
            rate_id = int(request.form.get("id", ""))
            if action == "delete_rate":
                db.execute("DELETE FROM electricity_rates WHERE id=?", (rate_id,))
                _admin_log(db, "Electricity rate deleted", f"Rate record {rate_id}")
                message = "Rate record deleted."
            else:
                rate = _required_number(request.form.get("rate_per_kwh"), "Rate", 0)
                effective_date = request.form.get("effective_date", "")
                date.fromisoformat(effective_date)
                db.execute(
                    "UPDATE electricity_rates SET rate_per_kwh=?, effective_date=? WHERE id=?",
                    (rate, effective_date, rate_id),
                )
                _admin_log(db, "Electricity rate updated", f"Rate record {rate_id}")
                message = "Rate record updated."
            section = "rates"

        elif action == "update_reading":
            reading_id = int(request.form.get("id", ""))
            household_id = int(request.form.get("household_id", ""))
            meter_reading = _required_number(request.form.get("meter_reading"), "Meter reading", 0)
            reading_date = request.form.get("reading_date", "")
            date.fromisoformat(reading_date)
            if not db.execute("SELECT id FROM households WHERE id=?", (household_id,)).fetchone():
                raise ValueError("Selected household was not found.")
            existing_reading = db.execute(
                "SELECT household_id FROM readings WHERE id = ?", (reading_id,)
            ).fetchone()
            if not existing_reading:
                raise ValueError("Reading was not found.")
            validate_meter_reading_order(
                db, household_id, meter_reading, reading_date, reading_id
            )
            db.execute(
                """
                UPDATE readings SET household_id=?, meter_reading=?, reading_date=?, notes=?,
                                    verification_status='pending'
                WHERE id=?
                """,
                (
                    household_id,
                    meter_reading,
                    reading_date,
                    request.form.get("notes", "").strip(),
                    reading_id,
                ),
            )
            recalculate_household_usage(db, existing_reading["household_id"])
            if household_id != existing_reading["household_id"]:
                recalculate_household_usage(db, household_id)
            _admin_log(db, "Reading edited", f"Reading id {reading_id}")
            section, message = "readings", "Reading updated and returned to pending verification."

        elif action in ("verify_reading", "delete_reading"):
            reading_id = int(request.form.get("id", ""))
            if action == "delete_reading":
                reading = db.execute(
                    "SELECT household_id FROM readings WHERE id = ?", (reading_id,)
                ).fetchone()
                if not reading:
                    raise ValueError("Reading was not found.")
                db.execute("DELETE FROM readings WHERE id=?", (reading_id,))
                recalculate_household_usage(db, reading["household_id"])
                _admin_log(db, "Reading deleted", f"Reading id {reading_id}")
                message = "Reading deleted."
            else:
                status = request.form.get("status", "")
                if status not in ("pending", "verified", "rejected"):
                    raise ValueError("Select a valid verification status.")
                db.execute("UPDATE readings SET verification_status=? WHERE id=?", (status, reading_id))
                _admin_log(db, "Reading verification changed", f"Reading id {reading_id}: {status}")
                message = f"Reading marked {status}."
            section = "readings"

        elif action == "generate_bills":
            periods = db.execute(
                """
                SELECT household_id, substr(reading_date, 1, 7) AS billing_month, SUM(kwh_used) AS kwh_used
                FROM readings
                WHERE verification_status='verified' AND kwh_used > 0
                GROUP BY household_id, substr(reading_date, 1, 7)
                """
            ).fetchall()
            created = 0
            for period in periods:
                existing = db.execute(
                    "SELECT id FROM bills WHERE household_id=? AND billing_month=?",
                    (period["household_id"], period["billing_month"]),
                ).fetchone()
                if existing:
                    continue
                household = db.execute(
                    "SELECT current_rate, utility_provider_id FROM households WHERE id=?",
                    (period["household_id"],),
                ).fetchone()
                effective_by = period["billing_month"] + "-31"
                rate_row = db.execute(
                    """
                    SELECT rate_per_kwh FROM electricity_rates
                    WHERE effective_date <= ? AND (
                        household_id=? OR utility_provider_id=? OR
                        (household_id IS NULL AND utility_provider_id IS NULL)
                    )
                    ORDER BY CASE WHEN household_id=? THEN 0
                                  WHEN utility_provider_id=? AND utility_provider_id IS NOT NULL THEN 1
                                  ELSE 2 END,
                             effective_date DESC, id DESC
                    LIMIT 1
                    """,
                    (
                        effective_by,
                        period["household_id"],
                        household["utility_provider_id"],
                        period["household_id"],
                        household["utility_provider_id"],
                    ),
                ).fetchone()
                rate = rate_row["rate_per_kwh"] if rate_row else household["current_rate"]
                amount = round(period["kwh_used"] * rate, 2)
                db.execute(
                    "INSERT INTO bills(household_id, billing_month, kwh_used, amount, status) VALUES (?, ?, ?, ?, 'unpaid')",
                    (period["household_id"], period["billing_month"], period["kwh_used"], amount),
                )
                created += 1
            _admin_log(db, "Bills generated", f"{created} bills generated from verified readings")
            section, message = "bills", f"Generated {created} bill(s) from verified readings."

        elif action in ("update_bill", "delete_bill"):
            bill_id = int(request.form.get("id", ""))
            if action == "delete_bill":
                db.execute("DELETE FROM bills WHERE id=?", (bill_id,))
                _admin_log(db, "Bill deleted", f"Bill id {bill_id}")
                message = "Bill deleted."
            else:
                amount = _required_number(request.form.get("amount"), "Bill amount", 0)
                status = request.form.get("status", "")
                if status not in ("unpaid", "paid", "overdue"):
                    raise ValueError("Select a valid payment status.")
                db.execute("UPDATE bills SET amount=?, status=? WHERE id=?", (amount, status, bill_id))
                _admin_log(db, "Bill updated", f"Bill id {bill_id}: {status}")
                message = "Bill details updated."
            section = "bills"

        elif action == "create_appliance":
            name = request.form.get("name", "").strip()
            wattage = _required_number(request.form.get("wattage"), "Default wattage", 1)
            if not name:
                raise ValueError("Appliance name is required.")
            db.execute(
                "INSERT INTO appliances(name, wattage) VALUES (?, ?)",
                (name, wattage),
            )
            _admin_log(db, "Appliance added", f"{name}: {wattage:g} W")
            section, message = "appliances", "Appliance added."

        elif action == "update_appliance":
            appliance_id = int(request.form.get("id", ""))
            name = request.form.get("name", "").strip()
            wattage = _required_number(request.form.get("wattage"), "Default wattage", 1)
            if not name:
                raise ValueError("Appliance name is required.")
            if not db.execute("SELECT id FROM appliances WHERE id=?", (appliance_id,)).fetchone():
                raise ValueError("Appliance was not found.")
            db.execute(
                "UPDATE appliances SET name=?, wattage=? WHERE id=?",
                (name, wattage, appliance_id),
            )
            _admin_log(db, "Appliance updated", f"{name}: {wattage:g} W")
            section, message = "appliances", "Appliance updated."

        elif action == "toggle_appliance":
            appliance_id = int(request.form.get("id", ""))
            is_active = int(request.form.get("is_active", ""))
            if is_active not in (0, 1) or not db.execute(
                "SELECT id FROM appliances WHERE id=?", (appliance_id,)
            ).fetchone():
                raise ValueError("Appliance was not found.")
            db.execute("UPDATE appliances SET is_active=? WHERE id=?", (is_active, appliance_id))
            _admin_log(db, "Appliance status changed", f"Appliance id {appliance_id}: {is_active}")
            section, message = "appliances", "Appliance status updated."

        elif action == "create_suggestion":
            title = request.form.get("title", "").strip()
            description = request.form.get("description", "").strip()
            if not title or not description:
                raise ValueError("A title and saving tip are required.")
            db.execute(
                "INSERT INTO saving_suggestions(title, description) VALUES (?, ?)",
                (title, description),
            )
            _admin_log(db, "Saving suggestion added", title)
            section, message = "suggestions", "Saving suggestion added."

        elif action == "update_suggestion":
            suggestion_id = int(request.form.get("id", ""))
            title = request.form.get("title", "").strip()
            description = request.form.get("description", "").strip()
            is_active = int(request.form.get("is_active", ""))
            if not title or not description or is_active not in (0, 1):
                raise ValueError("Enter a title, tip, and valid visibility setting.")
            if not db.execute(
                "SELECT id FROM saving_suggestions WHERE id=?", (suggestion_id,)
            ).fetchone():
                raise ValueError("Saving suggestion was not found.")
            db.execute(
                "UPDATE saving_suggestions SET title=?, description=?, is_active=? WHERE id=?",
                (title, description, is_active, suggestion_id),
            )
            _admin_log(db, "Saving suggestion updated", title)
            section, message = "suggestions", "Saving suggestion updated."

        elif action == "delete_suggestion":
            suggestion_id = int(request.form.get("id", ""))
            suggestion = db.execute(
                "SELECT title FROM saving_suggestions WHERE id=?", (suggestion_id,)
            ).fetchone()
            if not suggestion:
                raise ValueError("Saving suggestion was not found.")
            db.execute("DELETE FROM saving_suggestions WHERE id=?", (suggestion_id,))
            _admin_log(db, "Saving suggestion deleted", suggestion["title"])
            section, message = "suggestions", "Saving suggestion deleted."

        elif action == "update_profile":
            name = request.form.get("name", "").strip()
            username = request.form.get("username", "").strip().lower()
            password = request.form.get("password", "")
            user_id = session["user"]["id"]
            if not name or len(username) < 3:
                raise ValueError("Enter a name and a username with at least 3 characters.")
            if password and len(password) < 6:
                raise ValueError("New passwords must be at least 6 characters.")
            db.execute("UPDATE users SET name=?, username=? WHERE id=?", (name, username, user_id))
            if password:
                db.execute(
                    "UPDATE users SET password_hash=? WHERE id=?",
                    (generate_password_hash(password), user_id),
                )
            updated_profile = (name, username)
            _admin_log(db, "Profile updated", "Administrator profile settings changed")
            section, message = "settings", "Profile settings saved."

        else:
            raise ValueError("Unknown administration action.")

        db.commit()
        if updated_profile:
            session["user"]["name"], session["user"]["username"] = updated_profile
        return _admin_redirect(section, message)
    except ValueError as exc:
        db.rollback()
        _admin_log(db, "Admin action rejected", str(exc), "warning")
        db.commit()
        return _admin_redirect(section, str(exc), "error")
    except sqlite3.IntegrityError:
        db.rollback()
        _admin_log(db, "Admin action failed", f"Constraint rejected action: {action}", "error")
        db.commit()
        return _admin_redirect(
            section,
            "The change conflicts with existing data. Check usernames and assigned records.",
            "error",
        )


@app.route("/architecture")
def architecture_page():
    return render_template("architecture.html")


@app.route("/compare")
def compare_page():
    return render_template("compare.html")


@app.route("/api/readings", methods=["GET", "POST"])
@login_required(("admin", "homeowner", "household_member"))
def api_readings_collection():
    db = get_db(app.config["DATABASE"])
    if request.method == "GET":
        limit = min(int(request.args.get("limit", 50)), 200)
        role = session["user"]["role"]
        if role in HOUSEHOLD_ROLES:
            household_id = _managed_household_id(db, request.args.get("household_id"))
            if role == "household_member":
                household_id = _current_household_id(db)
            rows = db.execute(
                "SELECT * FROM readings WHERE household_id = ? ORDER BY reading_date DESC, id DESC LIMIT ?",
                (household_id, limit),
            ).fetchall() if household_id else []
        else:
            rows = db.execute(
                "SELECT * FROM readings ORDER BY reading_date DESC, id DESC LIMIT ?", (limit,)
            ).fetchall()
        return jsonify([dict(row) for row in rows])

    if session["user"]["role"] == "household_member":
        return jsonify({"error": "Household members can view but cannot submit meter readings"}), 403

    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "A JSON object is required"}), 400
    required = ("meter_reading", "reading_date")
    if any(field not in data for field in required):
        return jsonify({"error": "meter_reading and reading_date are required"}), 400
    try:
        if session["user"]["role"] == "homeowner":
            household_id = _managed_household_id(db, data.get("household_id"))
            if not household_id:
                return jsonify({"error": "Homeowner account is not assigned to a household"}), 400
        else:
            household_id = int(data.get("household_id") or _household_id(db) or 0)
        reading = ElectricityReading(
            household_id=household_id,
            meter_reading=float(data["meter_reading"]),
            reading_date=str(data["reading_date"]),
            notes=str(data.get("notes", "")),
        )
        reading.validate()
    except (TypeError, ValueError) as exc:
        return jsonify({"error": str(exc)}), 400
    household = db.execute("SELECT id FROM households WHERE id = ?", (reading.household_id,)).fetchone()
    if not household:
        return jsonify({"error": "Household not found"}), 400
    try:
        validate_meter_reading_order(
            db, reading.household_id, reading.meter_reading, reading.reading_date
        )
        cursor = db.execute(
            "INSERT INTO readings(household_id, meter_reading, kwh_used, reading_date, notes) VALUES (?, ?, 0, ?, ?)",
            (reading.household_id, reading.meter_reading, reading.reading_date, reading.notes),
        )
        recalculate_household_usage(db, reading.household_id)
    except ValueError as exc:
        db.rollback()
        return jsonify({"error": str(exc)}), 400
    db.commit()
    row = db.execute("SELECT * FROM readings WHERE id = ?", (cursor.lastrowid,)).fetchone()
    return jsonify(dict(row)), 201


def _household_id(db):
    row = db.execute("SELECT id FROM households ORDER BY id LIMIT 1").fetchone()
    return row["id"] if row else None


@app.route("/api/readings/<int:reading_id>", methods=["GET", "PUT", "DELETE"])
@login_required(("admin", "homeowner", "household_member"))
def api_reading(reading_id):
    db = get_db(app.config["DATABASE"])
    row = db.execute("SELECT * FROM readings WHERE id = ?", (reading_id,)).fetchone()
    if not row:
        return jsonify({"error": "Reading not found"}), 404
    if session["user"]["role"] in HOUSEHOLD_ROLES:
        household_id = _managed_household_id(db, row["household_id"])
        if not household_id or row["household_id"] != household_id:
            return jsonify({"error": "Reading not found"}), 404
    if request.method == "GET":
        return jsonify(dict(row))
    if session["user"]["role"] not in ("admin", "homeowner"):
        return jsonify({"error": "Household members can view but cannot edit or delete readings"}), 403
    if request.method == "DELETE":
        try:
            db.execute("DELETE FROM readings WHERE id = ?", (reading_id,))
            recalculate_household_usage(db, row["household_id"])
        except ValueError as exc:
            db.rollback()
            return jsonify({"error": str(exc)}), 400
        db.commit()
        return "", 204
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "A JSON object is required"}), 400
    if "meter_reading" not in data or "reading_date" not in data:
        return jsonify({"error": "meter_reading and reading_date are required"}), 400
    try:
        reading = ElectricityReading(row["household_id"], float(data["meter_reading"]), str(data["reading_date"]), str(data.get("notes", "")))
        reading.validate()
        validate_meter_reading_order(
            db, row["household_id"], reading.meter_reading, reading.reading_date, reading_id
        )
    except (TypeError, ValueError) as exc:
        return jsonify({"error": str(exc)}), 400
    try:
        db.execute(
            "UPDATE readings SET meter_reading = ?, reading_date = ?, notes = ? WHERE id = ?",
            (reading.meter_reading, reading.reading_date, reading.notes, reading_id),
        )
        recalculate_household_usage(db, row["household_id"])
    except ValueError as exc:
        db.rollback()
        return jsonify({"error": str(exc)}), 400
    db.commit()
    return jsonify(dict(db.execute("SELECT * FROM readings WHERE id = ?", (reading_id,)).fetchone()))


@app.route("/api/bills", methods=["GET"])
@login_required(("admin", "homeowner", "household_member"))
def api_bills():
    db = get_db(app.config["DATABASE"])
    if session["user"]["role"] in HOUSEHOLD_ROLES:
        household_id = _current_household_id(db)
        rows = db.execute(
            "SELECT * FROM bills WHERE household_id = ? ORDER BY billing_month DESC, id DESC",
            (household_id,),
        ).fetchall() if household_id else []
    else:
        rows = db.execute("SELECT * FROM bills ORDER BY billing_month DESC").fetchall()
    return jsonify([dict(row) for row in rows])


@app.route("/api/weather")
@login_required()
def api_weather():
    try:
        return jsonify(get_weather())
    except Exception as exc:
        db = get_db(app.config["DATABASE"])
        _admin_log(db, "Weather service error", str(exc), "error")
        db.commit()
        return jsonify({"error": str(exc), "fallback": True}), 503


@app.route("/api/pipeline/run", methods=["POST"])
@login_required(("admin",))
def api_pipeline_run():
    try:
        result = run_pipeline(app.config["DATABASE"])
        return jsonify(result), 200
    except Exception as exc:
        db = get_db(app.config["DATABASE"])
        _admin_log(db, "Pipeline error", str(exc), "error")
        db.commit()
        return jsonify({"error": str(exc)}), 500


@app.route("/api/users", methods=["POST"])
@login_required(("admin",))
def api_create_user():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "A JSON object is required"}), 400
    fields = ("name", "username", "password", "role")
    if any(not isinstance(data.get(field), str) or not data[field].strip() for field in fields):
        return jsonify({"error": "name, username, password and role are required"}), 400
    name = data["name"].strip()
    username = data["username"].strip().lower()
    password = data["password"]
    role = data["role"]
    if role not in ("homeowner", "household_member"):
        return jsonify({"error": "role must be homeowner or household_member"}), 400
    if len(username) < 3 or len(password) < 6:
        return jsonify({"error": "username must contain 3 characters and password 6 characters"}), 400
    db = get_db(app.config["DATABASE"])
    if db.execute("SELECT id FROM users WHERE username = ?", (username,)).fetchone():
        return jsonify({"error": "Username already exists"}), 409
    try:
        household_id = int(data.get("household_id", ""))
    except (TypeError, ValueError):
        return jsonify({"error": "household_id is required"}), 400
    if not db.execute("SELECT id FROM households WHERE id = ?", (household_id,)).fetchone():
        return jsonify({"error": "Household not found"}), 400
    db.execute(
        "INSERT INTO users(name, username, password_hash, role, household_id) VALUES (?, ?, ?, ?, ?)",
        (name, username, generate_password_hash(password), role, household_id),
    )
    db.commit()
    return jsonify({"name": name, "username": username, "role": role}), 201


@app.route("/api/health")
def api_health():
    return jsonify({"status": "live", "database": "SQLite", "timestamp": datetime.now().isoformat()})


if __name__ == "__main__":
    os.makedirs("data", exist_ok=True)
    init_db(app.config["DATABASE"])
    app.run(host="127.0.0.1", port=5001, debug=False)
