# Recipes for common connectors

Each recipe says which actions to make, which permission to give the service, and what to keep away from the model.
Start from the skeleton (`ombria --new-connector NAME`, or "New from the safe skeleton…" in the settings), and test each
action before adding the connector.

Two rules hold for all of them:

- **Keys and tokens** live in a file next to the connector whose name Ombria hides from the model: `service.key`, a
  name with `secret` in it, or `.env`. Never in the code, never in an argument, never in an answer.
- **Packages** go in a virtual environment next to the connector (`python3 -m venv scripts/.venv`). Ombria starts the
  connector with it and protects the folder.

## Calendar

**You already have a script or a calendar program.** Use the pattern `wrap_program`:

- `read_day(day)` and `find(text, from, to)`, read-only, returning `HH:MM title` lines;
- `add_event(day, time, title)` and `delete_event(id)`, which ask first; an `id` checked with a strict pattern.

**Google Calendar through its API.** Install `google-api-python-client` and `google-auth-oauthlib` in the virtual
environment. Ask only for `https://www.googleapis.com/auth/calendar.readonly` when the connector only reads, and
`calendar.events` when it must also write. Do the first sign-in yourself, in a terminal, and save the token in a hidden
file such as `google-token.key`. If you can, give the connector a calendar of its own rather than your main one.

**A calendar shared as an address (ICS).** The private address is a secret: keep it in `calendar.key`. Download it
with `urllib`, read it with the `icalendar` package, and return only time and title.

## Mail, read-only

**Your own connector, with the standard library.** `imaplib` reaches any mail account that offers IMAP:

- open the mailbox with `select("INBOX", readonly=True)`, so nothing is marked as read or moved;
- `search_mail(from_day, sender)`, with a date and a sender checked as an address, returning date, sender and subject;
- `read_mail(id)` returning the text part only, cut to a few thousand characters; attachments are only named;
- the password is an app password kept in `mail.key`, never your main password.

**A server made by others.** Several MCP servers for Gmail exist. Before adding one, read its README and check that:

- it can be started with the read-only permission of Gmail (`gmail.readonly`), and start it so;
- it keeps its tokens in its own folder, readable only by you;
- the actions that send, delete, change labels or save attachments to disk are listed in `blocked`.

Add it by hand to `~/.ombria/mcp.json`, with `folders` set to the projects that need it.

## Files from a service

Downloading into the project is a change, so the action asks first:

- `fetch_new()` with no free argument: the connector knows which folder of the service to read;
- it writes only into one fixed folder of the project, such as `inbox/downloads/`, with names it makes itself, never a
  name or a path from the model;
- a limit on the size and the number of files, and an answer that lists what was saved.

Give the folder the level it needs in `.ombria.toml` before the first download: what arrives there is read by the model
at that level.

## Health and sport devices

The data are private: let the model start the sync, never read the values.

- `sync(days)`, which asks first, with `days` from 1 to 30;
- the answer is counts only, such as `activities: 2 added; sleep: 6 days`, never a value;
- the files it writes get level 1 or 2 in `.ombria.toml`.

The library of the device goes in the virtual environment, and its login token in a hidden file.

## A message to yourself

A note to your phone or a message to your own chat is a change, so it asks first:

- `notify(text)`, with a short text on one line;
- the recipient is fixed in the code or in a hidden file, never an argument;
- one message per call, and a limit per hour if the service has none.

## Before you add any of them

- `ombria --connectors`, or the settings, show no "Check" line you have not understood;
- every action that changes something says "asks first";
- you tried each action with "Test" and read what it returns: that is what the model will see, masked.
