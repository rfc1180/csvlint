"""Streaming CSV/TSV auditing, type inference, and normalization."""

from __future__ import annotations

import csv
import gzip
import io
import re
import sys
from collections import Counter
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import BinaryIO, Iterator, TextIO

UTF8_BOM = b"\xef\xbb\xbf"
SAMPLE_BYTES = 65_536
CANDIDATE_DELIMITERS = (",", ";", "\t", "|")

_INT_RE = re.compile(r"^[+-]?\d+$")
_FLOAT_RE = re.compile(r"^[+-]?(?:\d+\.\d*|\.\d+|\d+(?:[eE][+-]?\d+))(?:[eE][+-]?\d+)?$")
_DATE_RE = re.compile(
    r"^\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2})?)?$"
)
_BOOL_VALUES = frozenset({"true", "false", "yes", "no"})


@dataclass(slots=True)
class Issue:
    severity: str
    code: str
    message: str
    line: int | None = None
    column: str | None = None

    def to_dict(self) -> dict[str, object]:
        return {k: v for k, v in asdict(self).items() if v is not None}


@dataclass(slots=True)
class ColumnProfile:
    name: str
    inferred_type: str
    non_empty: int
    empty: int
    drift_count: int = 0


@dataclass(slots=True)
class AuditReport:
    source: str
    rows: int
    columns: int
    delimiter: str
    encoding: str
    has_bom: bool
    line_endings: str
    empty_rows: int
    ragged_rows: int
    schema: list[ColumnProfile]
    issues: list[Issue]
    error_count: int
    warning_count: int
    truncated_issues: int = 0

    def to_dict(self) -> dict[str, object]:
        data = asdict(self)
        data["schema"] = [
            {"name": c.name, "type": c.inferred_type, "non_empty": c.non_empty, "empty": c.empty, "drift_count": c.drift_count}
            for c in self.schema
        ]
        data["issues"] = [i.to_dict() for i in self.issues]
        return data


@dataclass(slots=True)
class FixResult:
    source: str
    output: str
    rows_written: int
    empty_rows_dropped: int
    bom_stripped: bool
    in_delimiter: str
    out_delimiter: str


@dataclass(slots=True)
class _ColumnTracker:
    name: str
    empty: int = 0
    counts: Counter[str] = field(default_factory=Counter)
    samples: dict[str, list[tuple[int, str]]] = field(default_factory=dict)

    def observe(self, value: str, line: int, sample_limit: int) -> None:
        text = value.strip()
        if not text:
            self.empty += 1
            return
        kind = classify_value(text)
        self.counts[kind] += 1
        bucket = self.samples.setdefault(kind, [])
        if len(bucket) < sample_limit:
            bucket.append((line, text))


class _PrefixedBinaryIO(io.RawIOBase):
    """Binary stream prepending already-read sample bytes before the remaining stream."""

    def __init__(self, prefix: bytes, stream: BinaryIO) -> None:
        self._prefix = memoryview(prefix)
        self._pos = 0
        self._stream = stream

    def readable(self) -> bool:
        return True

    def readinto(self, b: bytearray | memoryview) -> int:
        if self._pos < len(self._prefix):
            n = min(len(b), len(self._prefix) - self._pos)
            b[:n] = self._prefix[self._pos : self._pos + n]
            self._pos += n
            return n
        chunk = self._stream.read(len(b))
        if not chunk:
            return 0
        b[: len(chunk)] = chunk
        return len(chunk)


class _LineTracker:
    """Line iterator counting physical lines and CRLF/LF endings in a single pass."""

    def __init__(self, stream: TextIO) -> None:
        self._stream = stream
        self.lines_seen = 0
        self.crlf = 0
        self.lf = 0

    def __iter__(self) -> Iterator[str]:
        return self

    def __next__(self) -> str:
        line = self._stream.readline()
        if not line:
            raise StopIteration
        self.lines_seen += 1
        if line.endswith("\r\n"):
            self.crlf += 1
        elif line.endswith("\n"):
            self.lf += 1
        return line

    @property
    def line_endings(self) -> str:
        if self.crlf and self.lf:
            return "mixed"
        if self.crlf:
            return "CRLF"
        return "LF" if self.lf else "none"


def classify_value(value: str) -> str:
    """Classify a stripped, non-empty cell value into a primitive type."""
    if _INT_RE.match(value):
        return "int"
    if _FLOAT_RE.match(value):
        return "float"
    if value.lower() in _BOOL_VALUES:
        return "bool"
    if _DATE_RE.match(value):
        return "date"
    return "string"


