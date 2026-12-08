"""Command-line interface for csvlint."""

from __future__ import annotations

import argparse
import json
import sys
from typing import Sequence

from csvlint import __version__
from csvlint.core import AuditReport, audit_csv, fix_csv

_DELIM_LABELS = {",": "',' (comma)", ";": "';' (semicolon)", "\t": "'\\t' (tab)", "|": "'|' (pipe)"}


def _unescape_delimiter(value: str) -> str:
    if value in (r"\t", "tab"):
        return "\t"
    if len(value) != 1:
        raise argparse.ArgumentTypeError("delimiter must be a single character (or '\\t')")
    return value


def format_report(report: AuditReport) -> str:
    """Render a crisp, human-readable audit summary."""
    delim_label = _DELIM_LABELS.get(report.delimiter, repr(report.delimiter))
    lines = [
        f"File:      {report.source}",
        f"Shape:     {report.rows:,} rows x {report.columns} columns",
        f"Format:    {report.encoding} | delimiter {delim_label} | {report.line_endings}",
    ]
    if report.schema:
        name_w = max(len("Column"), max(len(c.name) for c in report.schema))
        type_w = max(len("Type"), max(len(c.inferred_type) for c in report.schema))
        lines += [
            "",
            "Schema:",
            f"  {'Column':<{name_w}}  {'Type':<{type_w}}  {'Non-Empty':>9}  {'Empty':>7}  {'Drift':>5}",
            f"  {'-' * name_w}  {'-' * type_w}  {'-' * 9}  {'-' * 7}  {'-' * 5}",
        ]
        for col in report.schema:
            lines.append(
                f"  {col.name:<{name_w}}  {col.inferred_type:<{type_w}}  "
                f"{col.non_empty:>9,}  {col.empty:>7,}  {col.drift_count:>5,}"
            )
    if report.issues:
        lines += ["", f"Issues ({report.error_count} errors, {report.warning_count} warnings):"]
        for issue in report.issues:
            tag = "ERR " if issue.severity == "error" else "WARN"
            loc = f"L{issue.line}" if issue.line is not None else "file"
            lines.append(f"  [{tag}] {loc:<6} {issue.code}: {issue.message}")
        if report.truncated_issues:
            lines.append(f"  ... {report.truncated_issues} more issue(s) omitted (use --max-issues)")

    lines.append("")
    if report.error_count == 0 and report.warning_count == 0:
        lines.append("Result: OK (0 errors, 0 warnings)")
    else:
        status = "FAIL" if report.error_count else "WARN"
        lines.append(f"Result: {status} ({report.error_count} error(s), {report.warning_count} warning(s))")
    return "\n".join(lines)


def _build_audit_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="csvlint",
        description="Fast streaming CSV/TSV auditor and normalizer.",
        epilog="Subcommand: csvlint fix <file> -o <output> [--delimiter ,] [--strip]",
    )
    p.add_argument("file", help="Input CSV/TSV/.csv.gz path, or '-' for stdin")
    p.add_argument("-d", "--delimiter", type=_unescape_delimiter, default=None, help="Override auto-detected delimiter")
    p.add_argument("--json", action="store_true", help="Emit machine-readable JSON report")
    p.add_argument("--strict", action="store_true", help="Exit with code 2 if any warnings are found")
    p.add_argument("--max-issues", type=int, default=50, help="Max individual issues to display (default: 50)")
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    return p


def _build_fix_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="csvlint fix",
        description="Normalize BOM, line endings (LF), delimiter, whitespace, and empty rows.",
    )
    p.add_argument("file", help="Input CSV/TSV/.csv.gz path, or '-' for stdin")
    p.add_argument("-o", "--output", default="-", help="Output path (supports .gz), or '-' for stdout")
    p.add_argument("-d", "--delimiter", type=_unescape_delimiter, default=",", help="Output delimiter (default: ',')")
    p.add_argument("--in-delimiter", type=_unescape_delimiter, default=None, help="Override auto-detected input delimiter")
    p.add_argument("--strip", action="store_true", help="Trim leading and trailing whitespace from all cells")
    return p


def main(argv: Sequence[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if args and args[0] == "fix":
        ns = _build_fix_parser().parse_args(args[1:])
        try:
            res = fix_csv(ns.file, ns.output, delimiter=ns.delimiter, strip=ns.strip, in_delimiter=ns.in_delimiter)
        except OSError as exc:
            print(f"csvlint: {exc}", file=sys.stderr)
            return 1
        bom = ", BOM stripped" if res.bom_stripped else ""
        summary = f"Fixed {res.source} -> {res.output} ({res.rows_written:,} rows written, {res.empty_rows_dropped:,} empty dropped{bom})"
        print(summary, file=sys.stderr if ns.output == "-" else sys.stdout)
        return 0

    ns = _build_audit_parser().parse_args(args)
    try:
        report = audit_csv(ns.file, delimiter=ns.delimiter, max_issues=max(0, ns.max_issues))
    except OSError as exc:
        print(f"csvlint: {exc}", file=sys.stderr)
        return 1

    print(json.dumps(report.to_dict(), indent=2) if ns.json else format_report(report))
    if report.error_count > 0:
        return 1
    return 2 if (ns.strict and report.warning_count > 0) else 0
