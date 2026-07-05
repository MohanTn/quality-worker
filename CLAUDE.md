# quality-worker

`sonar_lite.py` is a standalone, dependency-free Python 3 CLI that runs Sonar-style static
analysis (ESLint + eslint-plugin-sonarjs for TS/JS, `dotnet format analyzers` / SonarAnalyzer.CSharp
for C#) against a single file and prints a compact markdown issue report. It's designed to be
invoked as a Claude Code `PostToolUse` hook after file edits, see README.md for the wiring snippet
and full usage/output spec.

Stdlib only, no external Python dependencies. Tests in `tests/test_sonar_lite.py` mock
`subprocess.run`, so `python3 -m unittest discover tests` doesn't require ESLint or the .NET SDK
installed.

Not an npm package, no publish CI pipeline here by design.
