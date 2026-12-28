from dataclasses import dataclass, field

from .schemas import Usage


@dataclass(slots=True)
class CostTracker:
    model: str
    input_rate: float | None
    output_rate: float | None
    requests: int = 0
    metadata: list[dict] = field(default_factory=list)

    def report(self) -> Usage:
        def total(key: str) -> int | None:
            values = [row.get(key) for row in self.metadata]
            known = [value for value in values if type(value) is int and value >= 0]
            return sum(known) if known else None

        inputs = total("prompt_tokens")
        outputs = total("completion_tokens")
        combined = total("total_tokens")
        cost = None
        if None not in (inputs, outputs, self.input_rate, self.output_rate):
            cost = (inputs * self.input_rate + outputs * self.output_rate) / 1_000_000
        return Usage(model=self.model, requests=self.requests, input_tokens=inputs,
                     requests_with_usage=len(self.metadata),
                     output_tokens=outputs, total_tokens=combined, estimated_cost_usd=cost)
