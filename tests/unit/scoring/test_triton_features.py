"""The Triton client wrapper and Feast helpers, with fakes."""

import numpy as np
import pytest

from scoring.bundles import BundleRejected
from scoring.features import map_values, resolve_columns
from scoring.triton import TritonError, TritonScorer, parse_response


class Response:
    def __init__(self, **outputs):
        self._outputs = outputs

    def as_numpy(self, name):
        return self._outputs.get(name)


class FakeGrpcClient:
    def __init__(self, response=None, error=None):
        self.response, self.error, self.calls = response, error, []

    def infer(self, **kwargs):
        self.calls.append(kwargs)
        if self.error:
            raise self.error
        return self.response


def test_parse_takes_positive_class_probability():
    result = parse_response(Response(output__0=np.array([[0.7, 0.3]], dtype=np.float32),
                                     treeshap_output=np.zeros((1, 4), dtype=np.float32)), True)
    assert result.probability == pytest.approx(0.3)
    assert result.treeshap.shape == (4,)


@pytest.mark.parametrize("bad", [np.array([[np.nan, np.nan]]), np.array([[0.1, 1.5]]), np.array([[0.1, 0.2, 0.7]])])
def test_parse_rejects_bad_probabilities(bad):
    with pytest.raises(TritonError) as err:
        parse_response(Response(output__0=bad), False)
    assert err.value.cause == "bad_response"


def test_scorer_names_version_inputs_and_outputs():
    pytest.importorskip("tritonclient.grpc")
    client = FakeGrpcClient(Response(output__0=np.array([[0.9, 0.1]], dtype=np.float32),
                                     treeshap_output=np.zeros((1, 4), dtype=np.float32)))
    scorer = TritonScorer("triton:8001", "credit_risk", client=client)
    result = scorer.infer("7", np.zeros((1, 3), dtype=np.float32), 0.3, True)
    call = client.calls[0]
    assert call["model_name"] == "credit_risk" and call["model_version"] == "7" and call["client_timeout"] == 0.3
    assert [o.name() for o in call["outputs"]] == ["output__0", "treeshap_output"]
    assert call["inputs"][0].name() == "input__0" and call["inputs"][0].datatype() == "FP32"
    assert result.probability == pytest.approx(0.1)
    scorer.infer("8", np.zeros((1, 2), dtype=np.float32), 0.3, False, model="credit_risk_width_2")
    assert client.calls[1]["model_name"] == "credit_risk_width_2"


def test_scorer_does_not_request_shap_when_not_wanted():
    pytest.importorskip("tritonclient.grpc")
    client = FakeGrpcClient(Response(output__0=np.array([[0.9, 0.1]], dtype=np.float32)))
    TritonScorer("t:8001", "credit_risk", client=client).infer("7", np.zeros((1, 3)), 0.3, False)
    assert [o.name() for o in client.calls[0]["outputs"]] == ["output__0"]


@pytest.mark.parametrize("message, cause", [
    ("[StatusCode.DEADLINE_EXCEEDED] Deadline Exceeded", "timeout"),
    ("[StatusCode.UNAVAILABLE] failed to connect", "triton_error"),
])
def test_scorer_maps_errors(message, cause):
    pytest.importorskip("tritonclient.grpc")
    scorer = TritonScorer("t:8001", "credit_risk", client=FakeGrpcClient(error=RuntimeError(message)))
    with pytest.raises(TritonError) as err:
        scorer.infer("7", np.zeros((1, 3)), 0.3, True)
    assert err.value.cause == cause


AVAILABLE = {"ext_source_1": ("app", "ext_source_1"), "amt_credit": ("app", "amt_credit")}


def test_resolve_columns_maps_feast_references_to_model_columns():
    meta = {"feature_mapping": {"ext_source_1": "EXT_SOURCE_1", "amt_credit": "AMT_CREDIT"}}
    assert resolve_columns(meta, ["EXT_SOURCE_1", "AMT_CREDIT"], AVAILABLE) == {
        "app:ext_source_1": "EXT_SOURCE_1", "app:amt_credit": "AMT_CREDIT"}