def detect_delimiter(sample_text: str, filename: str = "") -> str:
    """Auto-detect delimiter among comma, semicolon, tab, and pipe."""
    raw_lines = sample_text.splitlines()
    if len(raw_lines) > 1 and not sample_text.endswith(("\n", "\r")):
        raw_lines = raw_lines[:-1]
    lines = [ln for ln in raw_lines if ln.strip()][:25]
    is_tsv = filename.lower().endswith((".tsv", ".tsv.gz"))
    best_delim = "\t" if is_tsv else ","
    if not lines:
        return best_delim

    best_score: tuple[float, int, int, int] = (0.0, 0, 0, 0)
    for delim in CANDIDATE_DELIMITERS:
        try:
            widths = [len(row) for row in csv.reader(lines, delimiter=delim)]
        except csv.Error:
            continue
        multi = [w for w in widths if w > 1]
        if not multi:
            continue
        mode_width, mode_hits = Counter(multi).most_common(1)[0]
        score = (mode_hits / len(widths), len(multi), mode_width, int(delim == "\t" and is_tsv))
        if score > best_score:
            best_score, best_delim = score, delim
    return best_delim


@contextmanager
def _open_binary_source(source: str | Path) -> Iterator[BinaryIO]:
    src = str(source)
    if src == "-":
        yield sys.stdin.buffer
        return
    path = Path(src)
    if path.name.lower().endswith(".gz"):
        with gzip.open(path, "rb") as fh:
            yield fh  # type: ignore[misc]
    else:
        with path.open("rb") as fh:
            yield fh


@contextmanager
def _open_text_output(output: str | Path) -> Iterator[TextIO]:
    dst = str(output)
    if dst == "-":
        yield sys.stdout
        return
    path = Path(dst)
    if path.name.lower().endswith(".gz"):
        with gzip.open(path, "wt", encoding="utf-8", newline="") as fh:
            yield fh
    else:
        with path.open("w", encoding="utf-8", newline="") as fh:
            yield fh


def _infer_column_type(tracker: _ColumnTracker) -> tuple[str, list[tuple[int, str]], int]:
    """Return (inferred_type, drift_samples, drift_count) for a column."""
    total = sum(tracker.counts.values())
    if total == 0:
        return "empty", [], 0

    c = tracker.counts
    numeric_n = c["int"] + c["float"]
    candidates = [
        ("int", {"int"}, c["int"]),
        ("float", {"int", "float"}, numeric_n if c["float"] else 0),
        ("bool", {"bool"}, c["bool"]),
        ("date", {"date"}, c["date"]),
    ]
    for kind, allowed, hits in candidates:
        if hits == total:
            return kind, [], 0
    if total >= 5:
        for kind, allowed, hits in candidates:
            if hits / total >= 0.85:
                drift_count = sum(n for k, n in c.items() if k not in allowed)
                samples = sorted(
                    (item for k, items in tracker.samples.items() if k not in allowed for item in items),
                    key=lambda x: x[0],
                )
                return kind, samples, drift_count
    return "string", [], 0


