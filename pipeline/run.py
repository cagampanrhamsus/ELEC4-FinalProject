import sqlite3
from datetime import datetime
from pipeline.stages import AcquireStage, ValidateStage, CleanStage, ProcessStage, StoreStage, ServeStage


def run_pipeline(database):
    db = sqlite3.connect(database)
    db.row_factory = sqlite3.Row
    rows = [
        dict(row)
        for row in db.execute(
            """
            SELECT r.*, COALESCE(
                (
                    SELECT er.rate_per_kwh
                    FROM electricity_rates er
                    WHERE er.effective_date <= r.reading_date
                      AND (
                          er.household_id = h.id OR
                          (er.household_id IS NULL AND er.utility_provider_id IS NULL)
                      )
                    ORDER BY CASE WHEN er.household_id = h.id THEN 0 ELSE 1 END,
                             er.effective_date DESC, er.id DESC
                    LIMIT 1
                ),
                h.current_rate
            ) AS rate_per_kwh
            FROM readings r
            JOIN households h ON h.id = r.household_id
            ORDER BY r.reading_date, r.id
            """
        )
    ]
    stages = [AcquireStage(), ValidateStage(), CleanStage(), ProcessStage(), StoreStage(), ServeStage()]
    started = datetime.now().isoformat(timespec="seconds")
    run_cursor = db.execute(
        "INSERT INTO pipeline_runs(started_at,finished_at,status,summary) VALUES (?, ?, ?, ?)",
        (started, None, "running", ""),
    )
    run_id = run_cursor.lastrowid
    records = rows
    stage_logs = []
    failed = False
    try:
        for stage in stages:
            log, records = stage.execute(records)
            stage_logs.append(log)
            db.execute(
                "INSERT INTO pipeline_stages(run_id,stage_name,status,records_in,records_out,errors,runtime_ms) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (run_id, log["stage_name"], log["status"], log["records_in"], log["records_out"], log["errors"], log["runtime_ms"]),
            )
        db.execute(
            "UPDATE pipeline_runs SET finished_at=?, status=?, summary=? WHERE id=?",
            (datetime.now().isoformat(timespec="seconds"), "done", f"{len(records)} records served", run_id),
        )
    except Exception:
        failed = True
        db.execute(
            "UPDATE pipeline_runs SET finished_at=?, status=?, summary=? WHERE id=?",
            (datetime.now().isoformat(timespec="seconds"), "failed", "Pipeline exception", run_id),
        )
        raise
    finally:
        db.commit()
        db.close()
    return {"run_id": run_id, "status": "done" if not failed else "failed", "stages": stage_logs, "records_out": len(records)}
