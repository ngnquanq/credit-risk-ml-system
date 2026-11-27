"""Model-input preprocessing shared by training and serving.

    params = fit(train_frame, spec)          # training, once per model
    matrix = transform(params, raw_frame)    # training and serving, the same code

``params`` is plain JSON. It is stored next to the model (``preprocess.json``), so serving never
re-derives a statistic: it applies the numbers training froze. Depends on numpy and pandas only,
never on scikit-learn, so the scoring service can import it without the training stack.
"""

from preprocessing.core import (
    GROUPS,
    SCHEMA_VERSION,
    fit,
    params_digest,
    transform,
)

__all__ = ["GROUPS", "SCHEMA_VERSION", "fit", "params_digest", "transform"]
