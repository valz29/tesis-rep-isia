from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class Analysis:
    """Model answer for one eye. `grade` is None when the images are not gradable."""
    grade: int | None
    confidence: float | None
    model_name: str
    model_version: str
    artifact_sha256: str | None = None


class Analyzer(Protocol):
    def analyze(self, evaluation_id: str, eye: str, images: list[bytes]) -> Analysis: ...
