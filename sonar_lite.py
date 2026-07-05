#!/usr/bin/env python3
"""Token-efficient Sonar-style static analysis dispatcher for Claude Code hooks."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from typing import Optional

TS_JS_EXTENSIONS = {".ts", ".tsx", ".js", ".jsx"}
CSHARP_EXTENSIONS = {".cs"}
SUBPROCESS_TIMEOUT_SECONDS = 60

_JS_TS_SCOPE_PATTERNS = [
    (re.compile(r"^\s*(?:export\s+)?(?:default\s+)?class\s+([A-Za-z_$][\w$]*)"), "Class"),
    (re.compile(r"^\s*(?:export\s+)?(?:default\s+)?(?:async\s+)?function\s*\*?\s*([A-Za-z_$][\w$]*)\s*\("), "Method"),
    (re.compile(r"^\s*(?:public|private|protected|static|readonly|async|\s)*(?!if\b|for\b|while\b|switch\b|catch\b|else\b|function\b|return\b|do\b|try\b|finally\b)([A-Za-z_$][\w$]*)\s*\([^)]*\)\s*(?::\s*[\w<>\[\],\s|]+)?\s*\{"), "Method"),
    (re.compile(r"^\s*(?:export\s+)?(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*="), "Variable"),
]

_CSHARP_SCOPE_PATTERNS = [
    (re.compile(r"^\s*(?:public|private|protected|internal|static|sealed|abstract|partial|\s)*class\s+([A-Za-z_]\w*)"), "Class"),
    (re.compile(r"^\s*(?:\[[^\]]*\]\s*)?(?:public|private|protected|internal|static|virtual|override|async|sealed|\s)*[\w<>\[\],]+\s+([A-Za-z_]\w*)\s*\([^)]*\)"), "Method"),
]

_SETUP_INSTRUCTIONS = {
    "ts_js": (
        "ESLint + eslint-plugin-sonarjs",
        [
            "Install: npm install --save-dev eslint eslint-plugin-sonarjs",
            'Configure: create eslint.config.js at the repo root enabling the plugin, e.g.:\n'
            '    const sonarjs = require("eslint-plugin-sonarjs");\n'
            "    module.exports = [sonarjs.configs.recommended];",
        ],
    ),
    "csharp": (
        ".NET SDK + SonarAnalyzer.CSharp",
        [
            "Install the .NET SDK (https://dotnet.microsoft.com/download) if `dotnet` is not on PATH.",
            "Ensure a .csproj/.sln exists that includes this file (dotnet format requires an MSBuild workspace).",
            "Add the analyzer package to that project: dotnet add <project>.csproj package SonarAnalyzer.CSharp",
        ],
    ),
}


class ToolUnavailableError(Exception):
    pass


@dataclass
class Issue:
    message: str
    rule_id: str
    path: str
    line: int
    column: int
    scope: str = ""


def detect_language(filepath: str) -> Optional[str]:
    ext = os.path.splitext(filepath)[1].lower()
    if ext in TS_JS_EXTENSIONS:
        return "ts_js"
    if ext in CSHARP_EXTENSIONS:
        return "csharp"
    return None


def run_eslint(filepath: str) -> list[Issue]:
    # cwd must be the file's own directory so ESLint's flat-config discovery (and plugin
    # helpers like eslint-plugin-sonarjs's monorepo "topDir" resolution) walk up from the
    # target repo, not from wherever sonar_lite.py itself happens to be running.
    abs_filepath = os.path.abspath(filepath)
    try:
        result = subprocess.run(
            ["npx", "eslint", abs_filepath, "--format", "json"],
            capture_output=True,
            text=True,
            timeout=SUBPROCESS_TIMEOUT_SECONDS,
            shell=False,
            cwd=os.path.dirname(abs_filepath),
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ToolUnavailableError(str(exc)) from exc

    stdout = result.stdout.strip()
    if not stdout:
        if result.returncode not in (0, 1):
            raise ToolUnavailableError(result.stderr.strip() or f"eslint exited with code {result.returncode}")
        return []

    try:
        payload = json.loads(stdout)
    except json.JSONDecodeError as exc:
        raise ToolUnavailableError(f"eslint returned non-JSON output: {exc}") from exc

    issues = []
    for file_result in payload:
        path = file_result.get("filePath", filepath)
        for msg in file_result.get("messages", []):
            issues.append(
                Issue(
                    message=msg.get("message", ""),
                    rule_id=msg.get("ruleId") or "unknown",
                    path=path,
                    line=msg.get("line", 0),
                    column=msg.get("column", 0),
                )
            )
    return issues


def _find_dotnet_workspace(start_dir: str) -> Optional[str]:
    # dotnet format's own project/solution auto-discovery only checks the exact cwd, it does
    # not walk upward, so a file nested below its project (e.g. Controllers/) needs the nearest
    # .csproj (preferred) or .sln passed explicitly. Bounded by the repo root (a ".git" dir).
    current = os.path.abspath(start_dir)
    while True:
        try:
            entries = sorted(os.listdir(current))
        except OSError:
            entries = []
        csproj = [e for e in entries if e.lower().endswith(".csproj")]
        if csproj:
            return os.path.join(current, csproj[0])
        sln = [e for e in entries if e.lower().endswith(".sln")]
        if sln:
            return os.path.join(current, sln[0])
        if ".git" in entries:
            return None
        parent = os.path.dirname(current)
        if parent == current:
            return None
        current = parent


def run_dotnet_format(filepath: str) -> list[Issue]:
    # dotnet format writes "format-report.json" inside the directory passed to --report.
    abs_filepath = os.path.abspath(filepath)
    workspace = _find_dotnet_workspace(os.path.dirname(abs_filepath))
    if workspace is None:
        raise ToolUnavailableError(f"no .csproj or .sln found in any parent directory of {abs_filepath}")

    # --include silently matches zero files when given an absolute path (no error, just an
    # empty report), it must be relative to cwd, so cwd is pinned to the workspace's own
    # directory and the file is passed relative to that.
    workspace_dir = os.path.dirname(workspace)
    relative_include = os.path.relpath(abs_filepath, start=workspace_dir)

    report_dir = tempfile.mkdtemp(prefix="sonar_lite_")
    try:
        try:
            result = subprocess.run(
                [
                    "dotnet", "format", "analyzers", workspace,
                    "--verify-no-changes",
                    "--include", relative_include,
                    "--report", report_dir,
                ],
                capture_output=True,
                text=True,
                timeout=SUBPROCESS_TIMEOUT_SECONDS,
                shell=False,
                cwd=workspace_dir,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise ToolUnavailableError(str(exc)) from exc

        report_file = os.path.join(report_dir, "format-report.json")
        if not os.path.exists(report_file) or os.path.getsize(report_file) == 0:
            if result.returncode != 0:
                raise ToolUnavailableError(result.stderr.strip() or f"dotnet format exited with code {result.returncode}")
            return []

        with open(report_file, "r", encoding="utf-8") as f:
            try:
                payload = json.load(f)
            except json.JSONDecodeError as exc:
                raise ToolUnavailableError(f"dotnet format returned non-JSON report: {exc}") from exc

        issues = []
        for entry in payload:
            path = entry.get("FilePath", filepath)
            for change in entry.get("FileChanges", []):
                issues.append(
                    Issue(
                        message=change.get("FormatDescription", ""),
                        rule_id=change.get("DiagnosticId") or "format",
                        path=path,
                        line=change.get("LineNumber", 0),
                        column=change.get("CharNumber", 0),
                    )
                )
        return issues
    finally:
        shutil.rmtree(report_dir, ignore_errors=True)


def detect_scope(filepath: str, line_number: int, language: str) -> str:
    try:
        with open(filepath, "r", encoding="utf-8", errors="replace") as f:
            lines = f.readlines()
    except OSError:
        return "Block Scope"

    patterns = _JS_TS_SCOPE_PATTERNS if language == "ts_js" else _CSHARP_SCOPE_PATTERNS
    start = min(max(line_number, 1), len(lines)) - 1
    for idx in range(start, -1, -1):
        text = lines[idx]
        for pattern, kind in patterns:
            match = pattern.match(text)
            if match:
                return f"{kind} `{match.group(1)}`"
    return "Block Scope"


def format_markdown(issues: list[Issue]) -> str:
    groups: dict[tuple[str, str], list[Issue]] = {}
    order: list[tuple[str, str]] = []
    for issue in issues:
        key = (issue.message, issue.rule_id)
        if key not in groups:
            groups[key] = []
            order.append(key)
        groups[key].append(issue)

    blocks = []
    for message, rule_id in order:
        lines = [f"### ISSUE: {message} ({rule_id})"]
        for issue in groups[(message, rule_id)]:
            lines.append(f"- **Loc**: {issue.path}:{issue.line}:{issue.column} | **Scope**: {issue.scope}")
        blocks.append("\n".join(lines))
    return "\n".join(blocks)


def build_setup_instructions(language: str, filepath: str, detail: str) -> str:
    title, steps = _SETUP_INSTRUCTIONS[language]
    lines = [f"### SETUP REQUIRED: {title} not available for this repo"]
    for step in steps:
        lines.append(f"- {step}")
    lines.append(f"- Once set up, edit {filepath} again so it gets analyzed.")
    lines.append("")
    lines.append(f"Underlying error: {detail}")
    return "\n".join(lines)


def main(argv: list[str]) -> int:
    if len(argv) < 2:
        return 0

    filepath = argv[1]
    if not os.path.isfile(filepath):
        return 0

    language = detect_language(filepath)
    if language is None:
        return 0

    try:
        issues = run_eslint(filepath) if language == "ts_js" else run_dotnet_format(filepath)
    except ToolUnavailableError as exc:
        print(build_setup_instructions(language, filepath, str(exc)))
        return 1

    if not issues:
        return 0

    for issue in issues:
        issue.scope = detect_scope(filepath, issue.line, language)

    print(format_markdown(issues))
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