def audit_csv(source: str | Path, *, delimiter: str | None = None, max_issues: int = 50) -> AuditReport:
    """Stream-audit a CSV/TSV file (or stdin '-') and return an AuditReport."""
    src_label = "<stdin>" if str(source) == "-" else str(source)
    issues: list[Issue] = []
    error_count = warning_count = truncated = 0

    def record(severity: str, code: str, message: str, *, line: int | None = None, column: str | None = None) -> None:
        nonlocal error_count, warning_count, truncated
        if severity == "error":
            error_count += 1
        else:
            warning_count += 1
        if len(issues) < max_issues:
            issues.append(Issue(severity, code, message, line=line, column=column))
        else:
            truncated += 1

    with _open_binary_source(source) as raw:
        sample = raw.read(SAMPLE_BYTES)
        has_bom = sample.startswith(UTF8_BOM)
        if has_bom:
            sample = sample[len(UTF8_BOM) :]
            record("warning", "bom", "UTF-8 BOM detected at start of file", line=1)

        delim = delimiter if delimiter is not None else detect_delimiter(sample.decode("utf-8", errors="replace"), str(source))
        text_stream = io.TextIOWrapper(io.BufferedReader(_PrefixedBinaryIO(sample, raw)), encoding="utf-8", errors="replace", newline="")
        line_tracker = _LineTracker(text_stream)
        reader = csv.reader(line_tracker, delimiter=delim)

        try:
            header = next(reader)
        except StopIteration:
            record("error", "empty_file", "file is empty (no header row)")
            return AuditReport(
                src_label, 0, 0, delim, "utf-8-sig" if has_bom else "utf-8",
                has_bom, line_tracker.line_endings, 0, 0, [], issues, error_count, warning_count, truncated,
            )

        expected_cols = len(header)
        seen_headers: dict[str, int] = {}
        trackers: list[_ColumnTracker] = []
        sample_limit = max(max_issues, 20)

        for idx, raw_name in enumerate(header):
            col_label = raw_name.strip() or f"<col {idx + 1}>"
            if raw_name != raw_name.rstrip(" \t"):
                record("warning", "trailing_whitespace", f"header '{col_label}' has trailing whitespace", line=1, column=col_label)
            clean_name = raw_name.strip()
            if not clean_name:
                record("error", "blank_header", f"blank header at column {idx + 1}", line=1, column=col_label)
            elif clean_name in seen_headers:
                record("error", "duplicate_header", f"duplicate header '{clean_name}' (first seen at column {seen_headers[clean_name]})", line=1, column=clean_name)
            else:
                seen_headers[clean_name] = idx + 1
            trackers.append(_ColumnTracker(name=col_label))

        data_rows = empty_rows = ragged_rows = 0
        while True:
            row_line = line_tracker.lines_seen + 1
            try:
                row = next(reader)
            except StopIteration:
                break
            if not row or all(not cell or cell.isspace() for cell in row):
                empty_rows += 1
                record("warning", "empty_row", "completely empty row", line=row_line)
                continue
            data_rows += 1
            if len(row) != expected_cols:
                ragged_rows += 1
                record("error", "ragged_row", f"expected {expected_cols} columns, got {len(row)}", line=row_line)
            for idx, cell in enumerate(row):
                col_name = trackers[idx].name if idx < expected_cols else f"<col {idx + 1}>"
                if cell != cell.rstrip(" \t"):
                    record("warning", "trailing_whitespace", f"trailing whitespace in column '{col_name}'", line=row_line, column=col_name)
                if idx < expected_cols:
                    trackers[idx].observe(cell, row_line, sample_limit)

        line_endings = line_tracker.line_endings
        if line_endings == "mixed":
            record("warning", "mixed_line_endings", f"mixed line endings ({line_tracker.crlf} CRLF, {line_tracker.lf} LF)")

        schema: list[ColumnProfile] = []
        for col in trackers:
            non_empty = sum(col.counts.values())
            inferred, drift_samples, drift_count = _infer_column_type(col)
            schema.append(ColumnProfile(col.name, inferred, non_empty, col.empty, drift_count))
            if non_empty == 0 and data_rows > 0:
                record("warning", "empty_column", f"column '{col.name}' is completely empty", column=col.name)
            for drift_line, drift_val in drift_samples:
                record("warning", "type_drift", f"value '{drift_val}' does not match inferred {inferred} column '{col.name}'", line=drift_line, column=col.name)

    return AuditReport(
        src_label, data_rows, expected_cols, delim, "utf-8-sig" if has_bom else "utf-8",
        has_bom, line_endings, empty_rows, ragged_rows, schema, issues, error_count, warning_count, truncated,
    )


def fix_csv(
    source: str | Path,
    output: str | Path,
    *,
    delimiter: str = ",",
    strip: bool = False,
    in_delimiter: str | None = None,
) -> FixResult:
    """Normalize BOM, line endings (LF), delimiter, whitespace, and empty rows."""
    rows_written = empty_dropped = 0
    with _open_binary_source(source) as raw:
        sample = raw.read(SAMPLE_BYTES)
        bom_stripped = sample.startswith(UTF8_BOM)
        if bom_stripped:
            sample = sample[len(UTF8_BOM) :]
        detected_in = in_delimiter if in_delimiter is not None else detect_delimiter(sample.decode("utf-8", errors="replace"), str(source))
        text_in = io.TextIOWrapper(io.BufferedReader(_PrefixedBinaryIO(sample, raw)), encoding="utf-8", errors="replace", newline="")
        reader = csv.reader(text_in, delimiter=detected_in)
        with _open_text_output(output) as text_out:
            writer = csv.writer(text_out, delimiter=delimiter, lineterminator="\n")
            for row in reader:
                if not row or all(not cell or cell.isspace() for cell in row):
                    empty_dropped += 1
                    continue
                writer.writerow([cell.strip() for cell in row] if strip else row)
                rows_written += 1

    return FixResult(
        "<stdin>" if str(source) == "-" else str(source),
        "<stdout>" if str(output) == "-" else str(output),
        rows_written, empty_dropped, bom_stripped, detected_in, delimiter,
    )
