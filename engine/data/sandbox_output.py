"""Check what comes back from the sandbox. Its output is untrusted, like any user input.

The engine accepts it only if it is a valid Arrow table within the size
limit, and reports clearly which columns were added, removed or renamed.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field

import pyarrow as pa

from engine.data.workspace import SANDBOX_MAX_BYTES


class SandboxOutputError(Exception):
    """The sandbox returned something that is not an acceptable table."""


@dataclass
class ColumnChanges:
    added: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)
    renamed: list[tuple[str, str]] = field(default_factory=list)  # (old, new), detected by position + identical values
    reordered: bool = False

    def to_dict(self) -> dict:
        return asdict(self)

    def summary(self) -> list[str]:
        lines = [f"Renamed column '{a}' to '{b}'." for a, b in self.renamed]
        lines += [f"Added column '{c}'." for c in self.added]
        lines += [f"Removed column '{c}'." for c in self.removed]
        if self.reordered:
            lines.append("Columns are in a different order.")
        return lines


def read_output(data: bytes, max_bytes: int = SANDBOX_MAX_BYTES) -> pa.Table:
    if not isinstance(data, (bytes, bytearray, memoryview)):
        raise SandboxOutputError("The sandbox did not return a table.")
    if len(data) > max_bytes:
        raise SandboxOutputError(
            f"The sandbox returned {len(data) / 1024**2:,.0f} MB, more than the {max_bytes / 1024**2:,.0f} MB limit."
        )
    try:
        table = pa.ipc.open_stream(pa.py_buffer(bytes(data))).read_all()
    except (pa.ArrowInvalid, pa.ArrowException, OSError) as e:
        raise SandboxOutputError(f"The sandbox output is not a valid table: {e}") from e
    if table.num_columns == 0:
        raise SandboxOutputError("The sandbox output has no columns.")
    names = table.column_names
    if len(set(names)) != len(names):
        dupes = sorted({n for n in names if names.count(n) > 1})
        raise SandboxOutputError(f"The sandbox output has duplicate column names: {', '.join(dupes)}.")
    if any(not isinstance(n, str) or not n.strip() for n in names):
        raise SandboxOutputError("The sandbox output has an empty column name.")
    if table.nbytes > max_bytes:
        raise SandboxOutputError(
            f"The sandbox output is {table.nbytes / 1024**2:,.0f} MB in memory, over the {max_bytes / 1024**2:,.0f} MB limit."
        )
    return table


def compare_columns(before: pa.Table, after: pa.Table) -> ColumnChanges:
    old, new = before.column_names, after.column_names
    gone = [c for c in old if c not in new]
    fresh = [c for c in new if c not in old]
    changes = ColumnChanges()
    # A removed and an added column at the same position with identical values is a rename.
    for c in list(gone):
        i = old.index(c)
        if i < len(new) and new[i] in fresh and before.num_rows == after.num_rows:
            if before.column(c).cast(pa.string()).equals(after.column(new[i]).cast(pa.string())):
                changes.renamed.append((c, new[i]))
                gone.remove(c)
                fresh.remove(new[i])
    changes.removed, changes.added = gone, fresh
    kept_old = [c for c in old if c in new]
    kept_new = [c for c in new if c in old]
    changes.reordered = kept_old != kept_new
    return changes
