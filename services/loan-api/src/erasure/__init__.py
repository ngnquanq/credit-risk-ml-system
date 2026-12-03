"""Right to erasure for applicant personal data (ADR-0027)."""

from .service import ErasureError, ErasureResult, erase_applicant

__all__ = ["ErasureError", "ErasureResult", "erase_applicant"]
