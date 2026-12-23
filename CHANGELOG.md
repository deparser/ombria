# Changelog

## 0.1.0 (unreleased)

First public version.

- Four levels per file or folder: hidden, structure only, masked, clear, kept in `.ombria.toml` in the project folder.
- Masking of names, places, organizations, IBANs, emails, phones, addresses, codes and secrets, with rules and two
  local detector models; placeholders are restored in the answers.
- Structure cards for tables, JSON, databases, documents and media, so the model can work on data it cannot read.
- Scripts run in a macOS sandbox with no network; their output on structure-only data stays on the computer. A script
  cannot create a level 1 file (such as `.git`, `.ombria.toml` or `.env`), reach the settings of other apps, or leave
  a program running in its process group; the folders it may read never include the home folder, however the app was
  started. The home folder, `~/Library` and the folders that hold them cannot be opened as a project.
- Desktop app: file tree with levels, editor, "As the model sees it" view, chat with confirmations, local terminal,
  git panel, model settings with a key per provider, start screen with recent folders.
- What crosses the edge of the computer, in two lanes: this computer on the left, the model on the right, and in the
  middle what Ombria did to each message (masked values, values put back, nothing to mask). It is the Detail tab of
  each chat and the Flow window, which follows the live chat.
- Providers: OpenRouter by default, OpenAI, Anthropic, Gemini and Mistral through their OpenAI-compatible endpoints,
  Ollama and LM Studio on this computer, and any OpenAI-compatible address you add; a connection test; a provider that
  cannot be asked for zero data retention is used only after you confirm it once.
- The window analyzes the files of the project in the background, most useful first and pausing while a chat turn runs, and keeps the findings (positions and kinds, never text) in `~/.ombria/findings/` so the next open is quick; it can be turned off in the settings.
- Chat: edit a message and send it again, regenerate the last answer, rename and search the saved chats; the results
  of scripts are kept with the chat. The status bar shows the context used against the limit of the model and what
  the chat cost; the size at which the conversation is summarized is a setting.
- The instructions of the project (`AGENTS.md` and the files it imports with `@path` lines) and the date of
  the day go to the model with every request, masked by the level of each file.
- Tools to `move` and `copy` a file of any format, and a `git` tool (`status`, `log`, `diff`, `fetch`, and `pull` and
  `commit` after a confirmation) that shows only what the level of each file allows and never runs a hook.
- MCP servers on this computer (stdio) as connectors, listed in `~/.ombria/mcp.json`: a level per server (hidden,
  masked or clear), `read_only` and `blocked` tools, and `folders` to offer a server only in the projects it is made
  for; `ombria --connectors` and the settings list what the servers offer.
- Make and add connectors safely: `ombria --new-connector` writes a small MCP server from a safe skeleton and protects
  it, `ombria --add-connector` tries a script and adds it for its project only, and the settings do the same, turn a
  server off or remove it. The list of servers says what to check (no folders, an unprotected script, free-text
  commands, paths or URLs, and what the code of a Python script does: a shell, `eval`, files written, a key in the
  code, `print`). `ombria --try-connector` and the Test button run one action and show its answer to the user only.
  The skeleton has two patterns (a program that exists, an API with a key in a hidden file) and uses `scripts/.venv`
  when there is one, protecting it. The settings are in tabs (Model, Privacy, Connectors), with a guide, a brief to
  copy for a model that writes a connector, and recipes for calendar, mail, files, devices and messages.
- `[protected]` in `.ombria.toml` lists paths that the model reads but can never change, with or without code.
- The demo has an invented agenda served by an MCP server, three captures to file with `move` and protected
  scripts; `demo/run.sh` makes the copy a git repository and gives the app a
  configuration of its own.
- Command line (`ombria`) with the same engine.
- macOS application with its icon, installed in `~/Applications` and kept in the Dock with
  `ombria-app --install-launcher`; it opens on the start screen.
