"""Evidence confidence bands and user-visible qualification."""

from typing import Literal

ConfidenceBand = Literal["high", "limited", "unavailable"]
CONFIDENCE: dict[ConfidenceBand, float] = {"high": 1.0, "limited": 0.65, "unavailable": 0.0}
LIMITED_EVIDENCE = "Confidence is limited because the evidence match or extraction is less direct."
CONFLICTING_EVIDENCE = "The attendance evidence conflicts and requires review."
STRUCTURED_CONFLICT = "The structured attendance result requires review because its source records conflict."
DOCUMENT_CONFLICT = "The requested source evidence requires review because its records conflict."
LIMITED_SEARCH = "Confidence is limited because vector search was unavailable. The sources shown were verified by exact lookup."
