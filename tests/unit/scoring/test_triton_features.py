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
