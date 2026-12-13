"""Create and identify the Kubeflow development and final evaluation populations."""

import hashlib
from pathlib import Path

import pandas as pd
from sklearn.model_selection import train_test_split

from validation.gate import KFP_TRAINER, VALIDATION_EVIDENCE, INDEPENDENT_HOLDOUT

OUTER_SEED = 42
INNER_SEED = 43


def split_snapshot(path, config, entity_key):
    digest = hashlib.sha256()
    with Path(path).open("rb") as payload:
        for chunk in iter(lambda: payload.read(1 << 20), b""):
            digest.update(chunk)
    source_sha = digest.hexdigest()
    retraining = config.get("retraining_source")
    if retraining is not None and (
        not isinstance(retraining, dict) or retraining.get("snapshot_sha256") != source_sha
    ):
        raise ValueError("fetched training payload SHA256 does not match retraining_source.snapshot_sha256")

    frame = pd.read_csv(path, low_memory=False)
    matching = [column for column in frame if column.casefold() == entity_key.casefold()]
    if matching:
        identities = frame[matching[0]]
        if identities.isna().any() or not identities.is_unique:
            raise ValueError(f"snapshot must have unique, non-null {entity_key} row identities")
        frame.index = pd.Index(identities).rename(None)
    development, holdout = train_test_split(
        frame, test_size=0.2, random_state=OUTER_SEED, stratify=frame["TARGET"]
    )
    return development, holdout, source_sha


def tuning_split(development):
    return train_test_split(
        development, test_size=0.2, random_state=INNER_SEED, stratify=development["TARGET"]
    )


def row_identity(frame):
    """Record the identity of a set without logging applicant identifiers."""
    if not frame.index.is_unique:
        raise ValueError("split row identities must be unique")
    digest = hashlib.sha256()
    for identity in sorted(frame.index.map(str)):
        encoded = identity.encode("utf-8")
        digest.update(len(encoded).to_bytes(8, "big"))
        digest.update(encoded)
    return {"rows": len(frame), "row_ids_sha256": digest.hexdigest()}


def verify_split_lineage(development, holdout, reported):
    if not development.index.intersection(holdout.index).empty:
        raise ValueError("tuning and outer holdout row identities overlap")
    train, validation = tuning_split(development)
    expected = {"train": row_identity(train), "validation": row_identity(validation)}
    if reported != expected:
        raise ValueError("tuning row identities differ from the development split")
    return {
        "trainer": KFP_TRAINER,
        "validation_evidence": INDEPENDENT_HOLDOUT,
        "outer_seed": OUTER_SEED,
        "inner_seed": INNER_SEED,
        "tuning": expected,
        "holdout": row_identity(holdout),
    }


def validation_evidence_tags():
    return {"training.entrypoint": KFP_TRAINER, VALIDATION_EVIDENCE: INDEPENDENT_HOLDOUT}
