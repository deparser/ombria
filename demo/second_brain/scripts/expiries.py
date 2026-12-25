"""List what expires or renews soon: documents, subscriptions and the deadlines of the car.

It is an ordinary script, not a tool: in the app, press F5 to run it in your own terminal, or put a breakpoint and press
⌃F5 to debug it. It prints names and dates only, never a document number or an account.
"""

import argparse
import csv
import sys
from datetime import date, timedelta
from pathlib import Path

# The second brain that holds this script.
ROOT = Path(__file__).resolve().parent.parent

# Each table with a date: the file, the column with the name and the column with the date.
SOURCES = (
    ("2_Management/documents.csv", "Document", "Expires"),
    ("2_Management/subscriptions.csv", "Service", "Renewal"),
    ("2_Management/car/deadlines.csv", "Item", "Due"),
)


def upcoming(root: Path, start: date, days: int) -> list[tuple[date, str]]:
    """
    Find the dates that fall in a period.

    :param root: the second brain
    :param start: the first day
    :param days: how many days after the first one
    :return: the date and the name of each entry, the nearest first
    """
    # the same reading for every table, only the column names change
    found = []
    last = start + timedelta(days=days)
    for file, name, column in SOURCES:
        with (root / file).open(newline="", encoding="utf-8") as stream:
            for row in csv.DictReader(stream):
                when = date.fromisoformat(row[column])
                if start <= when <= last:
                    found.append((when, row[name]))
    return sorted(found)


def main() -> int:
    """
    Print the dates of the next days.

    :return: 0
    """
    # the period can be changed from the command line
    parser = argparse.ArgumentParser(description="What expires or renews soon.")
    parser.add_argument("--days", type=int, default=60, help="how far to look, in days")
    args = parser.parse_args()

    # one line per entry
    found = upcoming(ROOT, date.today(), args.days)
    for when, name in found:
        print(f"{when.isoformat()}  {name}")
    if not found:
        print(f"nothing in the next {args.days} days")
    return 0


if __name__ == "__main__":
    sys.exit(main())
