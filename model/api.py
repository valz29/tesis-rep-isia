"""API de inferencia local (linea base). Apoyo al tamizaje, no diagnostico.

Ejecutar desde model/:
    .\\.venv\\Scripts\\python.exe -m uvicorn api:app --port 8000

Sin autenticacion ni base de datos: solo para pruebas de integracion en local.
No usar con datos de pacientes.
"""
from __future__ import annotations

import hashlib
import io
import os
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
from fastapi import FastAPI, File, Form, Header, HTTPException, UploadFile
from PIL import Image

import retinazo
from aggregate import ImageResult, aggregate_eye
from preprocessing import InvalidFundusImage, circular_crop, to_rgb_array

MODEL_PATH = Path(os.environ.get("RETINAZO_MODEL", Path(__file__).parent / "runs/b0_320_e10_seed42/model.onnx"))
MAX_IMAGES = 3
MAX_BYTES = 15 * 1024 * 1024
DISCLAIMER = "Resultado de apoyo al tamizaje. No es un diagnóstico."

session = retinazo.onnx_session(MODEL_PATH, gpu=False)
SIZE = session.get_inputs()[0].shape[2]
MODEL_SHA256 = hashlib.sha256(MODEL_PATH.read_bytes()).hexdigest()
MODEL_VERSION = f"efficientnet_b0-{SIZE}-{MODEL_SHA256[:12]}"

# Idempotencia en memoria: se pierde al reiniciar (falta la base de datos).
operations: dict[str, tuple[str, dict]] = {}

app = FastAPI(title="Retinazo API", version="0.1.0")


def classify(data: bytes) -> ImageResult:
    """Una imagen -> grado. Si no se puede leer o no hay retina, queda como no graduable."""
    try:
        with Image.open(io.BytesIO(data)) as image:
            image.load()
            circular_crop(to_rgb_array(image))  # solo como control de que hay retina
            # La entrada del modelo usa el mismo preprocesamiento con que se entreno.
            x = retinazo.onnx_input(image, SIZE)
    except (InvalidFundusImage, OSError, Image.DecompressionBombError):
        return ImageResult(grade=None, gradable=False)
    scores = session.run(None, {"image": x})[0][0]
    if scores.shape != (5,) or not np.isfinite(scores).all():
        return ImageResult(grade=None, gradable=False)
    return ImageResult(grade=int(scores.argmax()), probs=scores.tolist())


@app.get("/health")
def health() -> dict:
    return {"status": "ok", "modelVersion": MODEL_VERSION}


@app.post("/evaluations")
def evaluate_eye(
    images: list[UploadFile] = File(...),
    eye: str = Form(...),
    idempotency_key: str = Header(..., alias="Idempotency-Key", min_length=8, max_length=100),
) -> dict:
    if eye not in ("OD", "OI"):
        raise HTTPException(422, "eye debe ser OD u OI")
    if not 1 <= len(images) <= MAX_IMAGES:
        raise HTTPException(422, f"Envía entre 1 y {MAX_IMAGES} imágenes")
    payloads = [upload.file.read(MAX_BYTES + 1) for upload in images]
    if any(len(p) > MAX_BYTES for p in payloads):
        raise HTTPException(413, "Imagen demasiado grande")

    fingerprint = eye + "".join(hashlib.sha256(p).hexdigest() for p in payloads)
    if idempotency_key in operations:
        previous, response = operations[idempotency_key]
        if previous != fingerprint:
            raise HTTPException(409, "La clave de idempotencia ya se usó con otros datos")
        return response

    try:
        results = [classify(p) for p in payloads]
    except Exception:
        # Fallo del modelo: no se inventa resultado ni se guarda, para permitir reintentar.
        raise HTTPException(503, "No concluyente: falló el análisis. Vuelve a intentarlo.") from None

    summary = aggregate_eye(results)
    completed = summary.grade is not None
    confidence = None
    if completed:
        confidence = max(r.probs[r.grade] for r in results if r.grade == summary.grade)
    response = {
        "operationId": idempotency_key,
        "status": "completada" if completed else "no_concluyente",
        "eye": eye,
        "result": {
            "gradoICDR": summary.grade,
            "confianza": confidence,  # softmax sin calibrar
            "modelVersion": MODEL_VERSION,
            "referable": summary.referable,
            "urgente": summary.urgent,
        } if completed else None,
        "modelVersion": MODEL_VERSION,
        "artifactSha256": MODEL_SHA256,
        "images": [{k: v for k, v in asdict(r).items() if k != "probs"} for r in results],
        "analyzedAt": datetime.now(timezone.utc).isoformat(),
        "disclaimer": DISCLAIMER,
    }
    operations[idempotency_key] = (fingerprint, response)
    return response
