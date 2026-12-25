"""Sum the planned expenses by month and draw them as a chart. The table is structure only: run it with data set to true.

It shows a tool of the model that stays in the sandbox: no internet, and what it prints from a structure-only file is
shown to you and never to the model. Run by Ombria, it also saves a bar chart in the folder ``OMBRIA_OUTPUT``, which
the app shows under the answer.
"""

import argparse
import csv
import os
import sys
from collections import defaultdict
from pathlib import Path
from xml.sax.saxutils import escape

# The planned expenses of the second brain.
TABLE = Path(__file__).resolve().parent.parent / "2_Management" / "planned_expenses.csv"

# The sizes of the chart, in pixels.
WIDTH = 560
ROW = 34
LABEL = 90
VALUE = 90


def totals(rows: list[dict[str, str]], year: str = "") -> dict[str, float]:
    """
    Sum the amounts of each month.

    :param rows: the rows of the table, with ``Month`` as ``YYYY-MM`` and ``Amount``
    :param year: only the months of this year; empty means all of them
    :return: the total of each month, in order
    """
    # add the rows of the same month together, then order by month
    found: dict[str, float] = defaultdict(float)
    for row in rows:
        if row["Month"].startswith(year):
            found[row["Month"]] += float(row["Amount"])
    return dict(sorted(found.items()))


def chart(months: dict[str, float]) -> str:
    """
    Draw one horizontal bar per month.

    :param months: the total of each month
    :return: the chart as SVG text
    """
    # the longest bar fills the room between the month and its value
    top = max(months.values(), default=0) or 1
    height = ROW * len(months) + 16
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{WIDTH}" height="{height}" '
        + 'font-family="sans-serif" font-size="13">',
        f'<rect width="{WIDTH}" height="{height}" fill="#ffffff"/>',
    ]
    for number, (month, amount) in enumerate(months.items()):
        line = 8 + number * ROW
        length = max(0.0, amount / top * (WIDTH - LABEL - VALUE))
        parts.append(f'<text x="8" y="{line + 19}" fill="#333333">{escape(month)}</text>')
        parts.append(f'<rect x="{LABEL}" y="{line + 5}" width="{length:.0f}" height="20" fill="#2f6fb0"/>')
        parts.append(f'<text x="{LABEL + length + 8:.0f}" y="{line + 19}" fill="#333333">{amount:.2f}</text>')
    return "".join(parts) + "</svg>\n"


def main() -> int:
    """
    Print the total of each month and save the chart.

    :return: 0, or 1 when the table cannot be opened
    """
    # one option only, so every run of the tool is safe
    parser = argparse.ArgumentParser(description="Planned expenses by month, with a chart.")
    parser.add_argument("--year", default="", help="only this year, YYYY")
    args = parser.parse_args()

    # without the data flag the sandbox keeps the structure-only table closed
    try:
        with TABLE.open(newline="", encoding="utf-8") as stream:
            months = totals(list(csv.DictReader(stream)), args.year)
    except OSError:
        print(f"error: {TABLE.name} cannot be opened; in Ombria, run this tool with data set to true", file=sys.stderr)
        return 1

    # the numbers for the terminal and for the box under the answer
    for month, amount in months.items():
        print(f"{month}  {amount:10.2f}")
    print(f"total    {sum(months.values()):10.2f}")

    # the picture only exists when Ombria runs the script
    folder = os.environ.get("OMBRIA_OUTPUT")
    if folder and months:
        (Path(folder) / "planned_expenses.svg").write_text(chart(months), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
