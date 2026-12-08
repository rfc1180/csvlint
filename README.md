# csvlint

[![CI](https://github.com/rfc1180/csvlint/actions/workflows/ci.yml/badge.svg)](https://github.com/rfc1180/csvlint/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

Fast, zero-dependency streaming CSV/TSV auditor and normalizer (Python 3.10+ stdlib only).

```text
$ csvlint orders.csv
File:      orders.csv
Shape:     120 rows x 4 columns
Format:    utf-8-sig | delimiter ';' (semicolon) | mixed

Schema:
  Column   Type    Non-Empty    Empty  Drift
  -------  ------  ---------  -------  -----
  id       int           120        0      0
  email    string        120        0      0
  qty      int           119        0      1
  created  date          119        0      0

Issues (1 errors, 3 warnings):
  [WARN] L1     bom: UTF-8 BOM detected at start of file
  [ERR ] L42    ragged_row: expected 4 columns, got 2
  [WARN] file   mixed_line_endings: mixed line endings (118 CRLF, 3 LF)
  [WARN] L87    type_drift: value 'N/A' does not match inferred int column 'qty'

Result: FAIL (1 error(s), 3 warning(s))
```

## Install

```bash
# Try instantly without installing (requires uv)
uvx --from git+https://github.com/rfc1180/csvlint.git csvlint --help

# Or install permanently
pip install git+https://github.com/rfc1180/csvlint.git
```

## Features

- **Streaming, constant-memory pass** over `.csv`, `.tsv`, `.csv.gz`, and stdin (`-`).
- **Auto-detection** of UTF-8 BOM, delimiter (`,`, `;`, `\t`, `|`), and line endings (`CRLF`, `LF`, `mixed`).
- **Structural checks**: ragged rows, blank or duplicate headers, empty rows/columns, trailing whitespace.
- **Schema & type-drift inference**: infers `int`, `float`, `bool`, `date`, `string`, and flags stray values with exact line numbers.
- **One-pass normalizer (`csvlint fix`)**: strips BOM, converts line endings to `LF`, normalizes delimiter, trims optional whitespace, and drops empty rows.

## Usage

### Audit a file or stream

```bash
csvlint data.csv
csvlint data.tsv.gz --strict
csvlint data.csv --delimiter ';' --json --max-issues 100
cat data.csv | csvlint -
```

### Normalize a file

```bash
csvlint fix messy.csv -o clean.csv --delimiter , --strip
cat messy.csv | csvlint fix - --strip > clean.csv
```

## Exit Codes

| Code | Meaning |
| --- | --- |
| `0` | Clean (no errors; warnings allowed unless `--strict`) |
| `1` | One or more errors found (or file I/O failure) |
| `2` | Warnings found in `--strict` mode (with 0 errors) |

## Related

- [csvsql](https://github.com/rfc1180/csvsql) — query CSV, TSV & JSONL files directly with SQLite SQL
- [jsonlkit](https://github.com/rfc1180/jsonlkit) — streaming CLI to inspect, filter, sample & validate JSONL files

## License

MIT
