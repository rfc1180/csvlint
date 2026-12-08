"""Fast, zero-dependency streaming CSV/TSV auditor and normalizer."""

from csvlint.core import (
    AuditReport,
    ColumnProfile,
    FixResult,
    Issue,
    audit_csv,
    detect_delimiter,
    fix_csv,
)

__version__ = "0.1.0"

__all__ = [
    "AuditReport",
    "ColumnProfile",
    "FixResult",
    "Issue",
    "__version__",
    "audit_csv",
    "detect_delimiter",
    "fix_csv",
]
