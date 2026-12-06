# VoltTrack - Household Electricity Usage Tracker

VoltTrack is a Python Flask system for household owners and household members to record electricity meter readings, estimate bills, monitor usage trends, and share household information. Administrators manage system-wide accounts, appliances, rates, records, and saving suggestions.

**Live URL:** add the deployed HTTPS URL here after hosting.

## 2. Problem statement, objectives and intended users

Households often keep meter readings and bills in separate notes, making it difficult to compare monthly usage or verify estimates. VoltTrack provides one searchable record and a clear Philippine-peso bill estimate at the configured electricity rate.

**Objectives:** validate and store readings; calculate kWh usage and estimated bills; provide role-based dashboards; run a documented processing pipeline; integrate live weather; and expose tested REST endpoints.

**Users:** homeowners, household members, and administrators. Utility-provider access has been retired.

## 3. Features

- Role-based authentication and registration
- Admin dashboard for household, account, consumption, and bill totals
- Admin management of homeowner and household-member accounts, appliances, electricity rates, and saving suggestions
- Admin views for meter-reading records, bill estimates, and monthly usage reports
- Household pages for appliance tracking, meter readings, rate-based bill estimates, monthly trends, saving tips, billing history, and profile settings
- Homeowner pages for appliance management, meter reading logs, bill estimates, monthly trends, saving suggestions, household-member management, and profile settings
- Read-only household-member pages for shared appliances, meter readings, estimated bills, monthly trends, saving suggestions, and profile settings
- Monthly bill records and usage/bill estimates
- Live Open-Meteo weather conditions
- Processing pipeline page with stage counts and timing
- Responsive dashboard and architecture/comparison pages

## 4. Tech stack

- Python 3.11+; Flask 3.1.2
- SQLite
- Jinja, HTML, CSS, JavaScript
- requests and python-dotenv
- unittest
- Gunicorn
- Render, Railway, or PythonAnywhere

Installed modules:

```text
Flask==3.1.2
requests==2.32.5
python-dotenv==1.1.1
gunicorn==23.0.0
```

## 5. System architecture

- Architecture page: `/architecture`
- Admin system management: `/admin` (administrator role only)

```mermaid
flowchart LR
  U[Users] -->|HTTPS| F[Flask Frontend]
  F --> B[Flask Routes and Services]
  B -->|SQL| D[(SQLite)]
  B -->|HTTPS| W[Open-Meteo]
```

## 6. Pipeline

```mermaid
flowchart LR
  A[Acquire: SQLite readings] --> V[Validate]
  V -->|valid| C[Clean: trim and duplicate sets]
  V -->|invalid| X[Error log]
  C --> P[Process: kWh and bill]
  P --> S[(Store: SQLite)]
  S --> R[Serve: REST API and dashboard]
```

- **Acquire** imports readings.
- **Validate** rejects missing, negative, or malformed values.
- **Clean** trims notes and removes duplicate household/date pairs.
- **Process** computes usage and an estimated bill.
- **Store** persists or prepares database records.
- **Serve** exposes results to JSON endpoints and UI pages.

## 7. Course topics map

| Topic | File and function |
|---|---|
| Variables, types, arithmetic, input | `models/usage.py`: `Bill.calculate`, `ElectricityReading` |
| Strings, selection, loops | `pipeline/stages.py`: `ValidateStage.run`, `CleanStage.run` |
| Lists, tuples, dictionaries | `pipeline/run.py`: `run_pipeline`; `app.py`: API JSON dictionaries |
| Functions, modules, sets | `pipeline/stages.py`; `CleanStage.run` uses `seen` set |
| Exceptions and file I/O | `models/usage.py`: `DataValidationError`; `db.py`: SQLite file I/O |
| Recursion | `models/usage.py`: `count_reading_nodes`, with `[]` base case |
| Classes and access modifiers | `models/usage.py`: `ElectricityReading`, `_meter_reading`, `__reading_date` |
| Inheritance and polymorphism | `pipeline/base.py`: `PipelineStage`; `pipeline/stages.py`: stage subclasses override `run` |
| Git and GitHub | Repository history, branches, pull requests, and contributors |

## 8. RESTful API

