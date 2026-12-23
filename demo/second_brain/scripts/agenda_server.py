"""A small invented agenda as an MCP server, so the demo can show how Ombria works with connectors.

Ombria starts this file when the demo is opened with ``demo/run.sh``. The events are invented. Some are counted from today,
so they are always coming up; two have the dates of the notes in ``CONTEXT.md``. The notes and the agenda disagree on
purpose in two places, so that comparing them has something to find: the car insurance has another day here, and
Judith Hargrove's birthday is missing. What is added or deleted is kept only while the server runs: nothing is written
to disk.
"""

import re
from dataclasses import dataclass
from datetime import date, timedelta

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations

# The window of ``list_events`` when no end date is given, in days.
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
    """The events of the demo, in memory."""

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


# One agenda for the life of the server.
AGENDA = Agenda(date.today())
server = FastMCP("demo-agenda")


@server.tool(annotations=ToolAnnotations(readOnlyHint=True))
def list_events(start: str = "", end: str = "") -> str:
    """List the events of the agenda between two days (YYYY-MM-DD). Without dates: the next 45 days."""
    return AGENDA.list_events(start, end)


@server.tool()
def add_event(title: str, day: str, time: str = "", place: str = "") -> str:
    """Add an event to the agenda: a title, a day (YYYY-MM-DD), and optionally a time (HH:MM) and a place."""
    return AGENDA.add_event(title, day, time, place)


@server.tool()
def delete_event(event_id: str) -> str:
    """Delete one event of the agenda, by the id that list_events shows."""
    return AGENDA.delete_event(event_id)


if __name__ == "__main__":
    server.run()
