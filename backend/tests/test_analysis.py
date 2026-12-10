from dataclasses import replace

from fastapi.testclient import TestClient
import httpx
import pytest

from retinazo_api.application.analysis import EvaluationAnalysis
from retinazo_api.application.images import EvaluationImages
from retinazo_api.domain.analysis import Analysis
from retinazo_api.domain.storage import StorageFailure
from retinazo_api.infrastructure.imaging import PillowInspector
from retinazo_api.infrastructure.model_api import ModelApi
from retinazo_api.main import create_app

from test_images import EVAL, Gateway, Store, picture, upload

HEADERS = {"Authorization": "Bearer synthetic-session"}
ROUTE = f"/v1/evaluations/{EVAL}/analysis"


class RecordingGateway(Gateway):
    def __init__(self, contents):
        super().__init__(contents)
        self.recorded = []

    def record_analysis(self, actor, evaluation_id, analysis):
        self.recorded.append(analysis)
        status = "not_gradable" if analysis.grade is None else "completed"
        self.record = replace(self.record, status=status)


class Model:
    def __init__(self):
        self.calls, self.fail = [], False

    def analyze(self, evaluation_id, eye, images):
        if self.fail:
            raise StorageFailure(503, "Modelo no disponible")
        self.calls.append((evaluation_id, eye, images))
        return Analysis(3, 0.9, "synthetic", "v1")


@pytest.fixture
def setup():
    contents = [picture(i) for i in range(1, 4)]
    gateway, store, model = RecordingGateway(contents), Store(), Model()
    images = EvaluationImages(gateway, store, 1024, PillowInspector())
    analysis = EvaluationAnalysis(gateway, store, model, 1024)
    with TestClient(create_app(images, analysis)) as client:
        yield contents, gateway, store, model, client


def test_stored_originals_are_analyzed_and_recorded_once(setup):
    contents, gateway, _, model, client = setup
    assert upload(client, contents).status_code == 204
    first = client.post(ROUTE, headers=HEADERS)
    assert first.json() == {"status": "completed"}
    assert client.post(ROUTE, headers=HEADERS).json() == {"status": "completed"}
    assert len(model.calls) == 1 and len(gateway.recorded) == 1
    assert model.calls[0] == (EVAL, "right", contents)


def test_model_failure_leaves_evaluation_pending(setup):
    contents, gateway, _, model, client = setup
    assert upload(client, contents).status_code == 204
    model.fail = True
    assert client.post(ROUTE, headers=HEADERS).status_code == 503
    assert gateway.record.status == "pending_analysis" and not gateway.recorded


def test_drafts_tampered_files_and_anonymous_requests_never_reach_the_model(setup):
    contents, gateway, store, model, client = setup
    assert client.post(ROUTE).status_code == 401
    assert client.post(ROUTE, headers=HEADERS).status_code == 409
    assert upload(client, contents).status_code == 204
    store.objects[gateway.record.images[1].key] = b"tampered"
    assert client.post(ROUTE, headers=HEADERS).status_code == 409
    assert not model.calls and not gateway.recorded


def model_api(body, status=200):
    transport = httpx.MockTransport(lambda request: httpx.Response(status, json=body))
    return ModelApi("http://127.0.0.1:8000", httpx.Client(transport=transport))


def answer(grade):
    return {"status": "completada", "modelVersion": "net-320-abc",
            "result": {"gradoICDR": grade, "confianza": 0.5}}


def test_model_answer_is_parsed_with_its_version():
    result = model_api(answer(2)).analyze(EVAL, "left", [b"x"])
    assert (result.grade, result.model_name, result.model_version) == (2, "net-320", "abc")


@pytest.mark.parametrize("body,status", [(answer(5), 200), (answer(None), 200), ({}, 200), (answer(1), 503)])
def test_invalid_model_answers_are_rejected(body, status):
    with pytest.raises(StorageFailure):
        model_api(body, status).analyze(EVAL, "right", [b"x"])
