# Ombria

<img src="src/ombria/app/static/icon.svg" alt="" width="112" align="right">

A coding and data-analysis agent that works with the model provider you choose ([OpenRouter](https://openrouter.ai)
by default, or any OpenAI-compatible API, a local server included) while masking personal data on your computer first.
Names, IBANs, emails, phone numbers, addresses and secrets are looked for and replaced by placeholders before anything
is sent, and restored in the answers. The model never reads a file that is hidden, and it never runs
code itself: scripts run on your computer, in a sandbox.

Finding personal data is statistical: some values can still pass in clear (see
[How good is the masking?](#how-good-is-the-masking) and [Known limits](#known-limits)). Read the
[Disclaimer](#disclaimer) before using it on data that matters.

![A note on the demo, then the same note as the model sees it: names, IBANs and emails become placeholders](screenshots/masking.gif)

- [Videos](#videos)
- [Quick start on the demo](#quick-start-on-the-demo)
- [Providers](#providers)
- [Using the chat](#using-the-chat)
- [Levels: what the model sees](#levels-what-the-model-sees)
- [Examples on the demo](#examples-on-the-demo)
- [Install](#install)
- [Command line](#command-line)
- [Configuration](#configuration)
- [Security](#security)
- [How good is the masking?](#how-good-is-the-masking)
- [Known limits](#known-limits)
- [Disclaimer](#disclaimer)
- [Contributing](#contributing)
- [License](#license)

## Videos

Five short videos, recorded on the demo. Each one opens the file in the repository.

<table>
  <tr>
    <td width="50%"><a href="screenshots/promo-masking.mp4"><img src="screenshots/promo-masking.jpg" alt="Video: masking"></a><br><b>Masking.</b> A note in clear, then as the model reads it.</td>
    <td width="50%"><a href="screenshots/promo-structure.mp4"><img src="screenshots/promo-structure.jpg" alt="Video: structure only"></a><br><b>Structure only.</b> A table with its values, then the card the model gets.</td>
  </tr>
  <tr>
    <td><a href="screenshots/promo-ask.mp4"><img src="screenshots/promo-ask.jpg" alt="Video: local code"></a><br><b>Local code.</b> A question, a script you allow, a result only you see.</td>
    <td><a href="screenshots/promo-edge.mp4"><img src="screenshots/promo-edge.jpg" alt="Video: the edge"></a><br><b>The edge.</b> What stayed here and what the model received, message by message.</td>
  </tr>
  <tr>
    <td><a href="screenshots/promo-levels.mp4"><img src="screenshots/promo-levels.jpg" alt="Video: data levels"></a><br><b>Data levels.</b> One file at levels 1, 2, 4 and 3.</td>
    <td></td>
  </tr>
</table>

## Quick start on the demo

The repository contains a demo second brain with invented people and data: money, documents, projects, health and
leisure as Markdown and CSV files. You need macOS (Linux and Windows are not supported), Python 3.12 or later,
[uv](https://docs.astral.sh/uv/) and a key of a model provider. To try the app on it:

```sh
git clone https://github.com/deparser/ombria
cd ombria
uv sync --extra models              # the app and the detectors of names, places and organizations
uv run ombria-models --download     # fetches the two detector models once (about 1.4 GB, from huggingface.co)
./demo/run.sh                       # opens the app on a fresh copy of the demo
```

The script copies the demo to a temporary folder, so the files in the repository never change while you try it. The
copy is a small git repository, and it has an invented agenda that the model reads through an MCP server: see
[demo/README.md](demo/README.md). A larger example of a second brain kept with Ombria, with more notes and questions to
try, is the companion repository [privacy_secondbrain](https://github.com/deparser/privacy_secondbrain).

![The app on the demo: the files with their level, the chat and the levels of the selected file](screenshots/overview.png)

File → Close folder keeps the window open on a start screen, where you can open another folder or a recent one.

The API key of each provider can be pasted in the app, under Settings (the gear): it is saved in
`~/.ombria/keys/<provider>`, readable only by you (a key saved by an earlier version in `~/.ombria/secrets` moves there
as the OpenRouter key). It is also read from the variable of the provider, such as `OPENROUTER_API_KEY` or
`OPENAI_API_KEY`, and the OpenRouter key from the file named by `API_KEY_PATH` (the file must not be readable by other
users). A key is never printed, logged or sent anywhere but to the address of its own provider.

Ombria works with your own account at the provider, so its terms (for OpenRouter, the
[terms of OpenRouter](https://openrouter.ai/terms): for example, you must be 18 or older) and the terms of each model
you choose apply to you. For work on other people's data, ask the provider for a data processing agreement.

## Providers

| Provider | Address | Key | Privacy Ombria can promise |
|---|---|---|---|
| OpenRouter (default) | openrouter.ai | `OPENROUTER_API_KEY` | every request asks for zero data retention and no data collection |
| OpenAI | api.openai.com | `OPENAI_API_KEY` | none: it depends on your account |
| Anthropic | api.anthropic.com (OpenAI-compatible endpoint) | `ANTHROPIC_API_KEY` | none: it depends on your account |
| Google Gemini | generativelanguage.googleapis.com (OpenAI-compatible endpoint) | `GEMINI_API_KEY` | none: it depends on your account |
| Mistral | api.mistral.ai | `MISTRAL_API_KEY` | none: it depends on your account |
| Ollama, LM Studio | localhost | none | requests stay on this computer |
| One you add | any https address, or http on this computer | saved in the app | none, or local for an address on this computer |

Masking is the same for every provider. A provider for which Ombria cannot ask for zero data retention is used only after
you confirm it once, in the settings or with `--confirm-provider`. The model must support tools: the settings have a
**Test connection** button that sends one fixed sentence and tells whether the model answers and accepts tools.

From the command line, `--provider` chooses a provider (also `OMBRIA_PROVIDER`), and `--base-url` uses any
OpenAI-compatible address for one run, with its key in `OMBRIA_API_KEY` (also `OMBRIA_BASE_URL`). Native APIs that are
not OpenAI-compatible are not supported yet.

## Using the chat

- **Change a message.** Under each of your messages, **Edit** opens it for changes and sends it again: the answers
  that followed are dropped, and the model never sees them again. **Regenerate**, under the last answer, asks for
  another answer to the same message. A message that was already replaced by a summary cannot be changed.
- **What the model may do without asking** is the menu next to Send. *Ask before changes*: every change to a file,
  every script, connector action that is not read-only, and git pull or commit asks first. *Auto-edit files*: `write`
  and `edit` run without asking, the rest still asks. *Auto-allow all*: files, scripts, connector actions and git run
  without asking. *Read-only*: nothing that changes a file or runs code. The choice lasts for the session.
- **Saved chats** can be searched (the titles and what you and the model wrote, not the results of tools) and
  renamed.
- **The counter** at the bottom right shows how much of the model's context the conversation uses and, when the
  provider reports prices, what the chat has cost, including the answers you asked for again. The limit of the model
  is known for OpenRouter models only. Past a size that you can set in Settings (60,000 tokens by default, and
  sooner for a model that takes less), the older messages are replaced by a summary that the model writes; the
  summary goes through the masker like everything else. `/compact` does it at once.

## Levels: what the model sees

Each file, or folder, has one of four levels. The level decides what the model may see of it.

| Level | The model sees |
|---|---|
| 1 Hidden | nothing: not even the name of the file |
| 2 Structure only | fields, types and counts, never values. The work on the data is done by scripts that run here |
| 3 Masked | the content with private values replaced by placeholders |
| 4 Clear | the content as it is; secrets (keys, tokens, passwords) are still masked |

The level is set per file or folder, in the app (the Data level panel) or with `ombria --set-level 1 path/to/file`
(the number of the level, or `auto` to go back to the default), and it is kept in `.ombria.toml` in the project folder. Without a setting, secrets are hidden, tables and databases are structure only, and the rest is masked.

The same file gets a different card at each level. For each kind of file, the level 2 card holds only numbers:

| Kind of file | 1 Hidden | 2 Structure only | 3 Masked | 4 Clear |
|---|---|---|---|---|
| Table: csv, tsv | nothing | rows, columns, name, type and format of each column, empty cells | the text of the table, private values replaced | the text, only secrets replaced |
| Workbook: xlsx, xls | nothing | the same, one card per sheet | the sheets as csv text, masked | the same, only secrets replaced |
| JSON, JSON lines | nothing | fields, types, how often each is present, lengths of arrays | the text, masked | the text, only secrets replaced |
| Database: sqlite, db | nothing | tables, columns, types, row counts | not readable as text | not readable as text |
| PDF, Word, email | nothing | pages (PDF), words, characters, pages without a text layer | the extracted text, masked | the extracted text, only secrets replaced |
| Markdown | nothing | lines, words, characters, headings, list items, links, code blocks, table rows (never the titles) | the text, masked | the text, only secrets replaced |
| Code, YAML, TOML, config | nothing | language, lines, blank lines, words, characters (never names of functions) | the text, masked | the text, only secrets replaced |
| Image | nothing | size only | the text found in it (OCR), masked | the same, only secrets replaced |
| Audio | nothing | size only | the transcript, masked | the same, only secrets replaced |
| Binary, or too large | nothing | size only | not readable as text | not readable as text |

The tools follow the level:

- **Level 1:** `ls` does not list the file, `read` says that it does not exist, `grep` skips it, and scripts cannot open it.
- **Level 2:** `ls` shows a one-line summary of the card, `read` returns the card, and `write` and `edit` refuse the file,
  because the model cannot change what it cannot see. Scripts open it only when the call works on your data, and you see
  a diff of what changed, with Undo.
- **Levels 3 and 4:** `read`, `grep`, `write` and `edit` work as usual, and everything that leaves the computer goes
  through the masker. File and folder names stay as they are, so the model can work with them: a name that should
  not leave the computer belongs to a level 1 file or folder, which the model never sees.
- **`move` and `copy`** work on one file of any format, after you confirm. They refuse a level 1 file, and a destination
  that is more open than the file: a name or a folder can never make a file more visible to the model.
- **`git`**, in a folder that is a repository: `status`, `log`, `diff` and `fetch`, and, after you confirm, `pull` (only
  when no merge is needed) and `commit`. Level 1 files are never named and never committed, a level 2 file is named but
  its lines are not shown, and `log` shows no author and no file names. There is no push, no branch and no reset, and
  no git hook runs for the model: a hook is a program, and a repository can keep its hooks in a folder that the model
  may write.

## Examples on the demo

The examples below come from the demo, with the levels of [demo/second_brain/.ombria.toml](demo/second_brain/.ombria.toml).
The full set, with the real output of the masker, is in [screenshots/masking-examples.md](screenshots/masking-examples.md).

**Level 3, a note.** The source is [CONTEXT.md](demo/second_brain/CONTEXT.md). In the app, the button
"As the model sees it" shows the same file after masking, exactly as it would leave the computer:

| The file on your computer | As the model sees it |
|---|---|
| ![CONTEXT.md in clear in the editor](screenshots/file-clear.png) | ![CONTEXT.md after masking](screenshots/file-masked.png) |

The text the model receives:

```text
- <PERSON_1> (university friend) visits on 9 January: dinner at Casa Verde, table for four.
- Money: the car insurance renews on 2027-02-03, about 412 EUR. IBAN for the transfer: <IBAN_1>.
- Work: invoice for November to send to <EMAIL_1>, contact <PERSON_4>.
```

Names, IBANs and emails are replaced; the name of a restaurant is not private, and it stays. Dates and amounts are
kept, because the model needs them. The title of the file, left out here, has a date that the detector cuts badly (see
[Known limits](#known-limits)).

**Level 3, a bank statement.** The IBANs become `<IBAN_1>`, `<IBAN_2>`, ..., and the amounts and dates stay:

```text
Date,Description,Amount,Account,Counterparty IBAN
2026-11-02,Rent November,-950.00,<IBAN_1>,<IBAN_2>
2026-11-03,Salary <ORG_1>,2850.00,<IBAN_1>,<IBAN_3>
2026-11-29,Dinner with <PERSON_5>,-71.00,<IBAN_1>,
```

So "how much did I spend in November" still works.

**Level 2, a table as a card.** The model receives the structure of [subscriptions.csv](demo/second_brain/2_Management/subscriptions.csv),
not its values:

![subscriptions.csv as the model sees it: the card of the table](screenshots/table-structure.png)

```text
table 2_Management/subscriptions.csv: structure only, the values are not shown
rows: 4
columns: 4
  {"name":"Service","type":"string"}
  {"name":"Monthly cost","type":"number","decimalChar":"."}
  {"name":"Renewal","type":"date","format":"%Y-%m-%d"}
  {"name":"Account email","type":"string"}
empty cells: Service 0, Monthly cost 0, Renewal 0, Account email 0
```

The model knows that `Monthly cost` is a number, so it can write a script that sums it. The script runs here, on your
data, and you allow it before it runs.

**Level 2 in a chat.** Asked "What are my planned expenses for the first months of 2027?", the model reads the card of
[planned_expenses.csv](demo/second_brain/2_Management/planned_expenses.csv) and writes a script for the columns it
knows. The script runs on this computer only after you allow it:

![The model asks to run a script on the table; Allow, Allow all code this session or Deny](screenshots/chat-allow-code.png)

The result is shown to you only, and the model never gets it:

![The result of the script, visible only to you](screenshots/chat-structure.png)

The **Detail** tab of the chat shows, message by message, what crossed the edge of this computer: on the left what
stays here, on the right what the model received, and in the middle what Ombria did on the way.

![The Detail tab: this computer on the left, the model on the right](screenshots/chat-sent.png)

When a tool result holds private values, the middle says which ones were masked before they left:

![Ombria masks 5 values in the result of a search before it reaches the model](screenshots/chat-detail-masked-values.png)

**Level 1, a diary.** [The diary](demo/second_brain/1_Inbox/diary/2026-12-18.md) is hidden: the model does not know it exists.

**Round trip.** The model works on placeholders, and the answer is restored here:

```text
you wrote:      Money: IBAN for the transfer: GB82 WEST 1234 5698 7654 32, invoice to accounts@brightwell.example.com.
sent:           Money: IBAN for the transfer: <IBAN_1>, invoice to <EMAIL_1>.
model answers:  Send the invoice to <EMAIL_1> and the transfer to <IBAN_1>.
you see:        Send the invoice to accounts@brightwell.example.com and the transfer to GB82 WEST 1234 5698 7654 32.
```

**Agenda, inbox and protected files.** The model reads an invented agenda, served by
[demo/second_brain/scripts/agenda_server.py](demo/second_brain/scripts/agenda_server.py) as an MCP server, compares it
with `CONTEXT.md` and files the captures of `1_Inbox/inbox/` with `move`, after you agree.
The names in the agenda are masked like any other text, and adding or deleting an event asks first. `scripts/` is
listed in `[protected]`, so the model reads it but cannot change it.

All the screenshots and videos are in [screenshots/](screenshots/), taken on the demo with invented data.

## Install

Ombria runs on **macOS** (the sandbox of scripts uses Seatbelt, and text in images is read with Vision), with
Python 3.12 or later and [uv](https://docs.astral.sh/uv/). Linux and Windows are not supported.

```sh
uv sync --extra models              # the app and the detectors of names, places and organizations
uv run ombria-models --download     # fetches the two detector models once
uv run ombria-app --workdir path/to/folder
```

Without the models, the codes, phones, addresses and secrets are still masked, but **names, places and organizations are
not**. The app and the command line say so in red. No other model is downloaded. Ombria itself connects only to
the provider you chose (the list of models, on OpenRouter your account, and your requests), to huggingface.co when you
ask for a download, and to
the remote of your git repository when you press Pull, Push or Fetch in the git panel (the panel is yours: the `git`
tool of the model cannot push). An MCP connector that you add is
a program of its own, and the terminal panel is your own shell: what they connect to is up to them and to you.

Optional parts:

- `uv sync --extra audio` for local speech to text (faster-whisper). The model is fetched once with
  `python -m ombria.formats.audio --download`.
- On macOS, text in images is read with the system Vision framework.

The app comes as a desktop app (`ombria-app`) and as a command line (`ombria`).

To start it from the Dock, Launchpad or Spotlight, install it as an application once:

```sh
uv run ombria-app --install-launcher   # writes ~/Applications/Ombria.app and keeps it in the Dock
```

It opens on the start screen, where you choose the folder. The application points to this installation: run the command
again after moving the project. The Dock gives no shell environment, so save the key in the settings, or set
`API_KEY_PATH` before installing (only that path is written in the application, never the key).

The provider and the model are chosen in the settings (the gear at the bottom left). On another provider the model list
is the one it gives, and a model name can always be typed. On OpenRouter the list holds the models that can use tools
and have an endpoint on the zero data retention list of OpenRouter. Every request asks OpenRouter for those endpoints only, and for
no provider that collects data; this cannot be turned off. What Ombria cannot set is in your OpenRouter account
(openrouter.ai/settings/privacy), and the settings show it as the key reports it:

- the list of OpenRouter also holds endpoints with *safety retention* (Google, OpenAI, Azure), whose provider may keep
  prompts its safety filters flag; OpenRouter leaves them out only where the account requires zero data retention;
- whether providers may train on your data, for paid and for free models;
- whether OpenRouter itself keeps your prompts, which the key does not report: check it in the account.

### Update and uninstall

To update, from the folder of Ombria: `git pull`, then `uv sync` with the same extras as before (`--extra models`).

To remove Ombria, delete:

- the folder of Ombria;
- `~/.ombria`: settings, keys, saved chats, the list of connectors, logs and findings;
- `~/Applications/Ombria.app`, if you installed it, and its icon in the Dock;
- the detector models (and the speech model, if you fetched it) in the cache of Hugging Face, `~/.cache/huggingface/hub`
  or where `HF_HOME` points, if nothing else uses them.

The `.ombria.toml` files in your folders are plain text: delete them too if you no longer need the levels.

## Command line

`ombria` is the same agent in the terminal, with the same masker and the same levels. From the folder of Ombria:

```sh
uv run ombria --workdir path/to/folder                     # an interactive chat; /exit or an empty line ends it
uv run ombria --workdir path/to/folder -m "What is due in January?"   # one question, then exit
uv run ombria --workdir path/to/folder --classify          # the level of every file, as JSON, without reading them
uv run ombria --workdir path/to/folder --set-level 1 1_Inbox/diary   # hide a folder
```

- `--model` chooses the model (also `OMBRIA_MODEL`), `--provider` and `--base-url` the provider (see
  [Providers](#providers)), and `--effort low|medium|high` the reasoning effort, for models that have one.
- Before a change to a file or a script, it asks in the terminal; `--yes` lets the model write, edit and run commands
  without asking.
- `--verbose` prints each request as it left the computer, masked, and the answer before the placeholders are put
  back.
- The connectors have their own options (`--connectors`, `--new-connector`, `--add-connector`, `--try-connector`): see
  [Connectors](#connectors).

`uv run ombria --help` lists every option.

## Configuration

Each folder can have a `.ombria.toml` file with the levels of its files. The format is TOML, with a `[paths]` table.
A more specific path is an exception to a broader path.

`.ombria.toml` is backend configuration: it is hidden by default and is never listed, read or sent to the model.

```toml
[paths]
level1 = ["1_Inbox/diary/*.md", "2_Management/inventory/**"]
level2 = ["5_Leisure/trips/lisbon_2027.md"]
level3 = ["CONTEXT.md", "2_Management/spending/*.csv"]
level4 = ["3_Projects/ideas.csv"]
```

### Instructions of the project

If the folder has an `AGENTS.md`, the model gets it with every request, after the masker and with the
date of the day. A line that is only `@path/to/file.md` is replaced by that file, relative to the file that names it,
up to five levels deep; an `@` inside a sentence, a code span or a block of code is only text. A file is used only
when its level is 3 or 4, so a file at level 1 or 2 is not instructions for the model, and an import that is hidden,
missing or outside the folder is dropped. The instructions are cut at 40,000 characters, because they are sent every
time.

### Protected paths

A path can be readable by the model and still closed to its changes. List it in a `[protected]` table: `write`, `edit`,
`move` and `copy` refuse it, and the code that `bash` and `python` run cannot write, rename or delete it in the
sandbox. The path keeps its level, so the model still reads it as the level says. The globs are anchored at the project
folder, like those of `[paths]`, and a folder covers what is inside it.

```toml
[protected]
paths = ["scripts/**", "Makefile"]
```

Use it for what you run yourself outside the sandbox, such as scripts and build files, and for the rules of the model:
it may read and propose changes to them, but you make the change.

### Connectors

MCP servers are listed in `~/.ombria/mcp.json`, never in a project folder. Each entry can have a `level`:

| `level` | What happens |
|---|---|
| `hidden` | the server is not started and offers nothing |
| `masked` (default) | what it returns is masked like any other text |
| `clear` | what it returns keeps its names; only the secrets are masked. For a server whose answers hold nothing private |

`ombria --connectors` starts the servers and lists what each one offers, by name; the settings show the same list.
Beyond the level, `read_only` names the tools that run without asking and `blocked` the tools that are never offered.
`folders` is a list of paths: the server is offered only to a session whose project folder is one of them or inside
one, so a server made for a project does not appear in the others. Only servers that run on this computer (stdio) are
supported: the arguments of a call to a remote server would leave the computer outside the masker.

To make your own, `ombria --new-connector NAME` writes a small server from a safe skeleton (fixed actions, checked
arguments, controlled output) and protects it in `.ombria.toml`; `ombria --add-connector scripts/NAME_mcp.py` tries it
and adds it for this project only; `ombria --try-connector` runs one action and shows its answer to you only. The
settings do the same, in a tab of their own with a guide and recipes, and can turn a server off or remove it.
`--connectors` and the settings also say what to check: a server offered in every project, a script the model could
change, an action that takes a command, a path or a URL as free text, and what the code of a Python script does (a
shell, code built while it runs, files written, a key in the code). See [docs/connectors.md](docs/connectors.md), and
[the brief for a model](src/ombria/agent/connector_brief.md) to have a model write the actions.

## Security

The model never runs anything. It only writes requests for tools (`ls`, `read`, `grep`, `write`, `edit`, `move`, `copy`,
`git`, `bash`, `python`, skills and MCP connectors), and this program decides and executes them. So everything the model
reads goes through the masker.

Code runs in a macOS sandbox (Seatbelt, enforced by the kernel): no network and no DNS, writes only in the project, no
reading of your other folders, of other programs' temporary files or of other processes, no clipboard, no keychain,
no Apple Events, no `open` and no settings of other apps, with limits on CPU time, file size and processes. What a
script leaves running when it ends is stopped. A script cannot create a level 1 file either: a `.git` folder made by
the model would make the `git` of this program run its commands outside the sandbox, and a `.ombria.toml` would change
the levels. For the same reason the home folder, `~/Library` and the folders that hold them cannot be opened as a
project: there a script could change `~/.zshrc` or add a launch agent. The rules are in
[src/ombria/execution/sandbox.py](src/ombria/execution/sandbox.py), and each one has an escape test.

Changes made with `write` and `edit`, and the changes of scripts to structure-only files, can be undone while the window
is open: the copies are kept in memory. A script can also change or delete the other files of the project, and those
changes cannot be undone. You choose how much the model may do without asking: ask, edits, auto or read-only.
The Flow window shows what leaves the computer.

An MCP connector is a program on this computer that the model can call. It receives the real values of its arguments,
because the placeholders are put back before the call, and what it does with them is up to the connector: add only
connectors you trust, and give them the narrowest access their service allows (for mail, a read-only permission).
Ombria asks before each connector action, unless you choose the mode "auto" or allow them for the session; in
read-only mode it runs none.

What Ombria keeps on this computer, readable only by your user:

- **Saved chats**, in `~/.ombria/chats/`, in clear text with the real values, so that a chat can be resumed. They
  also hold the results of scripts that were shown to you, which can be your own data (each result is cut to 20,000
  characters). Delete a chat from Saved chats when you no longer need it.
- **The table that links placeholders to real values**, in `~/.ombria/temp/`, only while the window is open: it is
  deleted when the window closes. If Ombria stops without closing the window, a later session deletes it once it is a
  day old.
- **The diagnostic log**, `~/.ombria/logs/app.log`: events, durations, counts, model and tool names, never a text or a
  value.
- **The masking analysis**, only if you turn it on in Settings: where values are and what kind they are, never the text.

## How good is the masking?

Measured on 15 invented Italian texts (letters, a CSV, an email signature, a contract, a form in capitals, chat
messages, typos in codes, texts with nothing to mask): 78 sensitive values, 2,741 characters in total. Mac M4, models
on the GPU.

| | Fully masked | Missed or partial | Characters of sensitive values left in clear | Masked by mistake | Time on a long text |
|---|---|---|---|---|---|
| **Ombria** (rules + the [Bastion and GLiNER](THIRD_PARTY_LICENSES.md) models) | **77 / 78** | 1 | **1.1%** | 0 | 1.6 s |
| Ombria, rules only (no model) | 39 / 78 | 39 | 37.2% | 0 | 0.01 s |

What the numbers say, and what they do not:

- **The models matter.** The rules alone mask half of the values; with the two models on top, 77 of 78.
- **It is slower.** Two models cost about 1.6 s for 2,700 characters, and they take about 14 s to load. Files are
  masked when the chat reads them, never in advance.
- **The texts were written by us**, and the rules were tuned on the same texts, so the figures are optimistic. 78
  values is a small sample. Treat them as an indication, not as a guarantee on your own data.

The benchmark scripts and the texts are not part of this repository, so these figures cannot be reproduced from here.

## Known limits

- **Names alone.** An organization written alone, with nothing around it that says what it is (`Banca Fittizia` in a
  letter), can still pass in clear.
- **Dates are not always private.** A date can be taken for a birth date, and cut badly: in the demo, the title
  `# Current context (2026-12-20)` becomes `# Current context (2026<BIRTH_DATE_1>`. Safe, but the text is wrong
  for the model.
- **Over-masking.** Shop names and places that are not private are masked as a whole (`Gym Lakeview Fit`, `Lisbon`).
- **Without the models** the names, places and organizations are not masked (see [Install](#install)).
- **Names of hidden files.** A script cannot read a level 1 file, but a script that lists its folder can print its
  name. Give a hidden file a name that tells nothing.
- **System folders.** The sandbox lets scripts read what they need to run: the folders of macOS (such as `/System` and
  `/usr`), and in your home folder only the folders of Python and of the programs on your `PATH` (never the home folder
  itself). Your other folders stay closed.
- **Programs that leave on purpose.** A script that detaches a program from its own process group (`setsid`) can leave
  it running after the script ends. That program is still in the sandbox: no network, writes only in the project.
- **Privacy at the providers** rests on what OpenRouter, the provider you chose and each model provider declare; Ombria
  cannot check it. Outside OpenRouter it cannot even ask for zero data retention.

## Disclaimer

What binds is the [license](LICENSE), above all its sections 7 (no warranty) and 8 (no liability); this section says what
that means here.

Ombria is free software under the Apache License 2.0. It is offered as it is, without warranty of any kind, and you use
it at your own risk.

- Masking can miss values: names, codes or secrets can reach the provider you chose and the model providers. Check
  what is sent.
- Masking is not anonymization: a masked text can still point to a person through its context, so it can still be
  personal data under the GDPR. Ombria does not make it lawful to send data. Do not rely on it alone for data that a
  law, a contract or a professional secret forbids you to send, such as health records or the data of your clients.
- The levels are your choice: a level 4 file is sent as it is, except for secrets, and the names of the files and
  folders that are not hidden are sent in clear. Check the levels before you start.
- The model can propose wrong changes and commands. What you approve, or let run without asking, can change or delete
  your files, and not every change can be undone (see [Security](#security)): keep a backup.
- Bugs in Ombria, in its sandbox or in the libraries it uses can lose, damage or expose data.
- What Ombria keeps on this computer, saved chats included, is as safe as the computer: use disk encryption
  (FileVault), and remember that backups such as Time Machine copy `~/.ombria` too.
- Keeping your keys and secrets safe is up to you: a key that you publish, commit or send is exposed, whatever Ombria
  does.
- Requests are charged to your account at the provider, and one message can make several of them: up to 10 rounds of
  tools with the default settings, then Ombria asks before it goes on. Set a credit limit on your key at the provider.
  The authors pay and refund nothing.
- OpenRouter and the other providers, the model providers, the MCP connectors you add, the models downloaded from huggingface.co and the
  libraries Ombria uses are third parties: their behaviour, policies, licenses and charges are theirs.
- Ombria sends nothing to its authors: no telemetry and no account. The authors never see your data; you decide what is
  sent, and to which model.
- Answers can be wrong: check them before relying on them, above all on money, health or legal matters. Ombria is not
  meant for decisions or systems where a mistake can cause harm.
- You answer for the data you send, personal data of other people included (for example under the GDPR). Nothing in this
  project is legal advice.
- There is no support: no promise to answer, to fix bugs, or to keep Ombria working when the providers or the models
  change. Ombria can change or stop at any time, and so can the format of saved chats and settings.

Names of products and companies, such as OpenRouter, OpenAI, Anthropic, Google, Mistral, Ollama, LM Studio and macOS,
are trademarks of their owners. Ombria is not affiliated
with them or endorsed by them.

To the extent permitted by applicable law, the authors are not liable for any damage that comes from using Ombria,
including loss, damage or disclosure of data, exposed keys, bugs and costs. This does not limit a liability that the law
does not allow to limit, such as for wilful misconduct or gross negligence.

## Contributing

Ombria does not take code contributions. Bugs and ideas are welcome as issues, with invented data only: see
[CONTRIBUTING.md](CONTRIBUTING.md), and [SECURITY.md](SECURITY.md) for security problems.

## License

Apache License 2.0, see [LICENSE](LICENSE). The models and third-party components, with their licenses, are listed in
[THIRD_PARTY_LICENSES.md](THIRD_PARTY_LICENSES.md).
