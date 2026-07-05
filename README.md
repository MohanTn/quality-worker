# sonar-lite

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Python 3](https://img.shields.io/badge/python-3-blue.svg)](https://www.python.org/downloads/)

A dependency-free Python 3 CLI that acts as a Claude Code hook helper. Given a changed file path,
it runs an open-source Sonar-style analyzer for the file's language and prints a compact markdown
issue report so an agent can self-fix, or exits silently if the file is clean.

## Prerequisites

- **TS/JS** (`.ts`, `.tsx`, `.js`, `.jsx`): the target repo must already have `eslint` and
  `eslint-plugin-sonarjs` installed and configured (`npx eslint` must resolve to a working config
  with the sonarjs rules enabled). sonar-lite does not fabricate an ESLint config, it defers to the
  target repo's own.
- **C# (`.cs`)**: the .NET SDK must be installed and on `PATH` (`dotnet format analyzers` is used
  under the hood; SonarAnalyzer.CSharp rules come from the project's own NuGet/analyzer setup).

No third-party Python packages are required, only the standard library.

## Usage

```bash
python3 sonar_lite.py <path-to-file>
```

- Unrecognized extensions, missing files, or a clean analysis result in silent exit code `0`.
- If ESLint/`eslint-plugin-sonarjs` (TS/JS) or the .NET SDK/`dotnet format analyzers`/
  `SonarAnalyzer.CSharp` (C#) isn't installed or configured in the target repo, sonar-lite prints an
  actionable `### SETUP REQUIRED` markdown block to stdout (install command, config snippet, and a
  reminder to edit the file again once set up) and exits `1`, so Claude Code is prompted to install
  and configure the missing tooling and retry the edit, the same way it does for an actual finding.
  A genuine, unrecoverable subprocess error (e.g. a timeout) is reported the same way.
- If issues are found, a compact markdown report is printed to stdout and the process exits `1`:

  ```
  ### ISSUE: <linter message> (<rule-id>)
  - **Loc**: <path>:<line>:<col> | **Scope**: <Method `name` / Variable `name` / Class `name` / Block Scope>
  ```

  Issues are grouped by identical message + rule id, with one `**Loc**` line per occurrence.
  **Scope** is a best-effort regex heuristic that scans backward from the reported line for the
  nearest enclosing function/method/class/variable declaration. It is not true AST-level scoping
  (that would require a real parser, which conflicts with the "dependency-free" design), so it can
  occasionally misattribute deeply nested or unusually formatted code.

## Wiring into a Claude Code hook

sonar-lite itself doesn't touch `.claude/settings.json`, wire it in yourself as a `PostToolUse`
hook matching `Edit`/`Write` so it runs right after a file changes. Example hook entry:

```json
{
  "hooks": {
    "PostToolUse": [
      {
        "matcher": "Edit|Write",
        "hooks": [
          {
            "type": "command",
            "command": "python3 /path/to/sonar_lite.py \"$CLAUDE_FILE_PATH\""
          }
        ]
      }
    ]
  }
}
```

Adjust `$CLAUDE_FILE_PATH` to whatever variable your Claude Code version exposes for the edited
file path in hook input.

## Testing

```bash
python3 -m unittest discover tests
```

The test suite mocks `subprocess.run`, so it doesn't require ESLint or the .NET SDK to be
installed to run.

## License

MIT, see [LICENSE](LICENSE).
