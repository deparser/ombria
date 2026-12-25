"""Read and change a small invented agenda: list, add or delete events.

It is an ordinary script, and shows how a script becomes a tool of the model in Ombria. The events are invented. Some are
counted from today, so they are always coming up; two have the dates of the notes in ``CONTEXT.md``. The notes and the
agenda disagree on purpose in two places, so that comparing them has something to find: the car insurance has another day
here, and Judith Hargrove's birthday is missing. The first change writes the agenda to ``agenda.json``, next to the notes.
"""

import argparse
import json
import re
import sys
from dataclasses import asdict, dataclass
from datetime import date, timedelta
from pathlib import Path

# Where the changes are kept: a data file, so the model sees it masked.
STATE = Path(__file__).resolve().parent.parent / "agenda.json"

# The window of ``list`` when no end date is given, in days.
DEFAULT_DAYS = 45

# The shape of a time of day, so a mistaken argument is refused with a clear message.
TIME_FORMAT = re.compile(r"(?:[01]\d|2[0-3]):[0-5]\d")


class AgendaError(ValueError):
    """An argument is not valid. The message says what to fix and holds no data."""


@dataclass
class Event:
    """
    One event of the agenda.

    :ivar event_id: the identifier used to delete it
    :ivar day: the day it happens
    :ivar time: the start time ``HH:MM``, or an empty text for an all-day event
    :ivar title: what it is
    :ivar place: where it is, or an empty text
    """

    event_id: str
    day: date
    time: str
    title: str
    place: str

    def line(self) -> str:
        """
        Write the event as one line of text.

        :return: ``id | day time | title | place``
        """
        # the time and the place are left out when the event has none
        when = f"{self.day.isoformat()} {self.time}".strip()
        return " | ".join(part for part in (self.event_id, when, self.title, self.place) if part)


class Agenda:
    """The events, in memory."""

    def __init__(self, today: date) -> None:
        """
        Create the agenda with its invented events, counted from a day.

        :param today: the day the offsets count from
        :return: nothing
        """
        # a number is a count of days from today, a date is that day; the people and places are invented
        samples: list[tuple[int | date, str, str, str]] = [
            (1, "09:30", "Check-up with Dr. Samuel Okoye", "Lakeview Medical Centre"),
            (2, "19:30", "Yoga with Priya Nair", "Studio Calma"),
            (9, "14:00", "Call with Jonas Berg about the November invoice", ""),
            (date(2027, 1, 9), "20:00", "Dinner with Priya Nair", "Casa Verde, 14 Harbour Street"),
            (date(2027, 2, 1), "", "Car insurance renews", ""),
        ]
        self.today = today
        self.events = [
            Event(f"ev{number}", today + timedelta(days=when) if isinstance(when, int) else when, time, title, place)
            for number, (when, time, title, place) in enumerate(samples, start=1)
        ]
        self._next = len(samples) + 1

    def list_events(self, start: str = "", end: str = "") -> str:
        """
        List the events of a period, one per line, in order.

        :param start: the first day ``YYYY-MM-DD``; empty means today
        :param end: the last day ``YYYY-MM-DD``, included; empty means ``DEFAULT_DAYS`` days after the start
        :return: the lines, or a sentence when there is nothing
        :raises AgendaError: if a date is not valid or the end is before the start
        """
        # read the period, then keep the events inside it
        first = _day(start, "start") if start else self.today
        last = _day(end, "end") if end else first + timedelta(days=DEFAULT_DAYS)
        if last < first:
            raise AgendaError("end is before start")
        found = sorted((event for event in self.events if first <= event.day <= last), key=lambda e: (e.day, e.time))
        return "\n".join(event.line() for event in found) or "no events in this period"

    def add_event(self, title: str, day: str, time: str = "", place: str = "") -> str:
        """
        Add an event.

        :param title: what it is
        :param day: the day ``YYYY-MM-DD``
        :param time: the start time ``HH:MM``, or empty for an all-day event
        :param place: where it is, or empty
        :return: a sentence with the identifier of the new event
        :raises AgendaError: if the title is empty or the day or the time is not valid
        """
        # the same checks for every argument
        if not title.strip():
            raise AgendaError("the title cannot be empty")
        if time and not TIME_FORMAT.fullmatch(time):
            raise AgendaError("time must be HH:MM")
        event = Event(f"ev{self._next}", _day(day, "day"), time, title.strip(), place.strip())
        self._next += 1
        self.events.append(event)
        return f"added {event.line()}"

    def delete_event(self, event_id: str) -> str:
        """
        Delete one event, by its identifier.

        :param event_id: the identifier shown by ``list_events``
        :return: a sentence that says what was deleted
        :raises AgendaError: if there is no such event
        """
        # one event at a time, never by a filter
        for event in self.events:
            if event.event_id == event_id:
                self.events.remove(event)
                return f"deleted {event.line()}"
        raise AgendaError(f"no event with id {event_id}")


