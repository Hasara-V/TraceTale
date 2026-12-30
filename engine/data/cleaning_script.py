"""Write the cleaning script that is saved next to a cleaned file.

The script repeats exactly the approved changes, using only the Python
standard library. Every value from the data goes into the script as an
escaped string literal (repr of JSON), so text in the data can never become
code. The script checks each value before changing it and stops if the file
is not the one the changes were made for.
"""

from __future__ import annotations

import json
import re
from datetime import date

TEMPLATE = '''"""TraceTale cleaning script.

Makes exactly the changes approved in TraceTale, and stops with an error if
the file is not the one they were made for. Row 1 is the first data row (the
line after the header). Values stay text, so codes such as "01037" keep their
leading zeros. Needs only Python 3, no extra packages.

Run:  python this_script.py <original file> <output.csv>
"""

import csv
import json
import sys

TABLE = <<TABLE>>
MADE_ON = <<MADE_ON>>
FINDINGS = json.loads(<<FINDINGS>>)
DELIMITER = <<DELIMITER>>
ENCODING = <<ENCODING>>
EXPECTED_ROWS = <<ROWS>>
# Each change: [row, column, value before, value after]. None is an empty cell.
CHANGES = json.loads(<<CHANGES>>)
# Rows identical in every column to an earlier row.
DELETED_ROWS = set(json.loads(<<DELETED>>))


def clean(header, rows):
    if len(rows) != EXPECTED_ROWS:
        raise SystemExit(f"Expected {EXPECTED_ROWS} data rows but found {len(rows)}. Is this the right file?")
    index = {name: i for i, name in enumerate(header)}
    for row, column, before, after in CHANGES:
        cells = rows[row - 1]
        current = cells[index[column]] or None
        if current != before:
            raise SystemExit(f"Row {row}, column {column!r}: expected {before!r} but found {current!r}. "
                             "Is this the right file?")
        cells[index[column]] = "" if after is None else after
    return [cells for n, cells in enumerate(rows, 1) if n not in DELETED_ROWS]


def main(source, output):
    with open(source, newline="", encoding=ENCODING) as f:
        reader = csv.reader(f, delimiter=DELIMITER)
        header = next(reader)
        rows = list(reader)
    with open(output, "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f, lineterminator="\\n")
        writer.writerow(header)
        writer.writerows(clean(header, rows))


if __name__ == "__main__":
    if len(sys.argv) != 3:
        raise SystemExit(__doc__)
    main(sys.argv[1], sys.argv[2])
'''


def make_script(*, table: str, findings: list[str], rows: int, changes: list[list], deleted: list[int],
                delimiter: str = ",", encoding: str = "utf-8") -> str:
    values = {
        "TABLE": repr(table),
        "MADE_ON": repr(date.today().isoformat()),
        "FINDINGS": repr(json.dumps(findings, ensure_ascii=False)),
        "DELIMITER": repr(delimiter),
        "ENCODING": repr(encoding),
        "ROWS": str(int(rows)),
        "CHANGES": repr(json.dumps(changes, ensure_ascii=False)),
        "DELETED": repr(json.dumps([int(r) for r in deleted])),
    }
    # One pass over the template only, so a value that contains "<<...>>" is never replaced again.
    return re.sub(r"<<([A-Z_]+)>>", lambda m: values[m.group(1)], TEMPLATE)
