import unittest
from models.usage import ElectricityReading, Bill, DataValidationError, count_reading_nodes


class TestModels(unittest.TestCase):
    def test_reading_calculates_valid_state(self):
        reading = ElectricityReading(1, 125.5, "2026-12-01")
        reading.validate()
        self.assertEqual(reading.meter_reading, 125.5)

    def test_negative_reading_raises(self):
        reading = ElectricityReading(1, -1, "2026-12-01")
        with self.assertRaises(DataValidationError):
            reading.validate()

    def test_zero_reading_boundary(self):
        reading = ElectricityReading(1, 0, "2026-12-01")
        reading.validate()
        self.assertEqual(reading.meter_reading, 0)

    def test_bill_arithmetic(self):
        self.assertEqual(Bill(100, 12.75).calculate(), 1275.0)

    def test_recursion_base_and_nested(self):
        self.assertEqual(count_reading_nodes([]), 0)
        self.assertEqual(count_reading_nodes([1, [2, 3], 4]), 4)
