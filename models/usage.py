from datetime import date
import math


class DataValidationError(ValueError):
    pass


class ElectricityReading:
    def __init__(self, household_id: int, meter_reading: float, reading_date: str, notes: str = ""):
        self.household_id = household_id
        self._meter_reading = meter_reading
        self.__reading_date = reading_date
        self.notes = notes

    @property
    def meter_reading(self):
        return self._meter_reading

    @property
    def reading_date(self):
        return self.__reading_date

    def validate(self):
        if not isinstance(self.household_id, int) or self.household_id < 1:
            raise DataValidationError("household_id must be a positive integer")
        if not isinstance(self._meter_reading, (int, float)) or isinstance(self._meter_reading, bool):
            raise DataValidationError("meter_reading must be numeric")
        if not math.isfinite(self._meter_reading):
            raise DataValidationError("meter_reading must be finite")
        if self._meter_reading < 0:
            raise DataValidationError("meter_reading cannot be negative")
        try:
            date.fromisoformat(self.__reading_date)
        except ValueError as exc:
            raise DataValidationError("reading_date must use YYYY-MM-DD format") from exc


class Bill:
    def __init__(self, kwh_used: float, rate: float):
        self.kwh_used = kwh_used
        self.rate = rate

    def calculate(self):
        return round(float(self.kwh_used) * float(self.rate), 2)


def count_reading_nodes(readings):
    """Count nested reading groups recursively; [] is the base case."""
    if not readings:
        return 0
    head = readings[0]
    return (1 if not isinstance(head, list) else count_reading_nodes(head)) + count_reading_nodes(readings[1:])
