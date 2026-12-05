import unittest
from pipeline.stages import AcquireStage, ValidateStage, CleanStage, ProcessStage
from pipeline.base import PipelineStage


class TestPipeline(unittest.TestCase):
    def setUp(self):
        self.rows = [{"household_id": 1, "meter_reading": "125.5", "reading_date": "2026-12-01", "notes": " test ", "rate_per_kwh": 10}]

    def test_acquire_positive(self):
        log, out = AcquireStage().execute([])
        self.assertEqual(out, [])
        self.assertEqual(log["status"], "done")

    def test_validate_rejects_negative(self):
        log, out = ValidateStage().execute([{"household_id": 1, "meter_reading": "-2", "reading_date": "2026-12-01"}])
        self.assertEqual(out, [])
        self.assertEqual(log["errors"], 1)

    def test_validate_accepts_boundary(self):
        _, out = ValidateStage().execute([{"household_id": 1, "meter_reading": "0", "reading_date": "2026-12-01"}])
        self.assertEqual(len(out), 1)

    def test_clean_drops_duplicates(self):
        _, out = CleanStage().execute(self.rows + [dict(self.rows[0])])
        self.assertEqual(len(out), 1)

    def test_process_positive_and_boundary(self):
        _, out = ProcessStage().execute(self.rows)
        self.assertEqual(out[0]["kwh_used"], 125.5)
        self.assertEqual(out[0]["estimated_bill"], 1255)
        _, zero = ProcessStage().execute([{"household_id": 1, "meter_reading": "0", "reading_date": "2026-12-01"}])
        self.assertFalse(zero[0]["high_usage"])
        _, baseline = ProcessStage().execute(
            [{"household_id": 1, "meter_reading": "300", "reading_date": "2026-12-01", "notes": "Seed baseline reading"}]
        )
        self.assertEqual(baseline[0]["kwh_used"], 0)

    def test_process_calculates_cumulative_usage_in_date_order(self):
        readings = [
            {"household_id": 1, "meter_reading": "310.38", "reading_date": "2026-12-02", "rate_per_kwh": 10},
            {"household_id": 1, "meter_reading": "300", "reading_date": "2026-12-01", "rate_per_kwh": 10},
            {"household_id": 2, "meter_reading": "50", "reading_date": "2026-12-01", "rate_per_kwh": 20},
        ]
        _, out = ProcessStage().execute(readings)
        self.assertEqual(
            [(row["household_id"], row["kwh_used"], row["estimated_bill"]) for row in out],
            [(1, 300, 3000), (1, 10.38, 103.8), (2, 50, 1000)],
        )

    def test_process_rejects_decreasing_meter_reading(self):
        readings = [
            {"household_id": 1, "meter_reading": 100, "reading_date": "2026-12-01"},
            {"household_id": 1, "meter_reading": 99, "reading_date": "2026-12-02"},
        ]
        log, out = ProcessStage().execute(readings)
        self.assertEqual([row["kwh_used"] for row in out], [100])
        self.assertEqual(log["errors"], 1)

    def test_pipeline_stage_is_abstract_base(self):
        self.assertTrue(issubclass(ValidateStage, PipelineStage))