| Method | Path | Description | Request body | Sample response | Role |
|---|---|---|---|---|---|
| GET | `/api/health` | Server health | None | `{"status":"live"}` | Public |
| GET | `/api/readings` | List readings | Query `limit` | JSON array | Admin; homeowner/member household-scoped |
| POST | `/api/readings` | Create reading | `meter_reading`, `reading_date`, `notes` | Reading JSON, `201` | Admin, homeowner; household ownership is enforced |
| GET | `/api/readings/:id` | Get reading | None | Reading JSON | Admin; homeowner/member household-scoped |
| PUT | `/api/readings/:id` | Update reading | `meter_reading`, `reading_date`, `notes` | Reading JSON | Admin; homeowner's household only |
| DELETE | `/api/readings/:id` | Delete reading | None | Empty, `204` | Admin; homeowner's household only |
| GET | `/api/bills` | List bills | None | JSON array | Admin; homeowner/member household-scoped |
| GET | `/api/weather` | Live local weather | None | Weather JSON | All signed-in roles |
| POST | `/api/pipeline/run` | Execute pipeline | None | Stage status JSON | Admin |
| POST | `/api/users` | Create user | `name`, `username`, `password`, `role`, `household_id` | User JSON, `201` | Admin; homeowner/member roles only |

Errors use `{ "error": "description" }`.

## 9. External APIs

| API | Link | Purpose | Key |
|---|---|---|---|
| Open-Meteo | https://open-meteo.com/ | Temperature and rain context for Urdaneta | No |

No payment provider is needed because CS-03 does not collect money.

## 10. Installation and run

```powershell
py -3 -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
pip list
python -m unittest discover -s tests -v
python app.py
```

Open `http://127.0.0.1:5000`.

## 11. Environment variables

| Variable | Purpose |
|---|---|
| `SECRET_KEY` | Flask session signing secret |
| `DATABASE_PATH` | SQLite database path |
| `FLASK_DEBUG` | Set to `1` only in local development |

## 12. Database setup and sample data

The seed command creates sample households, homeowner/admin accounts, readings, bills, and pipeline tables:

```powershell
python -m scripts.seed
```

Main tables:

- households: 20 records
- users: 20 homeowner accounts and one administrator
- readings: at least 120 records
- bills: at least 120 records

Test accounts:

| Username | Password | Role |
|---|---|---|
| homeowner | houseowner123 | Homeowner |
| raven@gmail.com | raven123 | household |

Passwords are stored using Werkzeug password hashes, never plaintext..

## 13. Testing

```powershell
python -m unittest discover -s tests -v
python -m unittest discover -s tests -v 2> docs/test-results.txt
```

Coverage includes pipeline positive/negative/boundary stages, domain classes, authentication, REST status codes, household isolation, member read-only access, retired utility access, validation, and mocked external API success/failure (34 tests).

## 14. Deployment

Recommended platform: Render or PythonAnywhere.

- Build command: `pip install -r requirements.txt`
- Start command: `gunicorn app:app`
- Set `SECRET_KEY` and `DATABASE_PATH=/tmp/usage.db` for a temporary file database, or use a hosted database.

The server seeds automatically when the database has no users.

## 15. AI Slop vs. engineered comparison

The `/compare` page shows a before/after dashboard and feature comparison.

| Area | AI slop | Engineered |
|---|---|---|
| Code structure | Monolithic page | Flask modules and pipeline classes |
| Readability | Placeholder copy | Named routes, classes, and stages |
| Validation | Browser-only | Domain and API validation |
| Error handling | No states | Alerts and JSON errors |
| Security | Hardcoded-ready | Sessions and password hashes |
| Accessibility | Unlabelled controls | Labels and keyboard-visible controls |
| Responsiveness | Desktop-only | Mobile sidebar and grids |
| Performance | No caching strategy | External response fallback and bounded limits |
| Tests | None | 34 unittest cases |
| Documentation | None | README and architecture/pipeline pages |

## 16. AI usage disclosure

AI assistance was used for initial scaffolding and code review. Every generated route, page, test, and security behavior was reviewed and run locally by the project team.

## 17. Contributors

| Name | GitHub username | Role |
|---|---|---|
| Raven Kristian Abarintos | RavenKrisrian | Backend and database |
| Rhamsus Joshua Cagampan | cagampanrhamsus | Frontend, API and deployment |
| John Angelo De Vera | geelo23 | Pipeline, tests, and deployment |
| Joshua A. Taeza| joshuataeza-c| Backend and database |
