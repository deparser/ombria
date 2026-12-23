# Security

Ombria exists to keep personal data on your computer. A value that reaches the model in clear, a way for the model or
a script to read a hidden file, or a way out of the sandbox is a security bug.

## Reporting

Please report it privately, through
[GitHub private vulnerability reporting](https://github.com/deparser/ombria/security/advisories/new), not in a public
issue. Include:

- what leaked or what could be reached, and at which level the file was;
- the smallest text or file that shows it, **with invented data only**: never send real personal data;
- the version (`git rev-parse --short HEAD`) and your macOS version.

Reports are read, but there is no promise of an answer, a fix or a date: Ombria is offered without warranty (see the
[license](LICENSE)).

## What is in scope

- Text that leaves the computer without going through the masker (messages, tool results, tool schemas, summaries).
- A level 1 file that the model can read, directly or through a script, or list through the tools. (A script that
  lists a folder can print the name of a level 1 entry: this is a known limit, written in the README.)
- A level 2 file whose values reach the model.
- A script that escapes the sandbox (network, files outside the project, other processes).
- The API key or the session mapping written to a log or sent anywhere but the address of its own provider.

Masking that misses a value is also worth reporting, as a normal issue if the value is not real: detection is
statistical, and the known limits are listed in the README.
