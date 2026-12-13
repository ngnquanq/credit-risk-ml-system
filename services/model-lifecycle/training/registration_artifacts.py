"""MLflow registration metadata derived from the model's feature contract."""

import numpy as np
import pandas as pd
from pandas.api.types import is_integer_dtype


def registration_signature(frame, categorical):
    """Describe input and output types without recording an applicant example."""
    from mlflow.models import infer_signature

    categorical = set(categorical)
    shape = pd.DataFrame({
        name: ["synthetic"] if name in categorical else [0] if is_integer_dtype(dtype) else [0.0]
        for name, dtype in frame.dtypes.items()
    })
    return infer_signature(shape, np.array([0], dtype=np.int64))