def test_resolve_columns_rejects_a_model_the_registry_cannot_feed():
    with pytest.raises(BundleRejected) as err:
        resolve_columns({}, ["EXT_SOURCE_1", "NEW_FEATURE"], AVAILABLE)
    assert err.value.reason == "features_not_in_registry" and "NEW_FEATURE" in err.value.detail


def test_map_values_keeps_strings_and_nulls():
    result = {"ext_source_1": [0.5], "code_x": ["a"], "amt_credit": [None]}
    refs = {"app:ext_source_1": "EXT_SOURCE_1", "app:code_x": "CODE_X", "app:amt_credit": "AMT_CREDIT", "app:gone": "GONE"}
    assert map_values(result, refs) == {"EXT_SOURCE_1": 0.5, "CODE_X": "a", "AMT_CREDIT": None, "GONE": None}


def test_triton_scorer_lazy_init_is_thread_safe_and_close_is_idempotent(monkeypatch):
    import sys
    import threading
    import types

    created = []

    class FakeClient:
        def __init__(self, url):
            self.url = url
            self.closed = 0
            created.append(self)

        def close(self):
            self.closed += 1

    grpc_mod = types.ModuleType("tritonclient.grpc")
    grpc_mod.InferenceServerClient = FakeClient
    pkg = types.ModuleType("tritonclient")
    pkg.grpc = grpc_mod
    monkeypatch.setitem(sys.modules, "tritonclient", pkg)
    monkeypatch.setitem(sys.modules, "tritonclient.grpc", grpc_mod)

    scorer = TritonScorer("triton:8001", "credit_risk")
    barrier = threading.Barrier(8)
    clients = []

    def worker():
        barrier.wait()
        clients.append(scorer._get_client())

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert len(created) == 1
    assert all(c is created[0] for c in clients)

    scorer.close()
    scorer.close()
    assert created[0].closed == 1
    assert scorer._client is None


def test_triton_scorer_infer_with_stubbed_grpc_module(monkeypatch):
    import sys
    import types

    class FakeInferInput:
        def __init__(self, name, shape, datatype):
            self._name, self._shape, self._datatype = name, shape, datatype
            self.data = None

        def name(self):
            return self._name

        def datatype(self):
            return self._datatype

        def set_data_from_numpy(self, arr):
            self.data = arr

    class FakeRequestedOutput:
        def __init__(self, name):
            self._name = name

        def name(self):
            return self._name

    grpc_mod = types.ModuleType("tritonclient.grpc")
    grpc_mod.InferInput = FakeInferInput
    grpc_mod.InferRequestedOutput = FakeRequestedOutput
    pkg = types.ModuleType("tritonclient")
    pkg.grpc = grpc_mod
    monkeypatch.setitem(sys.modules, "tritonclient", pkg)
    monkeypatch.setitem(sys.modules, "tritonclient.grpc", grpc_mod)

    client = FakeGrpcClient(
        Response(
            output__0=np.array([[0.8, 0.2]], dtype=np.float32),
            treeshap_output=np.array([[0.1, -0.05, 0.02, 0.13]], dtype=np.float32),
        )
    )
    scorer = TritonScorer("triton:8001", "credit_risk", client=client)
    result = scorer.infer("7", np.zeros((1, 3), dtype=np.float32), 0.3, True)
    assert result.probability == pytest.approx(0.2)
    assert result.treeshap.shape == (4,)

    timeout_scorer = TritonScorer(
        "triton:8001", "credit_risk", client=FakeGrpcClient(error=RuntimeError("DEADLINE_EXCEEDED"))
    )
    with pytest.raises(TritonError) as err:
        timeout_scorer.infer("7", np.zeros((1, 3), dtype=np.float32), 0.3, False)
    assert err.value.cause == "timeout"

    unavailable_scorer = TritonScorer(
        "triton:8001", "credit_risk", client=FakeGrpcClient(error=RuntimeError("connection refused"))
    )
    with pytest.raises(TritonError) as err2:
        unavailable_scorer.infer("7", np.zeros((1, 3), dtype=np.float32), 0.3, False)
    assert err2.value.cause == "triton_error"
