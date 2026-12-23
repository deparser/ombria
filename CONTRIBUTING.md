# Contributing

Ombria is open source, but it does not take code contributions: pull requests are not accepted.

You are free to fork it and change it under the [license](LICENSE). A changed copy is yours: the license asks you to
mark the files you changed (section 4), and it gives no right to present your copy as the official Ombria (section 6).

## Reporting a bug or an idea

Open an issue. Issues are public, so use **invented data only**: never paste real names, IBANs, emails, phones,
addresses, API keys or tokens, or the content of private files. Use clearly fictional values and the public example
IBANs.

A security problem, such as a value that reaches the model in clear, a hidden file that can be read, or a way out of
the sandbox, goes through private reporting instead: see [SECURITY.md](SECURITY.md).

## Support

There is no support. Issues are read, but there is no promise of an answer, a fix or a new feature. Ombria is offered
without warranty: see the Disclaimer in the [README](README.md#disclaimer) and the [license](LICENSE).

## Working on a fork

```sh
uv sync --extra models      # the app, the detectors and the development tools
uv run ombria-models --download   # the two detector models, once: the tests use them
uv run pytest
uv run ruff check src tests
uv run ruff format src tests
```

The tests need macOS, because the sandbox of scripts is tested for real. The code follows these rules:

- **Invented data only** in code, tests, fixtures and screenshots.
- **Everything that leaves goes through the masker.** Any new path from a file, a tool or a connector to the model must
  be masked, and needs a test that checks the clear value is not in what is sent.
- **Style.** PEP 8, type hints, a Sphinx docstring on every module, class and function, and a short comment above each
  block of code. Everything in English.
