# VoltTrack - Household Electricity Usage Tracker

VoltTrack is a Python Flask system for homeowners and household members to manage electricity usage. Homeowners can manage multiple named households, give each household its own members, appliances, and meter readings, and review separate estimates and trends. Household members see only the household they joined. Administrators manage system-wide accounts, rates, records, and saving suggestions.

**Live URL:** add the deployed HTTPS URL here after hosting.

## 2. Problem statement, objectives and intended users

Households often keep meter readings and bills in separate notes, making it difficult to compare monthly usage or verify estimates. VoltTrack provides one searchable record and a clear Philippine-peso bill estimate at the configured electricity rate.

**Objectives:** validate and store household-specific readings; calculate kWh usage and estimated bills; provide role-based dashboards; run a documented processing pipeline; integrate live weather; and expose REST endpoints.

**Users:** homeowners, household members, and administrators. Utility-provider access has been retired.

## 3. Features

- Role-based authentication and registration
- Admin dashboard for household, account, consumption, and bill totals
- Admin management of homeowner and household-member accounts, appliances, electricity rates, and saving suggestions
- Admin views for meter-reading records, bill estimates, and monthly usage reports
- Homeowners can create multiple named households, each with its own joining code and member accounts
- Household membership, appliance inventory, meter readings, bill estimates, and monthly trends are scoped to the selected household
- Homeowner pages include household selectors for appliance management, meter reading logs, bill estimates, and monthly trends
- The homeowner dashboard summarizes usage and estimated bills across managed households, shows recent readings per household, and links directly to each household's workflows
- Household pages for appliance tracking, meter readings, rate-based bill estimates, monthly trends, saving tips, billing history, and profile settings
- Homeowner pages for saving suggestions, household-member management, and profile settings
- Read-only household-member pages for shared appliances, meter readings, estimated bills, monthly trends, saving suggestions, and profile settings
- Homeowners can create member logins directly or share each household's joining code for member registration
- Existing databases are migrated on startup; missing household joining codes are generated for existing records
- Monthly bill records and usage/bill estimates
- Live Open-Meteo weather conditions
- Processing pipeline page with stage counts and timing
- Responsive dashboard, processing pipeline, system architecture, and before/after comparison pages with dashboard screenshots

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
| GET | `/api/readings` | List readings | Query `limit`; homeowners may pass `household_id` | JSON array | Admin; homeowner's managed household; member's assigned household |
| POST | `/api/readings` | Create reading | `meter_reading`, `reading_date`, `notes`; homeowners may pass `household_id` | Reading JSON, `201` | Admin, homeowner; household access is enforced |
| GET | `/api/readings/:id` | Get reading | None | Reading JSON | Admin; homeowner's managed household/member's assigned household |
| PUT | `/api/readings/:id` | Update reading | `meter_reading`, `reading_date`, `notes` | Reading JSON | Admin or homeowner managing the reading's household |
| DELETE | `/api/readings/:id` | Delete reading | None | Empty, `204` | Admin or homeowner managing the reading's household |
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

Open `http://127.0.0.1:5001` when running `python app.py`. For production, use the configured Gunicorn start command.

## 11. Environment variables

| Variable | Purpose |
|---|---|
| `SECRET_KEY` | Flask session signing secret |
| `DATABASE_PATH` | SQLite database path |
| `FLASK_DEBUG` | Set to `1` only in local development |

## 12. Database setup and sample data

The seed command initializes SQLite and, when no users exist, creates sample households, homeowner accounts, readings, bills, and pipeline data:

```powershell
python -m scripts.seed
```

Main seed data created when the database has no users:

| Data | Seeded amount and details |
|---|---|
| Households | 20, named `Household 01` through `Household 20`; each gets a unique joining code |
| Users | 20 homeowners, one assigned to each seeded household; the seed does not create household-member or administrator accounts |
| Login names | `household01` through `household20` |
| Password | `house123` for each seeded homeowner; stored as a Werkzeug password hash |
| Meter readings | 7 per household: one baseline and 6 monthly readings (140 total) |
| Bills | 6 monthly bill records per household (120 total) |
| Household appliances | None are seeded; add them from Appliance Management |

Seed/demo accounts:

| Username | Password | Role | Assigned household |
|---|---|---|---|
| `household01` | `house123` | Homeowner | `Household 01` |
| `household02` | `house123` | Homeowner | `Household 02` |
| `household03`–`household20` | `house123` | Homeowner | Matching numbered household |

The following accounts were present in the local working database on **2026-12-09**. They are not seed accounts, and the local database is excluded from Git, so these accounts will not appear in a fresh clone automatically.

| Name | Username | Role | Assigned household | Password |
|---|---|---|---|---|
| Homeowner | `homeowner` | Homeowner | Homeowner's Household | Existing account password; not recoverable from its stored hash |
| Raven Abarintos | `raven@gmail.com` | Household member | Homeowner's Household | Existing account password; not recoverable from its stored hash |
| John Angelo De Vera | `angelo` | Household member | Homeowner's Household | Existing account password; not recoverable from its stored hash |
| Adrian Manangan | `adrian` | Household member | Adrian's Household | Existing account password; not recoverable from its stored hash |

Use the password set when each local account was created. Password hashes are one-way and are never shown in this README. To create the same named households and member accounts in a fresh database, register a homeowner, then create the additional households and members through **Household Member Management**.

### Multiple-household workflow

1. Open **Household Member Management** and create a household with a distinct name, such as “Raven's household.”
2. Add members in that household's section, or share its unique joining code so members can register through `/join`.
3. Use the household selector on **Appliance Management**, **Meter Reading Log**, **Bill Estimator**, and **Monthly Trends** to configure or review the chosen household.
4. The homeowner dashboard provides an at-a-glance summary and direct links for every managed household. Household members remain limited to their assigned household.

### Database migrations and IDs

Database initialization adds newer household and reading fields to existing SQLite databases and backfills missing household joining codes. The current local database was also rekeyed so every populated table has primary IDs starting at 1 with no gaps. Foreign-key references were updated with the IDs, and each SQLite autoincrement counter was reset to the table's current row count. New rows continue from each table's next available ID. The local database and its backup are excluded from Git; a fresh clone initializes its own database.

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
- Render configuration uses a persistent disk at `/var/data/usage.db`; set `SECRET_KEY` and `DATABASE_PATH` for other environments as needed.

The server seeds automatically when the database has no users.

## 15. AI Slop vs. engineered comparison

The `/compare` page shows the original plain dashboard screenshot beside the engineered VoltTrack dashboard and compares the design and implementation improvements. The image files are `static/images/dashboard-before.png` and `static/images/dashboard-after.png`.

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
| Joshua A. Taeza | joshuataeza-c | Backend and database |
