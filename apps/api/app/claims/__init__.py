"""Claim extraction: the model proposes, code accepts only exactly quoted claims."""

from .extract import EXTRACTION_LIMITATIONS, extract_claims

__all__ = ["EXTRACTION_LIMITATIONS", "extract_claims"]
