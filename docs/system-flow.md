# VoltTrack System Flow

This guide follows the current VoltTrack implementation from sign-in through its
main household electricity workflows. It describes the behavior of the code as it
exists today.

## 1. Start the system

1. Open a terminal in the project folder.
2. Activate the virtual environment and start Flask:

   ```powershell
   .venv\Scripts\activate
   python app.py
   ```

3. Open `http://127.0.0.1:5000` in a browser. If the configured port is unavailable,
   set `PORT` to an available port before starting the app.
4. On the first request, VoltTrack initializes the SQLite database and seeds sample
   records if there are no users in the database.

## 2. Sign in or register

### Sign in

1. The user submits a username and password on `/login`.
2. Flask looks up the username in the `users` table.
3. Werkzeug checks the submitted password against the stored password hash.
4. If the credentials match, the user identity and role are saved in the Flask
   session and the browser is redirected to the dashboard.
5. If they do not match, the login page displays an error.

Demo accounts:

| Role | Username | Password |
|---|---|---|
| Household | `household01` | `house123` |
| Utility staff | `utility` | `utility123` |
| Administrator | `admin` | `admin123` |

### Register a household

1. The visitor opens **Create one** from the login page.
2. They submit their name, a username, and a password of at least six characters.
3. The server checks required values and confirms that the username is unused.
4. VoltTrack creates a household and a household-role user. The password is stored
   as a hash.
5. The visitor is sent back to sign in.

## 3. View the dashboard

1. After sign-in, Flask reads the user's role and, for household users, their
   household ID from the database.
2. Household users see readings for their household. Utility staff and
   administrators see the shared readings list.
3. The browser requests `/api/readings` to draw the recent usage chart and
   calculate the displayed estimate from the `kwh_used` values returned.
4. The dashboard separately requests `/api/weather`. The server calls Open-Meteo's
   geocoding and forecast endpoints and returns the local temperature and rain
   values. If the service is unavailable, the page displays an error state.

## 4. Add and manage meter readings

1. The user opens **Readings** and enters a meter reading, reading date, and
   optional notes.
2. The browser sends the values as JSON to `POST /api/readings`.
3. Flask checks that the required fields exist. The `ElectricityReading` model
   checks that the household ID and meter value are valid and that the date uses
   `YYYY-MM-DD`.
4. If validation fails, the API returns an error message with status `400`.
5. If validation succeeds, the reading is inserted in the `readings` table and the
   API returns the saved record with status `201`.
6. The page reloads the readings list. A user can delete a listed reading using
   `DELETE /api/readings/<id>`. The API also supports updating a reading with
   `PUT /api/readings/<id>`.

For household users, a reading submitted from the form is associated with their
household. For utility staff and administrators, the current form uses the first
household when no household ID is supplied.

## 5. View bills

1. The user opens **Bills**.
2. Flask queries the `bills` table.
3. Household users see bills for their household; utility staff and administrators
   see the shared bill list.
4. The page displays the billing month, usage, amount, and payment status.

The current application displays seeded bills; adding a reading does not
automatically create a bill.

## 6. Run the processing pipeline

1. A utility staff member or administrator opens **Pipeline**.
2. They select **Run pipeline**, which sends `POST /api/pipeline/run`.
3. The server reads existing rows from the `readings` table and passes them through
   the stages in order:

   | Stage | Current behavior |
   |---|---|
   | Acquire | Receives the readings loaded from SQLite. |
   | Validate | Rejects rows with invalid or missing values. |
   | Clean | Trims notes and removes duplicate household/date pairs. |
   | Process | Calculates usage from consecutive meter readings and estimates the bill using the effective rate. |
   | Store | Writes calculated usage back to each valid reading in SQLite. |
   | Serve | Returns the processed rows and stage results to the API caller. |

4. The server records the run and each stage's status, record counts, errors, and
   runtime in `pipeline_runs` and `pipeline_stages`.
5. The API returns the stage results and counts, including rejected or duplicate
   rows. The page displays the stage results. Previous runs are listed below the
   visualization.

The Store stage updates `readings.kwh_used`; calculated bill estimates are
returned with the processed rows. Persisted bills are still created separately
from verified readings through the existing bill-generation workflow.

## 7. REST API request flow

1. A browser or API client sends a request to an endpoint under `/api`.
2. For protected endpoints, Flask checks the session and required role.
3. The route validates the request values and performs parameterized SQLite
   queries.
4. The route returns JSON with a success status or a JSON error such as
   `{ "error": "Reading not found" }`.

Key endpoints:

| Method and path | Purpose |
|---|---|
| `GET /api/health` | Check application and database status. |
| `GET /api/readings` | List readings visible to the signed-in user. |
| `POST /api/readings` | Create a validated reading. |
| `GET /api/readings/<id>` | Retrieve one reading. |
| `PUT /api/readings/<id>` | Update a reading. |
| `DELETE /api/readings/<id>` | Delete a reading. |
| `GET /api/bills` | List bills visible to the signed-in user. |
| `GET /api/weather` | Retrieve current weather from Open-Meteo. |
| `POST /api/pipeline/run` | Run the pipeline; utility/admin roles only. |

## 8. Sign out

1. The user selects the sign-out icon in the sidebar.
2. The `/logout` route clears the session.
3. VoltTrack redirects the browser to the login page.
