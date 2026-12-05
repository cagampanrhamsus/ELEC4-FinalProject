from abc import ABC, abstractmethod
from time import perf_counter


class PipelineStage(ABC):
    def __init__(self, name):
        self.name = name

    @abstractmethod
    def run(self, records):
        raise NotImplementedError

    def execute(self, records):
        started = perf_counter()
        result = self.run(records)
        elapsed = round((perf_counter() - started) * 1000)
        if isinstance(result, tuple):
            records_out, errors = result
        else:
            records_out, errors = result, []
        return {
            "stage_name": self.name,
            "status": "done",
            "records_in": len(records),
            "records_out": len(records_out),
            "errors": len(errors),
            "runtime_ms": elapsed,
        }, records_out
