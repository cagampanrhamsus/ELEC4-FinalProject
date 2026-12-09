from pipeline.base import PipelineStage
from models.usage import ElectricityReading, DataValidationError


class AcquireStage(PipelineStage):
    def __init__(self):
        super().__init__("Acquire")
    def run(self, records):
        return list(records), []


class ValidateStage(PipelineStage):
    def __init__(self):
        super().__init__("Validate")
    def run(self, records):
        clean = []
        errors = []
        for row in records:
            try:
                reading = ElectricityReading(
                    int(row["household_id"]),
                    float(row["meter_reading"]),
                    str(row["reading_date"]),
                    str(row.get("notes", "")),
                )
                reading.validate()
                clean.append(dict(row))
            except (DataValidationError, ValueError, TypeError, KeyError) as exc:
                errors.append(str(exc))
        return clean, errors


class CleanStage(PipelineStage):
    def __init__(self):
        super().__init__("Clean")
    def run(self, records):
        seen = set()
        clean = []
        errors = []
        for row in records:
            key = (row["household_id"], row["reading_date"])
            if key in seen:
                errors.append("duplicate household/date")
                continue
            seen.add(key)
            item = dict(row)
            item["meter_reading"] = round(float(item["meter_reading"]), 2)
            item["notes"] = str(item.get("notes", "")).strip()
            clean.append(item)
        return clean, errors


class ProcessStage(PipelineStage):
    def __init__(self):
        super().__init__("Process")
    def run(self, records):
        output = []
        errors = []
        previous_by_household = {}
        ordered_records = sorted(
            records,
            key=lambda row: (
                int(row["household_id"]),
                str(row["reading_date"]),
                int(row.get("id", 0)),
            ),
        )
        for row in ordered_records:
            item = dict(row)
            try:
                household_id = int(item["household_id"])
                meter = float(item["meter_reading"])
                previous = previous_by_household.get(household_id)
                if previous is not None and meter < previous:
                    errors.append(
                        f"Household {household_id} has a meter reading below its previous reading."
                    )
                    continue
                if previous is None:
                    # A brand-new meter starts at 0, so the first reading of a
                    # household is its usage unless it is an explicit baseline
                    # reading (seed data marks those with a "baseline" note).
                    is_baseline = "baseline" in str(item.get("notes") or "").lower()
                    item["kwh_used"] = 0 if is_baseline else round(meter, 2)
                else:
                    item["kwh_used"] = round(meter - previous, 2)
                rate = item.get("rate_per_kwh")
                if rate is not None:
                    item["estimated_bill"] = round(item["kwh_used"] * float(rate), 2)
                item["high_usage"] = item["kwh_used"] >= 250
                output.append(item)
                previous_by_household[household_id] = meter
            except (TypeError, ValueError) as exc:
                errors.append(str(exc))
        return output, errors


class StoreStage(PipelineStage):
    def __init__(self, database=None):
        super().__init__("Store")
        self.database = database
    def run(self, records):
        records = list(records)
        if self.database is None:
            return records, []

        # Usage is the durable output consumed by dashboards and reports. Bills
        # are deliberately left to the existing verified-reading workflow.
        self.database.executemany(
            "UPDATE readings SET kwh_used = ? WHERE id = ?",
            [(row["kwh_used"], row["id"]) for row in records if row.get("id") is not None],
        )
        return records, []


class ServeStage(PipelineStage):
    def __init__(self):
        super().__init__("Serve")
    def run(self, records):
        return list(records), []
