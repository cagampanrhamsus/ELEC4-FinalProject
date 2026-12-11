import os
import tempfile
import unittest
from datetime import date, timedelta
from unittest.mock import patch

import app as app_module


class TestVoltTrack(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.NamedTemporaryFile(delete=False)
        self.temp.close()
        os.unlink(self.temp.name)
        app_module.app.config.update(TESTING=True, DATABASE=self.temp.name)
        app_module.app._database_ready = False
        app_module.init_db(self.temp.name)
        app_module.app._database_ready = True
        # Admin accounts are intentionally not part of the shipped seed data.
        # Add one to the isolated test database for administrator route coverage.
        with app_module.app.app_context():
            db = app_module.get_db(app_module.app.config["DATABASE"])
            db.execute(
                "INSERT INTO users(name, username, password_hash, role) VALUES (?, ?, ?, ?)",
                ("Test Administrator", "admin", app_module.generate_password_hash("admin123"), "admin"),
            )
            db.commit()
        self.client = app_module.app.test_client()

    def tearDown(self):
        if os.path.exists(self.temp.name):
            os.unlink(self.temp.name)

    def login(self, username="household01", password="house123"):
        return self.client.post("/login", data={"username": username, "password": password})

    def test_health_endpoint(self):
        response = self.client.get("/api/health")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json["status"], "live")

    def test_login_and_readings_endpoint(self):
        self.login()
        response = self.client.get("/api/readings")
        self.assertEqual(response.status_code, 200)
        self.assertGreater(len(response.json), 0)

    def test_logout_clears_session(self):
        self.login()
        response = self.client.get("/logout")
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.headers["Location"], "/login")
        readings = self.client.get("/api/readings")
        self.assertEqual(readings.status_code, 302)
        self.assertEqual(readings.headers["Location"], "/login")

    def test_deleted_account_session_is_rejected(self):
        self.login("admin", "admin123")
        with app_module.app.app_context():
            db = app_module.get_db(app_module.app.config["DATABASE"])
            db.execute("UPDATE system_logs SET user_id=NULL WHERE user_id=(SELECT id FROM users WHERE username='admin')")
            db.execute("DELETE FROM users WHERE username='admin'")
            db.commit()
        response = self.client.get("/admin")
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.headers["Location"], "/login")

    def test_household_navigation_opens_separate_pages(self):
        self.login()
        dashboard = self.client.get("/")
        self.assertEqual(dashboard.status_code, 200)
        for label in (
            "Dashboard",
            "Appliance Management",
            "Meter Reading Log",
            "Bill Estimator",
            "Monthly Trends",
            "Saving Suggestions",
            "Household Member Management",
            "Profile &amp; Settings",
        ):
            self.assertIn(label.encode(), dashboard.data)
        self.assertNotIn(b"User Management", dashboard.data)

        pages = {
            "/household/appliances": "Appliance Management",
            "/readings": "Meter Reading Log",
            "/household/estimator": "Bill Estimator",
            "/household/trends": "Monthly Trends",
            "/household/suggestions": "Saving Suggestions",
            "/household/members": "Household Member Management",
            "/bills": "Billing History",
            "/household/settings": "Profile &amp; Settings",
        }
        for path, heading in pages.items():
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertEqual(response.status_code, 200)
                self.assertIn(f"<h1>{heading}</h1>".encode(), response.data)

    def test_homeowner_can_manage_only_members_in_own_household(self):
        self.login()
        with app_module.app.app_context():
            db = app_module.get_db(app_module.app.config["DATABASE"])
            own_household_id = db.execute(
                "SELECT household_id FROM users WHERE username='household01'"
            ).fetchone()["household_id"]
            other_household_id = db.execute(
                "SELECT household_id FROM users WHERE username='household02'"
            ).fetchone()["household_id"]
            db.execute(
                """
                INSERT INTO users(name, username, password_hash, role, household_id)
                VALUES ('Other Member', 'othermember', ?, 'household_member', ?)
                """,
                (app_module.generate_password_hash("member123"), other_household_id),
            )
            other_member_id = db.execute("SELECT last_insert_rowid()").fetchone()[0]
            db.commit()

        created = self.client.post(
            "/household/members",
            data={
                "action": "create",
                "name": "Family Member",
                "username": "familymember",
                "password": "member123",
            },
        )
        self.assertEqual(created.status_code, 302)
        with app_module.app.app_context():
            db = app_module.get_db(app_module.app.config["DATABASE"])
            member = db.execute(
                "SELECT id, role, household_id FROM users WHERE username='familymember'"
            ).fetchone()
        self.assertEqual(
            (member["role"], member["household_id"]),
            ("household_member", own_household_id),
        )

        updated = self.client.post(
            "/household/members",
            data={
                "action": "update",
                "id": member["id"],
                "name": "Updated Member",
                "username": "updatedmember",
                "password": "updated123",
            },
        )
        self.assertEqual(updated.status_code, 302)
        with app_module.app.app_context():
            db = app_module.get_db(app_module.app.config["DATABASE"])
            updated_member = db.execute(
                "SELECT name, password_hash FROM users WHERE id=?",
                (member["id"],),
            ).fetchone()
        self.assertEqual(updated_member["name"], "Updated Member")
        self.assertTrue(app_module.check_password_hash(updated_member["password_hash"], "updated123"))

        self.client.post(
            "/household/members",
            data={"action": "set_active", "id": member["id"], "is_active": "0"},
        )
        self.client.post(
            "/household/members",
            data={"action": "set_active", "id": member["id"], "is_active": "1"},
        )
        self.client.post(
            "/household/members",
            data={
                "action": "update",
                "id": other_member_id,
                "name": "Stolen Access",
                "username": "othermember",
            },
        )
        with app_module.app.app_context():
            db = app_module.get_db(app_module.app.config["DATABASE"])
            own_member = db.execute(
                "SELECT is_active FROM users WHERE id=?",
                (member["id"],),
            ).fetchone()
            foreign_member = db.execute(
                "SELECT name, household_id FROM users WHERE id=?",
                (other_member_id,),
            ).fetchone()
        self.assertEqual(own_member["is_active"], 1)
        self.assertEqual(
            (foreign_member["name"], foreign_member["household_id"]),
            ("Other Member", other_household_id),
        )
        page = self.client.get("/household/members")
        self.assertIn(b"Updated Member", page.data)
        self.assertNotIn(b"Other Member", page.data)

    def test_household_appliance_crud_is_scoped_to_owner(self):
        self.login()
        added = self.client.post(
            "/household/appliances",
            data={"action": "add", "name": "Desk lamp", "wattage": "12", "hours_per_day": "5"},
        )
        self.assertEqual(added.status_code, 302)
        with app_module.app.app_context():
            db = app_module.get_db(app_module.app.config["DATABASE"])
            own = db.execute(
                "SELECT id, household_id FROM household_appliances WHERE name='Desk lamp'"
            ).fetchone()
            second_household_id = db.execute(
                "SELECT id FROM households WHERE id != ? ORDER BY id LIMIT 1",
                (own["household_id"],),
            ).fetchone()["id"]
            db.execute(
                """
                INSERT INTO household_appliances(household_id, name, wattage, hours_per_day)
                VALUES (?, 'Other household appliance', 50, 2)
                """,
                (second_household_id,),
            )
            other_id = db.execute("SELECT last_insert_rowid()").fetchone()[0]
            db.commit()

        denied_update = self.client.post(
            "/household/appliances",
            data={
                "action": "update",
                "id": other_id,
                "name": "Changed appliance",
                "wattage": "60",
                "hours_per_day": "3",
            },
        )
        self.assertEqual(denied_update.status_code, 302)
        page = self.client.get("/household/appliances")
        self.assertIn(b"Desk lamp", page.data)
        self.assertNotIn(b"Other household appliance", page.data)

        self.client.post(
            "/household/appliances",
            data={
                "action": "update",
                "id": own["id"],
                "name": "Reading lamp",
                "wattage": "15",
                "hours_per_day": "4",
            },
        )
        with app_module.app.app_context():
            db = app_module.get_db(app_module.app.config["DATABASE"])
            appliance = db.execute(
                "SELECT name, wattage, hours_per_day FROM household_appliances WHERE id=?",
                (own["id"],),
            ).fetchone()
            other = db.execute(
                "SELECT name, wattage FROM household_appliances WHERE id=?",
                (other_id,),
            ).fetchone()
        self.assertEqual((appliance["name"], appliance["wattage"], appliance["hours_per_day"]), ("Reading lamp", 15, 4))
        self.assertEqual((other["name"], other["wattage"]), ("Other household appliance", 50))

        self.client.post(
            "/household/appliances",
            data={"action": "delete", "id": own["id"]},
        )
        with app_module.app.app_context():
            db = app_module.get_db(app_module.app.config["DATABASE"])
            self.assertIsNone(db.execute("SELECT id FROM household_appliances WHERE id=?", (own["id"],)).fetchone())
            self.assertIsNotNone(db.execute("SELECT id FROM household_appliances WHERE id=?", (other_id,)).fetchone())

    def test_household_estimator_uses_effective_rate_and_scoped_usage(self):
        self.login()
        today = date.today().isoformat()
        with app_module.app.app_context():
            db = app_module.get_db(app_module.app.config["DATABASE"])
            own_id = db.execute(
                "SELECT household_id FROM users WHERE username='household01'"
            ).fetchone()["household_id"]
            other_id = db.execute(
                "SELECT household_id FROM users WHERE username='household02'"
            ).fetchone()["household_id"]
            db.execute("DELETE FROM readings WHERE household_id IN (?, ?)", (own_id, other_id))
            db.execute(
                "INSERT INTO readings(household_id, meter_reading, kwh_used, reading_date) VALUES (?, 100, 50, ?)",
                (own_id, today),
            )
            db.execute(
                "INSERT INTO readings(household_id, meter_reading, kwh_used, reading_date) VALUES (?, 100, 1000, ?)",
                (other_id, today),
            )
            db.execute(
                "INSERT INTO electricity_rates(rate_per_kwh, effective_date) VALUES (10, '2000-01-01')"
            )
            db.execute(
                """
                INSERT INTO electricity_rates(household_id, rate_per_kwh, effective_date)
                VALUES (?, 17, '2000-01-01')
                """,
                (own_id,),
            )
            db.execute(
                "INSERT INTO bills(household_id, billing_month, kwh_used, amount) VALUES (?, ?, 50, 850)",
                (own_id, today[:7]),
            )
            db.execute(
                "INSERT INTO bills(household_id, billing_month, kwh_used, amount) VALUES (?, ?, 1000, 17000)",
                (other_id, today[:7]),
            )
            # 100W x 4h x 30 days = 12 kWh projected monthly usage
            db.execute(
                "INSERT INTO household_appliances(household_id, name, wattage, hours_per_day) VALUES (?, 'Own lamp', 100, 4)",
                (own_id,),
            )
            # Large appliance in another household must NOT affect this estimate
            db.execute(
                "INSERT INTO household_appliances(household_id, name, wattage, hours_per_day) VALUES (?, 'Other heater', 5000, 10)",
                (other_id,),
            )
            db.commit()

        estimator = self.client.get("/household/estimator")
        self.assertIn(b"12.00 kWh", estimator.data)
        self.assertIn(b"17.00/kWh", estimator.data)
        self.assertIn(b"204.00", estimator.data)
        recalculated = self.client.post("/household/estimator", data={"monthly_kwh": "25"})
        self.assertIn(b"425.00", recalculated.data)
        history = self.client.get("/bills")
        self.assertIn(b"850.00", history.data)
        self.assertNotIn(b"17000.00", history.data)

    def test_bill_estimator_updates_from_appliances_and_readings_for_members(self):
        self.login()
        today = date.today().isoformat()
        with app_module.app.app_context():
            db = app_module.get_db(app_module.app.config["DATABASE"])
            household_id = db.execute(
                "SELECT household_id FROM users WHERE username='household01'"
            ).fetchone()["household_id"]
            db.execute("DELETE FROM readings WHERE household_id=?", (household_id,))
            db.execute(
                """
                INSERT INTO readings(household_id, meter_reading, kwh_used, reading_date, notes)
                VALUES (?, 500, 0, ?, 'Baseline reading')
                """,
                (household_id, today),
            )
            db.execute(
                """
                INSERT INTO household_appliances(household_id, name, wattage, hours_per_day)
                VALUES (?, 'Test appliance', 100, 10)
                """,
                (household_id,),
            )
            rate = db.execute(
                "SELECT current_rate FROM households WHERE id=?",
                (household_id,),
            ).fetchone()["current_rate"]
            db.commit()

        appliance_estimate = self.client.get("/household/estimator")
        self.assertIn(b"30.00 kWh", appliance_estimate.data)
        self.assertIn(f"₱{30 * rate:.2f}".encode(), appliance_estimate.data)
        self.assertIn(b"appliance usage projected over 30 days", appliance_estimate.data)

        reading = self.client.post(
            "/api/readings",
            json={"meter_reading": 550, "reading_date": today},
        )
        self.assertEqual(reading.status_code, 201)
        reading_estimate = self.client.get("/household/estimator")
        self.assertIn(b"30.00 kWh", reading_estimate.data)
        self.assertIn(f"₱{30 * rate:.2f}".encode(), reading_estimate.data)
        self.assertIn(b"appliance usage projected over 30 days", reading_estimate.data)

        with app_module.app.app_context():
            db = app_module.get_db(app_module.app.config["DATABASE"])
            db.execute(
                """
                INSERT INTO users(name, username, password_hash, role, household_id)
                VALUES ('Shared Household Member', 'sharedmember', ?, 'household_member', ?)
                """,
                (app_module.generate_password_hash("member123"), household_id),
            )
            db.commit()
        self.login("sharedmember", "member123")
        member_estimate = self.client.get("/household/estimator")
        self.assertIn(b"30.00 kWh", member_estimate.data)
        self.assertIn(f"₱{30 * rate:.2f}".encode(), member_estimate.data)
        self.assertIn(b"appliance usage projected over 30 days", member_estimate.data)

    def test_household_readings_are_scoped_and_usage_is_calculated(self):
        self.login()
        with app_module.app.app_context():
            db = app_module.get_db(app_module.app.config["DATABASE"])
            household_id = db.execute(
                "SELECT household_id FROM users WHERE username='household01'"
            ).fetchone()["household_id"]
            db.execute("DELETE FROM readings WHERE household_id=?", (household_id,))
            db.commit()
        first = self.client.post(
            "/api/readings",
            json={
                "household_id": household_id,
                "meter_reading": 1000,
                "reading_date": "2098-01-01",
            },
        )
        self.assertEqual(first.status_code, 201)
        second = self.client.post(
            "/api/readings",
            json={
                "household_id": household_id,
                "meter_reading": 1050,
                "reading_date": "2098-02-01",
            },
        )
        self.assertEqual(second.status_code, 201)
        self.assertEqual(first.json["household_id"], second.json["household_id"])
        self.assertEqual(second.json["kwh_used"], 50)

        with app_module.app.app_context():
            db = app_module.get_db(app_module.app.config["DATABASE"])
            own_household_id = db.execute(
                "SELECT household_id FROM users WHERE username='household01'"
            ).fetchone()["household_id"]
            other_reading_id = db.execute(
                "SELECT id FROM readings WHERE household_id=2 ORDER BY id LIMIT 1"
            ).fetchone()["id"]
        self.assertEqual(first.json["household_id"], own_household_id)
        self.assertEqual(second.json["household_id"], own_household_id)
        denied = self.client.get(f"/api/readings/{other_reading_id}")
        self.assertEqual(denied.status_code, 404)

    def test_homeowner_can_edit_and_delete_own_readings(self):
        self.login()
        with app_module.app.app_context():
            db = app_module.get_db(app_module.app.config["DATABASE"])
            own_household_id = db.execute(
                "SELECT household_id FROM users WHERE username='household01'"
            ).fetchone()["household_id"]
            other_household_id = db.execute(
                "SELECT household_id FROM users WHERE username='household02'"
            ).fetchone()["household_id"]
            db.execute("DELETE FROM readings WHERE household_id=?", (own_household_id,))
            db.execute(
                """
                INSERT INTO readings(household_id, meter_reading, kwh_used, reading_date)
                VALUES (?, 500, 0, '2099-01-01')
                """,
                (other_household_id,),
            )
            other_reading_id = db.execute("SELECT last_insert_rowid()").fetchone()[0]
            db.commit()

        first = self.client.post(
            "/api/readings",
            json={"meter_reading": 1000, "reading_date": "2099-01-01"},
        )
        second = self.client.post(
            "/api/readings",
            json={"meter_reading": 1050, "reading_date": "2099-02-01"},
        )
        third = self.client.post(
            "/api/readings",
            json={"meter_reading": 1080, "reading_date": "2099-03-01"},
        )
        self.assertEqual((first.status_code, second.status_code, third.status_code), (201, 201, 201))
        self.assertEqual(second.json["kwh_used"], 50)
        self.assertEqual(third.json["kwh_used"], 30)

        updated = self.client.put(
            f"/api/readings/{first.json['id']}",
            json={
                "meter_reading": 1020,
                "reading_date": "2099-01-01",
                "notes": "Corrected meter value",
            },
        )
        self.assertEqual(updated.status_code, 200)
        recalculated = self.client.get(f"/api/readings/{second.json['id']}")
        self.assertEqual(recalculated.json["kwh_used"], 30)
        self.assertEqual(updated.json["notes"], "Corrected meter value")

        self.assertEqual(self.client.put(f"/api/readings/{other_reading_id}", json={}).status_code, 404)
        self.assertEqual(self.client.delete(f"/api/readings/{other_reading_id}").status_code, 404)
        self.assertEqual(self.client.delete(f"/api/readings/{first.json['id']}").status_code, 204)
        remaining = self.client.get(f"/api/readings/{second.json['id']}")
        self.assertEqual(remaining.json["kwh_used"], 1050)
        recalculated_after_delete = self.client.get(f"/api/readings/{third.json['id']}")
        self.assertEqual(recalculated_after_delete.json["kwh_used"], 30)

    def test_household_suggestions_only_show_active_tips_and_settings_update(self):
        self.login()
        with app_module.app.app_context():
            db = app_module.get_db(app_module.app.config["DATABASE"])
            db.execute(
                "INSERT INTO saving_suggestions(title, description, is_active) VALUES ('Switch off lights', 'Turn off unused lights.', 1)"
            )
            db.execute(
                "INSERT INTO saving_suggestions(title, description, is_active) VALUES ('Hidden tip', 'Inactive tip.', 0)"
            )
            db.commit()
        suggestions = self.client.get("/household/suggestions")
        self.assertIn(b"Switch off lights", suggestions.data)
        self.assertNotIn(b"Hidden tip", suggestions.data)

        updated = self.client.post(
            "/household/settings",
            data={
                "name": "Household Member",
                "username": "family01",
                "household_name": "Family Home",
                "address": "123 Test Street",
                "city": "Urdaneta City",
                "password": "",
            },
        )
        self.assertEqual(updated.status_code, 302)
        with app_module.app.app_context():
            db = app_module.get_db(app_module.app.config["DATABASE"])
            profile = db.execute(
                """
                SELECT u.username, h.name AS household_name, h.address, h.city
                FROM users u JOIN households h ON h.id=u.household_id
                WHERE u.username='family01'
                """
            ).fetchone()
        self.assertEqual(
            (profile["username"], profile["household_name"], profile["address"], profile["city"]),
            ("family01", "Family Home", "123 Test Street", "Urdaneta City"),
        )

    def test_household_member_is_read_only_and_household_scoped(self):
        with app_module.app.app_context():
            db = app_module.get_db(app_module.app.config["DATABASE"])
            db.execute(
                """
                INSERT INTO users(name, username, password_hash, role, household_id)
                VALUES ('Member One', 'member01', ?, 'household_member', 1)
                """,
                (app_module.generate_password_hash("member123"),),
            )
            db.execute(
                """
                INSERT INTO household_appliances(household_id, name, wattage, hours_per_day)
                VALUES (1, 'Shared fan', 75, 4)
                """
            )
            appliance_id = db.execute("SELECT last_insert_rowid()").fetchone()[0]
            db.execute(
                """
                INSERT INTO saving_suggestions(title, description, is_active)
                VALUES ('Unplug idle devices', 'Disconnect chargers when they are not in use.', 1)
                """
            )
            reading_id = db.execute(
                "SELECT id FROM readings WHERE household_id=1 ORDER BY id LIMIT 1"
            ).fetchone()["id"]
            db.commit()

        self.login("member01", "member123")
        dashboard = self.client.get("/")
        self.assertEqual(dashboard.status_code, 200)
        navigation = dashboard.data.split(b"<nav", 1)[1].split(b"</nav>", 1)[0]
        expected_menu = (
            "Dashboard",
            "View Appliances",
            "View Meter Readings",
            "View Estimated Bill",
            "Monthly Trends",
            "Saving Suggestions",
            "Profile &amp; Settings",
            "Processing Pipeline",
            "System Architecture",
            "Before &amp; After",
        )
        self.assertEqual(navigation.count(b"<a "), len(expected_menu))
        for label in expected_menu:
            self.assertIn(label.encode(), navigation)
        self.assertNotIn(b"Household Member Management", navigation)
        self.assertNotIn(b"Appliance Management", navigation)
        self.assertIn(b"Today's usage", dashboard.data)
        self.assertIn(b"Estimated bill", dashboard.data)

        pages = {
            "/": "Dashboard",
            "/household/appliances": "View Appliances",
            "/readings": "View Meter Readings",
            "/household/estimator": "View Estimated Bill",
            "/household/trends": "Monthly Trends",
            "/household/suggestions": "Saving Suggestions",
            "/household/settings": "Profile &amp; Settings",
        }
        for path, heading in pages.items():
            with self.subTest(path=path):
                page = self.client.get(path)
                self.assertEqual(page.status_code, 200)
                self.assertIn(f"<h1>{heading}</h1>".encode(), page.data)

        appliances = self.client.get("/household/appliances")
        self.assertEqual(appliances.status_code, 200)
        self.assertNotIn(b"Add an appliance", appliances.data)
        self.assertIn(b"Shared fan", appliances.data)
        self.assertIn(b"75.00 W", appliances.data)
        self.assertIn(b"4.00", appliances.data)
        self.assertEqual(
            self.client.post(
                "/household/appliances",
                data={"action": "delete", "id": str(appliance_id)},
            ).status_code,
            302,
        )
        with app_module.app.app_context():
            db = app_module.get_db(app_module.app.config["DATABASE"])
            self.assertIsNotNone(
                db.execute(
                    "SELECT id FROM household_appliances WHERE id=?",
                    (appliance_id,),
                ).fetchone()
            )
        member_reading_page = self.client.get("/readings")
        self.assertIn(b'data-can-edit="false"', member_reading_page.data)
        readings = self.client.get("/api/readings")
        bills = self.client.get("/api/bills")
        self.assertTrue(all(item["household_id"] == 1 for item in readings.json))
        self.assertTrue(all(item["household_id"] == 1 for item in bills.json))
        self.assertEqual(
            self.client.post(
                "/api/readings",
                json={"meter_reading": 1400, "reading_date": "2099-01-01"},
            ).status_code,
            403,
        )
        self.assertEqual(self.client.put(f"/api/readings/{reading_id}", json={}).status_code, 403)
        self.assertEqual(self.client.delete(f"/api/readings/{reading_id}").status_code, 403)
        estimate_page = self.client.get("/household/estimator")
        self.assertIn(b"ESTIMATED TOTAL", estimate_page.data)
        self.assertIn(b"Current effective rate", estimate_page.data)
        self.assertEqual(
            self.client.post("/household/estimator", data={"monthly_kwh": "25"}).status_code,
            403,
        )
        self.assertIn(b"Monthly electricity consumption", self.client.get("/household/trends").data)
        self.assertIn(b"Unplug idle devices", self.client.get("/household/suggestions").data)
        self.assertEqual(self.client.get("/household/members").status_code, 403)
        self.assertEqual(self.client.get("/pipeline").status_code, 200)
        self.assertEqual(self.client.get("/architecture").status_code, 200)
        self.assertEqual(self.client.get("/compare").status_code, 200)
        pipeline_page = self.client.get("/pipeline")
        self.assertNotIn(b"run-pipeline", pipeline_page.data)

    def test_legacy_household_user_migrates_to_read_only_member(self):
        with app_module.app.app_context():
            db = app_module.get_db(app_module.app.config["DATABASE"])
            db.execute(
                """
                INSERT INTO users(name, username, password_hash, role, household_id)
                VALUES ('Legacy Household', 'legacyhousehold', ?, 'household', 1)
                """,
                (app_module.generate_password_hash("member123"),),
            )
            foreign_reading_id = db.execute(
                "SELECT id FROM readings WHERE household_id=2 ORDER BY id LIMIT 1"
            ).fetchone()["id"]
            db.commit()

        app_module.init_db(self.temp.name)
        with app_module.app.app_context():
            db = app_module.get_db(app_module.app.config["DATABASE"])
            account = db.execute(
                "SELECT role, household_id FROM users WHERE username='legacyhousehold'"
            ).fetchone()
            homeowner = db.execute(
                "SELECT role FROM users WHERE username='household01'"
            ).fetchone()
        self.assertEqual((account["role"], account["household_id"]), ("household_member", 1))
        self.assertEqual(homeowner["role"], "homeowner")

        self.login("legacyhousehold", "member123")
        readings = self.client.get("/api/readings")
        bills = self.client.get("/api/bills")
        self.assertTrue(all(row["household_id"] == 1 for row in readings.json))
        self.assertTrue(all(row["household_id"] == 1 for row in bills.json))
        self.assertEqual(self.client.get(f"/api/readings/{foreign_reading_id}").status_code, 404)
        self.assertEqual(
            self.client.post(
                "/api/readings",
                json={"meter_reading": 100, "reading_date": "2099-01-01"},
            ).status_code,
            403,
        )
        self.assertEqual(
            self.client.post(
                "/household/appliances",
                data={"action": "add", "name": "Unauthorized", "wattage": "10", "hours_per_day": "2"},
            ).status_code,
            302,
        )
        with app_module.app.app_context():
            db = app_module.get_db(app_module.app.config["DATABASE"])
            self.assertIsNone(
                db.execute(
                    "SELECT id FROM household_appliances WHERE name='Unauthorized'"
                ).fetchone()
            )

    def test_utility_accounts_are_retired_and_provider_registration_redirects(self):
        with app_module.app.app_context():
            db = app_module.get_db(app_module.app.config["DATABASE"])
            db.execute(
                """
                INSERT INTO users(name, username, password_hash, role, household_id)
                VALUES ('Legacy Utility', 'legacyutility', ?, 'utility', 1)
                """,
                (app_module.generate_password_hash("utility123"),),
            )
            db.commit()
        app_module.init_db(self.temp.name)
        with app_module.app.app_context():
            db = app_module.get_db(app_module.app.config["DATABASE"])
            active = db.execute(
                "SELECT is_active FROM users WHERE username='legacyutility'"
            ).fetchone()["is_active"]
        self.assertEqual(active, 0)
        login = self.login("legacyutility", "utility123")
        self.assertIn(b"Utility provider accounts are no longer supported", login.data)
        self.assertEqual(self.client.get("/register-provider").status_code, 302)
        self.assertEqual(self.client.get("/").status_code, 302)

    def test_admin_created_household_member_uses_selected_household(self):
        self.login("admin", "admin123")
        response = self.client.post(
            "/admin/action",
            data={
                "action": "create_user",
                "section": "users",
                "name": "Family Member",
                "username": "familymember",
                "password": "secure123",
                "role": "household_member",
                "household_id": "2",
            },
        )
        self.assertEqual(response.status_code, 302)
        with app_module.app.app_context():
            db = app_module.get_db(app_module.app.config["DATABASE"])
            account = db.execute(
                "SELECT role, household_id FROM users WHERE username='familymember'"
            ).fetchone()
        self.assertEqual((account["role"], account["household_id"]), ("household_member", 2))
        rejected = self.client.post(
            "/admin/action",
            data={
                "action": "create_user",
                "section": "users",
                "name": "Retired Provider",
                "username": "retiredprovider",
                "password": "secure123",
                "role": "utility",
                "provider_name": "Retired Grid",
            },
        )
        self.assertEqual(rejected.status_code, 302)
        with app_module.app.app_context():
            db = app_module.get_db(app_module.app.config["DATABASE"])
            self.assertIsNone(
                db.execute("SELECT id FROM users WHERE username='retiredprovider'").fetchone()
            )

    def test_create_reading_positive(self):
        self.login()
        with app_module.app.app_context():
            db = app_module.get_db(app_module.app.config["DATABASE"])
            household_id = db.execute(
                "SELECT household_id FROM users WHERE username='household01'"
            ).fetchone()["household_id"]
            db.execute("DELETE FROM readings WHERE household_id=?", (household_id,))
            db.commit()
        response = self.client.post(
            "/api/readings",
            json={"meter_reading": 1450.25, "reading_date": "2099-01-01"},
        )
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json["kwh_used"], 1450.25)

    def test_create_reading_negative(self):
        self.login()
        response = self.client.post("/api/readings", json={"meter_reading": -1, "reading_date": "2026-12-04"})
        self.assertEqual(response.status_code, 400)

    def test_reading_log_calculates_cumulative_usage_for_dashboard_and_estimator(self):
        self.login()
        today = date.today()
        reading_dates = [
            (today.replace(day=1) + timedelta(days=offset)).isoformat()
            for offset in range(4)
        ]
        with app_module.app.app_context():
            db = app_module.get_db(app_module.app.config["DATABASE"])
            household_id = db.execute(
                "SELECT household_id FROM users WHERE username='household01'"
            ).fetchone()["household_id"]
            rate = db.execute(
                "SELECT current_rate FROM households WHERE id=?", (household_id,)
            ).fetchone()["current_rate"]
            db.execute("DELETE FROM readings WHERE household_id=?", (household_id,))
            db.commit()

        readings = ((300, 300), (310.38, 10.38), (315.50, 5.12), (322, 6.50))
        for (meter_reading, expected_usage), reading_date in zip(readings, reading_dates):
            response = self.client.post(
                "/api/readings",
                json={"meter_reading": meter_reading, "reading_date": reading_date},
            )
            self.assertEqual(response.status_code, 201)
            self.assertAlmostEqual(response.json["kwh_used"], expected_usage)

        expected_bill = f"₱{322 * rate:.2f}".encode()
        dashboard = self.client.get("/")
        self.assertIn(b"322.00 kWh", dashboard.data)
        self.assertIn(expected_bill, dashboard.data)
        trends = self.client.get("/household/trends")
        self.assertIn(b"322.00 kWh", trends.data)

    def test_reading_log_rejects_meter_values_outside_previous_and_next_readings(self):
        self.login()
        with app_module.app.app_context():
            db = app_module.get_db(app_module.app.config["DATABASE"])
            household_id = db.execute(
                "SELECT household_id FROM users WHERE username='household01'"
            ).fetchone()["household_id"]
            db.execute("DELETE FROM readings WHERE household_id=?", (household_id,))
            db.commit()

        first = self.client.post(
            "/api/readings",
            json={"meter_reading": 100, "reading_date": "2099-01-01"},
        )
        second = self.client.post(
            "/api/readings",
            json={"meter_reading": 200, "reading_date": "2099-01-03"},
        )
        self.assertEqual((first.status_code, second.status_code), (201, 201))

        lower_than_previous = self.client.post(
            "/api/readings",
            json={"meter_reading": 199, "reading_date": "2099-01-04"},
        )
        higher_than_next = self.client.post(
            "/api/readings",
            json={"meter_reading": 201, "reading_date": "2099-01-02"},
        )
        lower_edit = self.client.put(
            f"/api/readings/{second.json['id']}",
            json={"meter_reading": 99, "reading_date": "2099-01-03"},
        )
        self.assertEqual(
            (lower_than_previous.status_code, higher_than_next.status_code, lower_edit.status_code),
            (400, 400, 400),
        )
        self.assertIn("previous reading", lower_than_previous.json["error"])
        self.assertIn("next reading", higher_than_next.json["error"])

    def test_admin_reading_edit_and_delete_recalculate_usage(self):
        self.login("admin", "admin123")
        with app_module.app.app_context():
            db = app_module.get_db(app_module.app.config["DATABASE"])
            household_id = db.execute(
                "SELECT id FROM households ORDER BY id LIMIT 1"
            ).fetchone()["id"]
            db.execute("DELETE FROM readings WHERE household_id=?", (household_id,))
            db.executemany(
                """
                INSERT INTO readings(household_id, meter_reading, kwh_used, reading_date)
                VALUES (?, ?, 0, ?)
                """,
                [
                    (household_id, 0, "2099-01-01"),
                    (household_id, 310.38, "2099-01-02"),
                    (household_id, 315.5, "2099-01-03"),
                ],
            )
            reading_ids = [
                row["id"]
                for row in db.execute(
                    "SELECT id FROM readings WHERE household_id=? ORDER BY reading_date",
                    (household_id,),
                ).fetchall()
            ]
            db.commit()

        updated = self.client.post(
            "/admin/action",
            data={
                "action": "update_reading",
                "section": "readings",
                "id": reading_ids[1],
                "household_id": household_id,
                "meter_reading": 311,
                "reading_date": "2099-01-02",
                "kwh_used": 999,
            },
        )
        self.assertEqual(updated.status_code, 302)
        with app_module.app.app_context():
            db = app_module.get_db(app_module.app.config["DATABASE"])
            usages = [
                row["kwh_used"]
                for row in db.execute(
                    "SELECT kwh_used FROM readings WHERE household_id=? ORDER BY reading_date",
                    (household_id,),
                ).fetchall()
            ]
        self.assertEqual(usages, [0, 311, 4.5])

        deleted = self.client.post(
            "/admin/action",
            data={
                "action": "delete_reading",
                "section": "readings",
                "id": reading_ids[1],
            },
        )
        self.assertEqual(deleted.status_code, 302)
        with app_module.app.app_context():
            db = app_module.get_db(app_module.app.config["DATABASE"])
            usages = [
                row["kwh_used"]
                for row in db.execute(
                    "SELECT kwh_used FROM readings WHERE household_id=? ORDER BY reading_date",
                    (household_id,),
                ).fetchall()
            ]
        self.assertEqual(usages, [0, 315.5])

    def test_init_db_recalculates_existing_reading_usage(self):
        with app_module.app.app_context():
            db = app_module.get_db(app_module.app.config["DATABASE"])
            household_id = db.execute(
                "SELECT household_id FROM users WHERE username='household01'"
            ).fetchone()["household_id"]
            db.execute("DELETE FROM readings WHERE household_id=?", (household_id,))
            db.executemany(
                """
                INSERT INTO readings(household_id, meter_reading, kwh_used, reading_date)
                VALUES (?, ?, 0, ?)
                """,
                [
                    (household_id, 0, "2099-01-01"),
                    (household_id, 310.38, "2099-01-02"),
                ],
            )
            db.commit()

        app_module.init_db(self.temp.name)
        with app_module.app.app_context():
            db = app_module.get_db(app_module.app.config["DATABASE"])
            rows = db.execute(
                "SELECT kwh_used FROM readings WHERE household_id=? ORDER BY reading_date",
                (household_id,),
            ).fetchall()
        self.assertEqual([row["kwh_used"] for row in rows], [0, 310.38])

    def test_missing_reading_fields(self):
        self.login()
        response = self.client.post("/api/readings", json={"meter_reading": 100})
        self.assertEqual(response.status_code, 400)

    def test_delete_reading_not_found(self):
        self.login()
        response = self.client.delete("/api/readings/999999")
        self.assertEqual(response.status_code, 404)

    def test_pipeline_requires_authorization(self):
        self.login("household01")
        response = self.client.post("/api/pipeline/run")
        self.assertEqual(response.status_code, 403)

    def test_admin_management_requires_admin_and_renders_sections(self):
        self.login("household01")
        denied = self.client.get("/admin")
        self.assertEqual(denied.status_code, 403)

        self.client.get("/logout")
        self.login("admin", "admin123")
        response = self.client.get("/admin")
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"User Management", response.data)
        self.assertIn(b"Appliance Management", response.data)
        self.assertIn(b"Electricity Rate Management", response.data)
        self.assertIn(b"Meter Reading Records", response.data)
        self.assertIn(b"Bill Estimates", response.data)
        self.assertIn(b"Monthly Reports", response.data)
        self.assertIn(b"Saving Suggestions", response.data)
        self.assertNotIn(b"System Logs", response.data)
        self.assertNotIn(b"Pipeline Monitoring", response.data)

    def test_admin_menu_items_open_separate_pages(self):
        self.login("admin", "admin123")
        pages = {
            "/admin/users": "User Management",
            "/admin/appliances": "Appliance Management",
            "/admin/rates": "Electricity Rate Management",
            "/admin/readings": "Meter Reading Records",
            "/admin/bills": "Bill Estimates",
            "/admin/reports": "Monthly Reports",
            "/admin/suggestions": "Saving Suggestions",
            "/admin/settings": "Settings",
        }
        for path, heading in pages.items():
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertEqual(response.status_code, 200)
                self.assertIn(f"<h1>{heading}</h1>".encode(), response.data)

    def test_admin_can_manage_appliances_and_saving_suggestions(self):
        self.login("admin", "admin123")
        appliance_response = self.client.post(
            "/admin/action",
            data={
                "action": "create_appliance",
                "section": "appliances",
                "name": "Ceiling fan",
                "wattage": "65",
            },
        )
        self.assertEqual(appliance_response.status_code, 302)
        suggestion_response = self.client.post(
            "/admin/action",
            data={
                "action": "create_suggestion",
                "section": "suggestions",
                "title": "Use a fan",
                "description": "Use a fan instead of air conditioning when practical.",
            },
        )
        self.assertEqual(suggestion_response.status_code, 302)
        appliances = self.client.get("/admin/appliances")
        self.assertIn(b"Ceiling fan", appliances.data)
        suggestions = self.client.get("/admin/suggestions")
        self.assertIn(b"Use a fan", suggestions.data)

    def test_homeowner_registration_creates_a_household_account(self):
        response = self.client.post(
            "/register",
            data={
                "name": "New Homeowner",
                "email": "newhomeowner@example.com",
                "username": "newhomeowner",
                "password": "secure123",
                "household_name": "Cagampan Household",
                "address": "Block 1, Poblacion",
                "city": "Urdaneta City",
            },
        )
        self.assertEqual(response.status_code, 302)
        login = self.login("newhomeowner", "secure123")
        self.assertEqual(login.status_code, 302)
        with app_module.app.app_context():
            db = app_module.get_db(app_module.app.config["DATABASE"])
            account = db.execute(
                """
                SELECT u.role, h.name
                FROM users u JOIN households h ON h.id=u.household_id
                WHERE u.username='newhomeowner'
                """
            ).fetchone()
        self.assertEqual(account["role"], "homeowner")
        self.assertEqual(account["name"], "Cagampan Household")

    def test_admin_can_verify_reading_and_generate_rate_based_bill(self):
        self.login("admin", "admin123")
        with app_module.app.app_context():
            db = app_module.get_db(app_module.app.config["DATABASE"])
            household_id = db.execute("SELECT id FROM households ORDER BY id LIMIT 1").fetchone()["id"]
            db.execute(
                """
                INSERT INTO readings(household_id, meter_reading, kwh_used, reading_date, notes)
                VALUES (?, 1500, 100, '2020-01-15', 'Test consumption')
                """,
                (household_id,),
            )
            reading_id = db.execute("SELECT last_insert_rowid()").fetchone()[0]
            db.commit()
        rate_response = self.client.post(
            "/admin/action",
            data={
                "action": "create_rate",
                "section": "rates",
                "rate_per_kwh": "15",
                "effective_date": "2019-01-01",
                "scope": "global",
            },
        )
        self.assertEqual(rate_response.status_code, 302)
        verified = self.client.post(
            "/admin/action",
            data={
                "action": "verify_reading",
                "section": "readings",
                "id": reading_id,
                "status": "verified",
            },
        )
        self.assertEqual(verified.status_code, 302)
        self.client.post("/admin/action", data={"action": "generate_bills", "section": "bills"})
        with app_module.app.app_context():
            db = app_module.get_db(app_module.app.config["DATABASE"])
            bill = db.execute(
                "SELECT amount, status FROM bills WHERE household_id=? AND billing_month='2020-01'",
                (household_id,),
            ).fetchone()
            self.assertEqual(bill["amount"], 1500)
            self.assertEqual(bill["status"], "unpaid")
            bill_count = db.execute(
                "SELECT COUNT(*) FROM bills WHERE household_id=? AND billing_month='2020-01'",
                (household_id,),
            ).fetchone()[0]
        self.client.post("/admin/action", data={"action": "generate_bills", "section": "bills"})
        with app_module.app.app_context():
            db = app_module.get_db(app_module.app.config["DATABASE"])
            self.assertEqual(
                db.execute(
                    "SELECT COUNT(*) FROM bills WHERE household_id=? AND billing_month='2020-01'",
                    (household_id,),
                ).fetchone()[0],
                bill_count,
            )

    @patch("app.get_weather")
    def test_weather_success_is_mocked(self, mock_weather):
        mock_weather.return_value = {"city": "Urdaneta", "temperature": 29, "rain": 0}
        self.login()
        response = self.client.get("/api/weather")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json["city"], "Urdaneta")

    @patch("app.get_weather")
    def test_weather_failure_is_mocked(self, mock_weather):
        mock_weather.side_effect = Exception("Weather API unavailable")
        self.login()
        response = self.client.get("/api/weather")
        self.assertEqual(response.status_code, 503)
