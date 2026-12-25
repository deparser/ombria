# Your own tools

The model in Ombria has three kinds of things it can run:

| | Does the model get it as a tool? | Where it runs |
|---|---|---|
| **The tools of Ombria**: read, search, write, run code, git | always | Ombria does the work and decides each request |
| **Your tools**: scripts you chose | yes, with a name of its own | in the sandbox, or with internet if you say so |
| **Any other script** (the default) | no | if the model runs it as code, only in the sandbox |

The level of a file and this setting answer two questions. The level says what the model may **see**. This one says
whether a script is a **tool**. A script at level 1 cannot be one: the model must not know it exists. A tool whose script you move to level 1 leaves
the list of the model at once.

## Make a script a tool

In the app, select a `.py`, `.sh`, `.js` or `.mjs` file in the tree. Below its level is a second setting, **Model tool**,
which is also in its right-click menu:

- **Off**: an ordinary file.
- **Sandbox**: no internet, no level 1 files, like the code the model writes. Good for a script that works
  on the files of the project.
- **Internet**: it runs like when you start it yourself, with your rights and your keys. Good for a script that
  updates a calendar or syncs a device.

The tree marks it with `tool`, or `tool · web` in blue when it has the internet. **Settings → Tools** compares the kinds of
tools and lists yours: there you can add one, change where it runs, or be asked again for a command you had allowed.

If you ask the model to run a script that needs the internet and is not a tool yet, it tells you to make this choice.

From the terminal, in the folder of the project:

```sh
ombria --add-tool scripts/report.py                 # in the sandbox
ombria --add-tool scripts/calendar.py --internet    # with internet
ombria --tools                                      # the list
ombria --remove-tool scripts/calendar.py
```

`scripts/calendar.py` becomes the tool `calendar`. The model learns what it does from the first paragraph of its docstring
(for the other languages, of its opening comment), masked like any text, and its arguments from the code or `--help`.

Taking the internet away again does not remove the protection of the folder: edit `[protected]` in `.ombria.toml` if you
want the model to change those files.

## What protects you

- **You see the exact command first**, with the real values. For a tool with internet you can choose **Always allow** for
  one command of it, such as `scripts/calendar.py read`: any arguments may follow that command, also in later chats.
  **Settings → Tools → Ask again** takes it back. The mode "Auto-allow all"
  and `--yes` do not cover tools with internet.
- **The model cannot change the code.** The whole folder of a tool with internet is added to `[protected]` in
  `.ombria.toml`, because a script also runs the files next to it. If you remove the protection, the tool stops.
- **What it prints is masked**, like a file at level 3. When it fails, the model only learns the exit code: you see the
  error. The **Detail** tab of the chat shows the real output next to what the model received.
- **There is no shell**, and the keys of Ombria are not passed on.
- **The list is in `~/.ombria/tools.json`**, outside the project: a folder you downloaded cannot give itself tools.

## Write a safe one

The model chooses the arguments, so a tool with internet must be safe whatever they are:

1. It does a few fixed things, never "run this command" or "open this address".
2. It checks its arguments, and changes one thing at a time, by its identifier.
3. It prints only what the model needs. Masking finds names and codes, not every private number: a script about health or
   money should print counts, not values.
4. It reads its keys from a file at level 1, such as `.env`, and never prints them.
5. It starts with a plain command, such as `read` or `add`, so you can allow the readings and still be asked for the rest.
