"""Scoring one application: features, preprocessing, Triton, decision policy, shadow.

The champion decides. If anything needed to score it is missing or fails (no champion routed, bundle
not usable, Triton error or deadline, bad input) the decision is ``decide_unavailable``: manual review,
never approve. The challenger is scored on the same features with its own timeout and only reported in
the event's ``shadow`` field; whatever happens to it, the decision is unchanged.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime, timezone
import time
from typing import Any, Mapping, Optional
import uuid

import pandas as pd
from loguru import logger

from preprocessing import transform

from scoring import metrics
from scoring.bundles import Bundle
from scoring.feature_bins import bin_codes
from scoring.coverage import Coverage, assess_coverage, bureau_segment, bureau_trades
from scoring.explain import Explanation, explanation_from_treeshap
from scoring.features import FeatureDataUnavailable, FeatureSource
from scoring.policy import DecisionPolicy, FEATURE_DATA_UNAVAILABLE
from scoring.registry import ModelRegistry
from scoring.triton import TritonBackend, TritonError, TritonResult

MODEL_UNAVAILABLE = "model_unavailable"


@dataclass(frozen=True)
class Scored:
    probability: float
    explanation: Optional[Explanation]
    latency_ms: float


class ScoringFailure(Exception):
    """A version could not be scored. ``cause`` is a short label used in metrics, logs and the shadow field."""

    def __init__(self, cause: str, detail: str = ""):
        super().__init__(f"{cause}: {detail}" if detail else cause)
        self.cause = cause


def _now() -> str:
    return datetime.now(timezone.utc).replace(tzinfo=None).isoformat() + "Z"


class ScoringEngine:
    def __init__(
        self,
        *,
        settings,
        policy: DecisionPolicy,
        registry: ModelRegistry,
        triton: TritonBackend,
        features: Optional[FeatureSource],
    ):
        self._settings = settings
        self._policy = policy
        self._registry = registry
        self._triton = triton
        self._features = features

    # --- one model version -------------------------------------------------------------------------------

    def _matrix(self, bundle: Bundle, row: Mapping[str, Any]):
        columns = list(bundle.feature_order)
        frame = pd.DataFrame([{c: row.get(c) for c in columns}], columns=columns)
        try:
            return transform(bundle.params, frame)
        except Exception as exc:
            raise ScoringFailure("preprocess_error", str(exc)[:200]) from exc

    async def _score_version(
        self, role: str, bundle: Bundle, row: Mapping[str, Any], timeout_ms: int, model: str | None,
    ) -> Scored:
        matrix = self._matrix(bundle, row)
        started = time.perf_counter()
        want_shap = self._settings.explain_enabled
        model_arg = {"model": model} if model is not None else {}
        try:
            result: TritonResult = await asyncio.to_thread(
                self._triton.infer, bundle.version, matrix, timeout_ms / 1000.0, want_shap, **model_arg
            )
        except TritonError as exc:
            metrics.TRITON_ERRORS.labels(role=role, cause=exc.cause).inc()
            raise ScoringFailure(exc.cause, str(exc)) from exc
        finally:
            metrics.TRITON_LATENCY.labels(role=role).observe(time.perf_counter() - started)
        latency_ms = round((time.perf_counter() - started) * 1000, 3)
        return Scored(result.probability, self._explain(bundle, result), latency_ms)

    def _explain(self, bundle: Bundle, result: TritonResult) -> Optional[Explanation]:
        """Explanations never block a decision: a bad treeshap row means no reason codes."""
        if not self._settings.explain_enabled or result.treeshap is None:
            return None
        n = len(bundle.feature_order)
        row = result.treeshap
        if row.size == 2 * (n + 1):  # one block per class: the positive class is the second
            row = row[n + 1:]
        try:
            explanation = explanation_from_treeshap(
                row,
                bundle.feature_order,
                result.probability,
                bundle.reason_map,
                self._settings.max_reason_codes,
                self._settings.additivity_tolerance,
            )
        except ValueError as exc:
            logger.warning("Explanation skipped", event="scoring.explanation_skipped", model_version=bundle.version, error=str(exc))
            return None
        if not explanation.additive_ok:
            logger.warning(
                "SHAP values do not add up to the model margin; no reason codes given",
                event="scoring.explanation_not_additive",
                model_version=bundle.version,
                margin=explanation.margin,
            )
        return explanation

    # --- shadow ------------------------------------------------------------------------------------------

    async def _shadow(self, row: Mapping[str, Any], routing, bundles) -> Optional[dict]:
        version = routing.challenger
        if not version:
            return None
        bundle = bundles.get(version)
        if bundle is None:
            return {"version": version, "error": "bundle_unavailable"}
        try:
            scored = await self._score_version(
                "shadow", bundle, row, self._settings.shadow_timeout_ms, routing.triton_model("challenger")
            )
            decision = self._policy.decide(scored.probability, scored.explanation.reason_codes if scored.explanation else ())
        except ScoringFailure as exc:
            return {"version": version, "error": exc.cause}
        except Exception as exc:  # shadow must never raise into the decision
            logger.warning("Shadow scoring failed", event="scoring.shadow_failed", model_version=version, error=repr(exc)[:200])
            return {"version": version, "error": "shadow_error"}
        return {
            "version": version,
            "probability": decision.score,
            "band": decision.band.value,
            "reason_codes": list(decision.reason_codes),
            "latency_ms": scored.latency_ms,
        }

    # --- one application ---------------------------------------------------------------------------------

    def _file_fields(self, row: Mapping[str, Any], bundle: Bundle, returning_customer: bool = False) -> tuple[dict, Coverage, Optional[str]]:
        """Coverage and bureau segment of this application, as event fields (codes and counts only)."""
        coverage = assess_coverage(row, bundle.feature_order, returning_customer)
        trades = bureau_trades(row, self._settings.segment_feature)
        segment = bureau_segment(trades, self._settings.thin_file_trades)
        metrics.FEATURE_COVERAGE.observe(coverage.ratio)
        metrics.BUREAU_SEGMENT.labels(segment=segment or "unknown").inc()
        fields: dict = {
            "feature_coverage": coverage.ratio,
            "feature_coverage_all": coverage.ratio_all,
            "missing_groups": list(coverage.missing_groups),
            "bureau_segment": segment,
        }
        if trades is not None:
            fields["bureau_trades"] = trades
        codes = bin_codes(row, bundle.feature_bins)
        if codes is not None:
            fields["feature_bin_codes"] = codes  # decision-time bin per input, for CSI (codes only)
        return fields, coverage, segment

    def _event(self, event_id: Optional[str], sk_id_curr: str, decision, bundle: Optional[Bundle], version: Optional[str],
               explanation: Optional[Explanation], shadow: Optional[dict], file_fields: Optional[dict] = None) -> dict:
        return {
            **(file_fields or {}),
            **(explanation.to_event_fields() if explanation else {}),
            "event_id": event_id or str(uuid.uuid4()),
            "sk_id_curr": sk_id_curr,
            **decision.to_event_fields(),
            **({"probability": decision.score} if decision.score is not None else {}),
            "bands": self._policy.bands,
            "model": self._settings.model_name,
            "model_version": version,
            "feature_set_sha256": bundle.feature_set_sha256 if bundle else None,
            "decided_at": _now(),
            "shadow": shadow,
        }

    def _unavailable(self, event_id, sk_id_curr, reason: str, cause: str, bundle, version, shadow, file_fields=None) -> dict:
        metrics.UNAVAILABLE.labels(cause=cause).inc()
        metrics.REQUESTS.labels(outcome="unavailable").inc()
        logger.warning(
            "No score produced; sent to manual review",
            event="scoring.model_unavailable",
            sk_id_curr=sk_id_curr,
            cause=cause,
            **({"model_version": version} if version else {}),
        )
        return self._event(event_id, sk_id_curr, self._policy.decide_unavailable(reason), bundle, version, None, shadow, file_fields)

    async def decide(self, row: Mapping[str, Any], sk_id_curr: str, event_id: Optional[str] = None,
                     returning_customer: bool = False) -> dict:
        """The decision event for one application whose raw model inputs are already fetched."""
        routing, bundles = self._registry.snapshot()
        champion = routing.champion
        bundle = bundles.get(champion) if champion else None
        shadow_task = asyncio.create_task(self._shadow(row, routing, bundles)) if routing.challenger else None
        try:
            if bundle is None:
                cause = "no_champion" if champion is None else "bundle_unavailable"
                return self._unavailable(event_id, sk_id_curr, MODEL_UNAVAILABLE, cause, None, champion, await _result(shadow_task))
            file_fields, coverage, segment = self._file_fields(row, bundle, returning_customer)
            reason = self._policy.referral_reason(segment, coverage.ratio, returning_customer)
            if reason is not None:
                metrics.FILE_REFERRALS.labels(reason=reason).inc()
                metrics.REQUESTS.labels(outcome="referred").inc()
                logger.info("File rule sent the application to manual review", event="scoring.file_referral",
                            sk_id_curr=sk_id_curr, reason=reason, bureau_segment=segment, feature_coverage=coverage.ratio)
                return self._event(event_id, sk_id_curr, self._policy.decide_unavailable(reason), bundle, champion,
                                   None, await _result(shadow_task), file_fields)
            try:
                scored = await self._score_version(
                    "champion", bundle, row, self._settings.triton_timeout_ms, routing.triton_model("champion")
                )
            except ScoringFailure as exc:
                return self._unavailable(event_id, sk_id_curr, MODEL_UNAVAILABLE, exc.cause, bundle, champion,
                                         await _result(shadow_task), file_fields)
            decision = self._policy.decide(scored.probability, scored.explanation.reason_codes if scored.explanation else ())
            metrics.REQUESTS.labels(outcome="decided").inc()
            event = self._event(event_id, sk_id_curr, decision, bundle, champion, scored.explanation, await _result(shadow_task),
                                file_fields)
            logger.info(
                "Decision made",
                event="scoring.decided",
                sk_id_curr=sk_id_curr,
                model_version=champion,
                band=decision.band.value,
                probability=decision.score,
                triton_ms=scored.latency_ms,
                shadow_version=(event["shadow"] or {}).get("version"),
                shadow_band=(event["shadow"] or {}).get("band"),
                shadow_error=(event["shadow"] or {}).get("error"),
            )
            return event
        finally:
            if shadow_task is not None and not shadow_task.done():
                shadow_task.cancel()

    def _missing(self, row: Mapping[str, Any]) -> None:
        bundle = self._registry.bundle(self._registry.routing.champion)
        if bundle is None:
            return
        for column in bundle.feature_order:
            if row.get(column) is None:
                metrics.FEATURE_MISSING.labels(feature=column).inc()

    def _columns_by_ref(self) -> dict[str, str]:
        refs: dict[str, str] = {}
        for version in self._registry.routing.versions:
            bundle = self._registry.bundle(version)
            if bundle is not None:
                refs.update(bundle.feast_columns)
        return refs

    async def decide_by_id(self, sk_id_curr: str, event_id: Optional[str] = None,
                           returning_customer: bool = False) -> tuple[dict, dict]:
        """Fetch online features, then decide. Returns (event, timings in ms)."""
        timings: dict[str, float] = {}
        columns_by_ref = self._columns_by_ref()
        if not columns_by_ref:  # nothing routed or no usable bundle: no features are needed to say so
            started = time.perf_counter()
            event = await self.decide({}, sk_id_curr, event_id)
            timings["decide_ms"] = round((time.perf_counter() - started) * 1000, 3)
            return event, timings
        started = time.perf_counter()
        try:
            row = await asyncio.to_thread(self._features.fetch, columns_by_ref, sk_id_curr)  # type: ignore[union-attr]
        except FeatureDataUnavailable as exc:
            logger.warning("Feature fetch failed", event="scoring.features_unavailable", sk_id_curr=sk_id_curr, error=str(exc))
            routing = self._registry.routing
            bundle = self._registry.bundle(routing.champion)
            metrics.REQUESTS.labels(outcome="unavailable").inc()
            metrics.UNAVAILABLE.labels(cause="feature_data_unavailable").inc()
            timings["feast_ms"] = round((time.perf_counter() - started) * 1000, 3)
            event = self._event(event_id, sk_id_curr, self._policy.decide_unavailable(FEATURE_DATA_UNAVAILABLE), bundle,
                                routing.champion, None, None)
            return event, timings
        timings["feast_ms"] = round((time.perf_counter() - started) * 1000, 3)
        self._missing(row)
        started = time.perf_counter()
        event = await self.decide(row, sk_id_curr, event_id, returning_customer)
        timings["decide_ms"] = round((time.perf_counter() - started) * 1000, 3)
        return event, timings


async def _result(task: Optional["asyncio.Task[Optional[dict]]"]) -> Optional[dict]:
    if task is None:
        return None
    try:
        return await task
    except asyncio.CancelledError:
        raise
    except Exception:  # _shadow already isolates failures; this is the last guard
        return None