def _day(text: str, name: str) -> date:
    """
    Read a day.

    :param text: ``YYYY-MM-DD``
    :param name: the name of the argument, for the message
    :return: the day
    :raises AgendaError: if the text is not a date of the calendar
    """
    # fromisoformat also accepts other shapes in newer versions of Python, so the shape is checked first
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        raise AgendaError(f"{name} must be YYYY-MM-DD")
    try:
        return date.fromisoformat(text)
    except ValueError:
        raise AgendaError(f"{name} is not a real date") from None


def load(path: Path = STATE) -> Agenda:
    """
    Read the agenda, or make the invented one when nothing was changed yet.

    :param path: the file of the changes
    :return: the agenda
    """
    # the next identifier is saved too, so a deleted one is never used again
    agenda = Agenda(date.today())
    if path.is_file():
        saved = json.loads(path.read_text(encoding="utf-8"))
        agenda.events = [Event(**{**item, "day": date.fromisoformat(item["day"])}) for item in saved["events"]]
        agenda._next = saved["next"]
    return agenda


def save(agenda: Agenda, path: Path = STATE) -> None:
    """
    Write the agenda after a change.

    :param agenda: the agenda
    :param path: the file of the changes
    :return: nothing
    """
    # days are written as text
    events = [{**asdict(event), "day": event.day.isoformat()} for event in agenda.events]
    path.write_text(json.dumps({"next": agenda._next, "events": events}, indent=2) + "\n", encoding="utf-8")


def main() -> int:
    """
    Run one command of the agenda.

    :return: 0, or 1 when an argument is not valid
    """
    # one command at a time, each with its own options
    parser = argparse.ArgumentParser(description="A small invented agenda.")
    commands = parser.add_subparsers(dest="command", required=True)
    reading = commands.add_parser("list", help="list the events between two days; without dates, the next 45 days")
    reading.add_argument("--start", default="", help="the first day, YYYY-MM-DD")
    reading.add_argument("--end", default="", help="the last day, YYYY-MM-DD, included")
    adding = commands.add_parser("add", help="add an event")
    adding.add_argument("--title", required=True)
    adding.add_argument("--day", required=True, help="YYYY-MM-DD")
    adding.add_argument("--time", default="", help="HH:MM; without it the event lasts all day")
    adding.add_argument("--place", default="")
    commands.add_parser("delete", help="delete one event").add_argument("id", help="the id that list shows")
    args = parser.parse_args()

    # only a change is written
    agenda = load()
    try:
        if args.command == "list":
            print(agenda.list_events(args.start, args.end))
            return 0
        if args.command == "add":
            print(agenda.add_event(args.title, args.day, args.time, args.place))
        else:
            print(agenda.delete_event(args.id))
    except AgendaError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    save(agenda)
    return 0


if __name__ == "__main__":
    sys.exit(main())
