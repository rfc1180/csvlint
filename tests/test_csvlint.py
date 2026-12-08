"""Unit and CLI tests for csvlint."""

from __future__ import annotations

import gzip
import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from csvlint.cli import main
from csvlint.core import audit_csv, detect_delimiter, fix_csv


class TestDelimiterDetection(unittest.TestCase):
    def test_detects_common_delimiters(self) -> None:
        self.assertEqual(detect_delimiter("a,b,c\n1,2,3\n"), ",")
        self.assertEqual(detect_delimiter("a;b;c\n1;2;3\n"), ";")
        self.assertEqual(detect_delimiter("a\tb\tc\n1\t2\t3\n"), "\t")
        self.assertEqual(detect_delimiter("a|b|c\n1|2|3\n"), "|")

    def test_quoted_commas_do_not_fool_semicolon_detection(self) -> None:
        sample = 'name;note;amount\n"Doe, Jane";"hello, world";10\n"Smith, Bob";"ok";20\n'
        self.assertEqual(detect_delimiter(sample), ";")

    def test_tsv_extension_default_on_single_column(self) -> None:
        self.assertEqual(detect_delimiter("only_one\nval1\n", "data.tsv"), "\t")


class TestAuditCore(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _write(self, name: str, data: bytes) -> Path:
        path = self.tmp / name
        path.write_bytes(data)
        return path

    def test_clean_csv_schema_inference(self) -> None:
        path = self._write(
            "clean.csv",
            (
                "id,price,active,created,name\n"
                "1,19.99,true,2026-01-10,Alpha\n"
                "2,25,false,2026-01-11,Beta\n"
                "3,9.50,yes,2026-01-12T08:30:00Z,Gamma\n"
            ).encode("utf-8"),
        )
        report = audit_csv(path)
        self.assertEqual(report.rows, 3)
        self.assertEqual(report.columns, 5)
        self.assertEqual(report.delimiter, ",")
        self.assertEqual(report.line_endings, "LF")
        self.assertFalse(report.has_bom)
        self.assertEqual(report.error_count, 0)
        self.assertEqual(report.warning_count, 0)
        types = {c.name: c.inferred_type for c in report.schema}
        self.assertEqual(
            types,
            {"id": "int", "price": "float", "active": "bool", "created": "date", "name": "string"},
        )

    def test_bom_mixed_line_endings_and_empty_column(self) -> None:
        raw = b"\xef\xbb\xbfa;b;notes\r\n1;2;\n3;4;\r\n"
        path = self._write("messy.csv", raw)
        report = audit_csv(path)
        self.assertTrue(report.has_bom)
        self.assertEqual(report.encoding, "utf-8-sig")
        self.assertEqual(report.delimiter, ";")
        self.assertEqual(report.line_endings, "mixed")
        codes = {i.code for i in report.issues}
        self.assertIn("bom", codes)
        self.assertIn("mixed_line_endings", codes)
        self.assertIn("empty_column", codes)
        self.assertEqual(report.error_count, 0)
        self.assertGreaterEqual(report.warning_count, 3)

    def test_header_and_row_errors_with_exact_lines(self) -> None:
        raw = (
            "id,,id,note \n"
            "1,a,2,ok\n"
            "2,b\n"
            "\n"
            "3,c,4,ok,extra\n"
            "4,d,5,trailing \n"
        ).encode("utf-8")
        path = self._write("errors.csv", raw)
        report = audit_csv(path)
        self.assertEqual(report.ragged_rows, 2)
        self.assertEqual(report.empty_rows, 1)
        by_code = {}
        for issue in report.issues:
            by_code.setdefault(issue.code, []).append(issue)
        self.assertIn("blank_header", by_code)
        self.assertIn("duplicate_header", by_code)
        self.assertEqual([i.line for i in by_code["ragged_row"]], [3, 5])
        self.assertEqual([i.line for i in by_code["empty_row"]], [4])
        self.assertEqual([i.line for i in by_code["trailing_whitespace"]], [1, 6])

    def test_type_drift_detection(self) -> None:
        rows = ["id,qty"]
        for i in range(1, 20):
            rows.append(f"{i},{i * 10}")
        rows.append("20,N/A")
        rows.append("21,unknown")
        path = self._write("drift.csv", ("\n".join(rows) + "\n").encode("utf-8"))
        report = audit_csv(path)
        qty = next(c for c in report.schema if c.name == "qty")
        self.assertEqual(qty.inferred_type, "int")
        self.assertEqual(qty.drift_count, 2)
        drifts = [i for i in report.issues if i.code == "type_drift"]
        self.assertEqual([d.line for d in drifts], [21, 22])

    def test_multiline_quoted_field_line_numbers(self) -> None:
        raw = 'id,bio\n1,"line one\nline two"\n2,only,extra\n'.encode("utf-8")
        path = self._write("quoted.csv", raw)
        report = audit_csv(path)
        ragged = [i for i in report.issues if i.code == "ragged_row"]
        self.assertEqual(len(ragged), 1)
        self.assertEqual(ragged[0].line, 4)

    def test_gzip_input(self) -> None:
        path = self.tmp / "data.csv.gz"
        with gzip.open(path, "wb") as gz:
            gz.write(b"a,b\n1,x\n2,y\n")
        report = audit_csv(path)
        self.assertEqual(report.rows, 2)
        self.assertEqual(report.columns, 2)
        self.assertEqual(report.error_count, 0)

    def test_empty_file_error(self) -> None:
        path = self._write("empty.csv", b"")
        report = audit_csv(path)
        self.assertEqual(report.error_count, 1)
        self.assertEqual(report.issues[0].code, "empty_file")

    def test_max_issues_truncation(self) -> None:
        lines = ["a,b"] + ["1,2,3" for _ in range(10)]
        path = self._write("many.csv", ("\n".join(lines) + "\n").encode("utf-8"))
        report = audit_csv(path, max_issues=3)
        self.assertEqual(len(report.issues), 3)
        self.assertEqual(report.error_count, 10)
        self.assertEqual(report.truncated_issues, 7)


class TestFixAndCLI(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_fix_normalizes_and_passes_strict_audit(self) -> None:
        src = self.tmp / "dirty.csv"
        dst = self.tmp / "clean.csv"
        src.write_bytes(b"\xef\xbb\xbfid ; name \r\n1 ; Alice \r\n\r\n2 ; Bob \n  ;  \r\n")

        res = fix_csv(src, dst, delimiter=",", strip=True)
        self.assertTrue(res.bom_stripped)
        self.assertEqual(res.rows_written, 3)
        self.assertEqual(res.empty_rows_dropped, 2)
        self.assertEqual(dst.read_bytes(), b"id,name\n1,Alice\n2,Bob\n")

        out = io.StringIO()
        with redirect_stdout(out):
            code = main([str(dst), "--strict"])
        self.assertEqual(code, 0)
        self.assertIn("Result: OK", out.getvalue())

    def test_cli_exit_codes_and_json_output(self) -> None:
        warn_file = self.tmp / "warn.csv"
        warn_file.write_bytes(b"\xef\xbb\xbfa,b\n1,2\n")

        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main([str(warn_file)]), 0)

        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main([str(warn_file), "--strict"]), 2)

        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main([str(warn_file), "--json"]), 0)
        payload = json.loads(buf.getvalue())
        self.assertTrue(payload["has_bom"])
        self.assertEqual(payload["warning_count"], 1)

        err_file = self.tmp / "err.csv"
        err_file.write_bytes(b"a,b\n1\n")
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main([str(err_file), "--strict"]), 1)

    def test_cli_stdin_audit_and_fix(self) -> None:
        raw = b"id|val\r\n1| 10 \r\n\r\n2| 20 \r\n"
        fake_stdin = mock.Mock()
        fake_stdin.buffer = io.BytesIO(raw)
        out = io.StringIO()
        with mock.patch("sys.stdin", fake_stdin), redirect_stdout(out):
            code = main(["-", "--json"])
        self.assertEqual(code, 0)
        data = json.loads(out.getvalue())
        self.assertEqual(data["delimiter"], "|")
        self.assertEqual(data["rows"], 2)
        self.assertEqual(data["empty_rows"], 1)

        fake_stdin.buffer = io.BytesIO(raw)
        fixed_out = io.StringIO()
        fixed_err = io.StringIO()
        with mock.patch("sys.stdin", fake_stdin), redirect_stdout(fixed_out), redirect_stderr(fixed_err):
            code = main(["fix", "-", "--delimiter", ",", "--strip"])
        self.assertEqual(code, 0)
        self.assertEqual(fixed_out.getvalue(), "id,val\n1,10\n2,20\n")
        self.assertIn("Fixed <stdin> -> <stdout>", fixed_err.getvalue())

    def test_cli_missing_file_returns_1(self) -> None:
        err = io.StringIO()
        with redirect_stderr(err):
            code = main([str(self.tmp / "missing.csv")])
        self.assertEqual(code, 1)
        self.assertIn("csvlint:", err.getvalue())


if __name__ == "__main__":
    unittest.main()
