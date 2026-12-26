# Changelog

## Unreleased

- File tree: the lines of the folders are always visible, and brighter under the pointer.
- Move files and folders in the project tree: drag them onto a folder, or use “Move to…”. The levels set by hand
  follow, and you are asked first if something would become more open to the model.
- The `move` and `copy` tools work on whole folders too, and take several at once with one confirmation.
- A `trash` tool moves files and folders to the Trash; it asks also when edits are allowed. Moves, copies and deletions
  of the model can be undone.
- Masking: a place such as "Trevo d'Orsa" is taken whole when only its last word is found, and a city written in
  lowercase is masked when the model is sure of it.
- Table view: drag the edge of a column to resize it, double click the edge to fit it to its content, or reset all the
  widths from the Column menu. The widths are kept in `~/.ombria/columns.json`.
- Settings → Defaults: open CSV and TSV files as a table or as text (a table by default now), keep the first column of
  tables in sight, file font and size, and “Get started” at startup.
- Fixed: Stop now ends the turn while the model is answering, instead of showing the answer when it arrives.
- Fixed: the search of the models finds words in any order.
- Settings → Model: filter the models by maker and order them by price, context or name above the list; the model
  settings have their own section,
  and values with a minimum and a maximum have a slider.
- Fixed: the chat stays at the end of the conversation when you switch tabs or move panels.

## 0.1.0 (2026-12-25)

First public version.

- Four levels per file or folder: hidden, structure only, masked, clear, kept in `.ombria.toml` in the project folder.
- Masking of names, places, organizations, IBANs, emails, phones, addresses, license plates, codes (customer, case and
  policy numbers too, after the words that announce them) and secrets, with rules and two local detector models;
  placeholders are restored in the answers.
- A benchmark of the masking that anyone can run, on invented texts and public datasets (`benchmark/`), with its figures
  in the README.
- Structure cards for tables, JSON, databases, documents and media, so the model can work on data it cannot read.
- Scripts run in a macOS sandbox with no network; their output on structure-only data stays on the computer. A script
  cannot create a level 1 file (such as `.git`, `.ombria.toml` or `.env`), reach the settings of other apps, or leave
  a program running in its process group; the folders it may read never include the home folder, however the app was
  started. The home folder, `~/Library` and the folders that hold them cannot be opened as a project.
- Charts from data the model cannot read: a script saves an SVG or PNG in the folder `OMBRIA_OUTPUT`, and the app
  shows it to you only; the model learns only that there is a picture. You can open it or save it as a PNG; saved inside the
  project it is hidden from the model.
- Desktop app: file tree with levels, editor, "As the model sees it" view, chat with confirmations, local terminal,
  git panel, model settings with a key per provider, start screen with recent folders.
- Tabs as in an editor: one click on a file shows it in a preview tab (italic name) that the next click reuses; a double
  click or an edit keeps it open. Right-click a tab for Close and Close All.
- Several files and folders can be selected in the tree (Cmd or Ctrl and click, Shift and click, Shift and the arrows) to
  set their level together, and for scripts their
  tool setting.
- The model and its reasoning effort can be changed under the message box, between one message and the next; the menus
  lead to the settings for everything else.
- Every text file can be edited by hand in the app, whatever its level: a level limits the model, not you. Changes to
  `.ombria.toml` are checked before they are saved, and used at once.
- A level never limits the user in the app: the tree lists what is inside hidden folders, and the search and the git
  diff cover every file. A file you hid is staged only after a confirmation, and a credentials file never is.
- Preview of pictures and PDF files in the app, with zoom, drawn on this computer. Any file can be shown in the Finder
  or opened with its default app; a script goes to the text editor and a program is only shown, so neither runs.
- Saving a file that changed on disk after you opened it asks whether to overwrite it or to reload it.
- Edit and Run menus: the usual editing commands; run a `.py`, `.sh` or `.js` file in your own terminal, with F5 or the
  Run button of the editor; debug a Python file with `pdb` (⌃F5), with breakpoints in the editor, pause and restart. In the app's terminal `python` runs `python3` when the
  computer has no `python`.
- Your own tools: a script of the project becomes a tool of the model from the tree or with `ombria --add-tool`, in the
  sandbox or, if you say so, with internet. The agenda of the demo is one. When a script needs the internet, the model
  tells you how to allow it.
- The Flow window is a map: your computer, the sandbox, your tools, the model and the internet, with each
  move of the chat drawn between them and what protects you in it. It shows no text of the chat; the Detail tab does.
- Table view for csv, tsv and xlsx files, with the real values, which only you see: write in the cells, insert, delete,
  sort and rename as in a spreadsheet, copy and paste blocks, undo, and freeze the first rows and columns (on this
  computer only, not in the file). A csv keeps the exact text of the rows you did not change. A workbook with formulas,
  charts, pictures or comments is read-only, because saving it here would lose them; so is the old xls format.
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
- `[protected]` in `.ombria.toml` lists paths that the model reads but can never change, with or without code.
- The demo has three scripts, one for each tool setting (a sandbox tool that draws a chart from a structure-only table,
  an agenda with internet and an ordinary script to run and debug), an `AGENTS.md`, three captures to file with `move`
  and protected scripts; `demo/run.sh` makes the copy a git repository and gives the app a list of tools of its own.
- A script cannot rename the folders that hold hidden, structure-only or protected files. From a script that works on
  structure-only data the model learns only whether it finished, the kind of error and the data files it wrote. The
  output of a script that can read masked files is shown to you before it goes to the model.
- Nothing is sent while a model that finds names is missing, unless you accept it for the chat
  (`--allow-missing-models` on the command line).
- A git repository whose settings or hooks name programs is not used until you trust it.
- The size (⌘+, ⌘−, ⌘0) and the font of the files can be changed, and the choice is kept.
- The chat is a column of readable width with a message box that grows with the text, and the terminal is closed until
  you open it. The view of what was sent says when names were not checked, instead of "nothing to mask".
- Command line (`ombria`) with the same engine.
- macOS application with its icon, installed in `~/Applications` and kept in the Dock with
  `ombria-app --install-launcher`; it opens on the start screen.
