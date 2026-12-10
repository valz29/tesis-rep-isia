import hashlib

from ..domain.analysis import Analyzer
from ..domain.storage import Actor, EvaluationGateway, ObjectStore, StorageFailure

FINISHED = ("completed", "not_gradable")


class EvaluationAnalysis:
    """Analyzes the stored originals and records the answer. Safe to retry."""

    def __init__(self, gateway: EvaluationGateway, store: ObjectStore,
                 analyzer: Analyzer | None, max_image_bytes: int):
        self.gateway, self.store, self.analyzer = gateway, store, analyzer
        self.max_image_bytes = max_image_bytes

    def analyze(self, actor: Actor, evaluation_id: str) -> str:
        if actor.role != "professional":
            raise StorageFailure(403, "Solo el profesional responsable puede solicitar el análisis")
        record = self.gateway.evaluation(actor, evaluation_id)
        if record.status in FINISHED:
            return record.status
        if not record.patient_active:
            raise StorageFailure(409, "El paciente está desactivado; se conserva su historial")
        if self.analyzer is None:
            raise StorageFailure(503, "El análisis no está configurado")
        images = sorted(record.images, key=lambda image: image.position)
        if record.status != "pending_analysis" or [i.position for i in images] != [1, 2, 3]:
            raise StorageFailure(409, "Las imágenes todavía están pendientes de carga")
        contents = []
        for image in images:
            if (not image.uploaded or image.provider != "cloudflare_r2"
                    or image.bucket != self.store.bucket
                    or image.key != image.object_key(record.id)):
                raise StorageFailure(409, "La referencia de almacenamiento no es válida")
            content = self.store.read(image.key, self.max_image_bytes)
            if (content is None or len(content) != image.byte_size
                    or hashlib.sha256(content).hexdigest() != image.sha256):
                raise StorageFailure(409, "La imagen no coincide con su registro")
            contents.append(content)
        # A failure here leaves the evaluation pending: no result is ever invented.
        analysis = self.analyzer.analyze(record.id, record.eye, contents)
        self.gateway.record_analysis(actor, record.id, analysis)
        return "not_gradable" if analysis.grade is None else "completed"
