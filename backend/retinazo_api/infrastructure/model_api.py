import math

import httpx

from ..domain.analysis import Analysis
from ..domain.storage import StorageFailure


class ModelApi:
    """Client for model/api.py, which owns preprocessing and inference."""

    def __init__(self, url: str, client: httpx.Client):
        self.url, self.client = url.rstrip("/"), client

    def analyze(self, evaluation_id: str, eye: str, images: list[bytes]) -> Analysis:
        try:
            response = self.client.post(
                f"{self.url}/evaluations",
                headers={"Idempotency-Key": evaluation_id},
                data={"eye": {"right": "OD", "left": "OI"}[eye]},
                files=[("images", (f"{i}.img", content, "application/octet-stream"))
                       for i, content in enumerate(images, 1)],
                timeout=60,
            )
            response.raise_for_status()
            return self._parse(response.json())
        except (httpx.HTTPError, KeyError, TypeError, ValueError) as exc:
            raise StorageFailure(503, "No se pudo completar el análisis; reintenta") from exc

    @staticmethod
    def _parse(body: dict) -> Analysis:
        name, _, version = body["modelVersion"].rpartition("-")
        if not name or not version:
            raise ValueError("model version")
        artifact = body.get("artifactSha256")
        if body["status"] == "no_concluyente":
            return Analysis(None, None, name, version, artifact)
        if body["status"] != "completada":
            raise ValueError("status")
        grade, confidence = body["result"]["gradoICDR"], body["result"]["confianza"]
        # Only ICDR 0-4 is a valid answer.
        if type(grade) is not int or not 0 <= grade <= 4:
            raise ValueError("grade")
        if confidence is not None and not (math.isfinite(confidence) and 0 <= confidence <= 1):
            raise ValueError("confidence")
        return Analysis(grade, confidence, name, version, artifact)
