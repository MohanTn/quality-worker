import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import sonar_lite  # noqa: E402


class DetectLanguageTests(unittest.TestCase):
    def test_ts_js_extensions(self):
        for ext in (".ts", ".tsx", ".js", ".jsx"):
            self.assertEqual(sonar_lite.detect_language(f"foo{ext}"), "ts_js")

    def test_csharp_extension(self):
        self.assertEqual(sonar_lite.detect_language("Foo.cs"), "csharp")

    def test_unrecognized_extension(self):
        self.assertIsNone(sonar_lite.detect_language("foo.txt"))


class RunEslintTests(unittest.TestCase):
    def test_parses_eslint_json(self):
        payload = [
            {
                "filePath": "/repo/foo.ts",
                "messages": [
                    {"ruleId": "sonarjs/no-identical-conditions", "message": "Identical conditions.", "line": 10, "column": 3}
                ],
            }
        ]
        completed = subprocess.CompletedProcess(args=[], returncode=1, stdout=json.dumps(payload), stderr="")
        with patch("sonar_lite.subprocess.run", return_value=completed):
            issues = sonar_lite.run_eslint("/repo/foo.ts")
        self.assertEqual(len(issues), 1)
        self.assertEqual(issues[0].rule_id, "sonarjs/no-identical-conditions")
        self.assertEqual(issues[0].message, "Identical conditions.")
        self.assertEqual(issues[0].line, 10)
        self.assertEqual(issues[0].column, 3)

    def test_empty_stdout_returns_no_issues(self):
        completed = subprocess.CompletedProcess(args=[], returncode=0, stdout="", stderr="")
        with patch("sonar_lite.subprocess.run", return_value=completed):
            issues = sonar_lite.run_eslint("/repo/foo.ts")
        self.assertEqual(issues, [])

    def test_tool_not_found_raises(self):
        with patch("sonar_lite.subprocess.run", side_effect=FileNotFoundError("npx not found")):
            with self.assertRaises(sonar_lite.ToolUnavailableError):
                sonar_lite.run_eslint("/repo/foo.ts")

    def test_runs_with_cwd_set_to_files_own_directory(self):
        completed = subprocess.CompletedProcess(args=[], returncode=0, stdout="", stderr="")
        with patch("sonar_lite.subprocess.run", return_value=completed) as mock_run:
            sonar_lite.run_eslint("/repo/nested/foo.ts")
        _, kwargs = mock_run.call_args
        self.assertEqual(kwargs["cwd"], "/repo/nested")
        called_args = mock_run.call_args[0][0]
        self.assertEqual(called_args[2], "/repo/nested/foo.ts")

    def test_non_json_stdout_raises(self):
        completed = subprocess.CompletedProcess(args=[], returncode=1, stdout="not json", stderr="")
        with patch("sonar_lite.subprocess.run", return_value=completed):
            with self.assertRaises(sonar_lite.ToolUnavailableError):
                sonar_lite.run_eslint("/repo/foo.ts")

    def test_config_error_with_empty_stdout_raises(self):
        completed = subprocess.CompletedProcess(
            args=[], returncode=2, stdout="", stderr="ESLint couldn't find an eslint.config.js file."
        )
        with patch("sonar_lite.subprocess.run", return_value=completed):
            with self.assertRaises(sonar_lite.ToolUnavailableError) as ctx:
                sonar_lite.run_eslint("/repo/foo.ts")
        self.assertIn("eslint.config.js", str(ctx.exception))


class FindDotnetWorkspaceTests(unittest.TestCase):
    def setUp(self):
        self.tmp_root = tempfile.mkdtemp(prefix="sonar_lite_test_")
        self.addCleanup(shutil.rmtree, self.tmp_root, ignore_errors=True)

    def test_finds_csproj_in_same_directory(self):
        csproj = os.path.join(self.tmp_root, "Proj.csproj")
        open(csproj, "w", encoding="utf-8").close()
        self.assertEqual(sonar_lite._find_dotnet_workspace(self.tmp_root), csproj)

    def test_walks_upward_past_nested_directories(self):
        csproj = os.path.join(self.tmp_root, "Proj.csproj")
        open(csproj, "w", encoding="utf-8").close()
        nested = os.path.join(self.tmp_root, "Controllers", "Sub")
        os.makedirs(nested)
        self.assertEqual(sonar_lite._find_dotnet_workspace(nested), csproj)

    def test_falls_back_to_sln_when_no_csproj(self):
        sln = os.path.join(self.tmp_root, "Solution.sln")
        open(sln, "w", encoding="utf-8").close()
        nested = os.path.join(self.tmp_root, "src", "Proj")
        os.makedirs(nested)
        self.assertEqual(sonar_lite._find_dotnet_workspace(nested), sln)

    def test_prefers_csproj_over_sln_at_same_level(self):
        open(os.path.join(self.tmp_root, "Solution.sln"), "w", encoding="utf-8").close()
        csproj = os.path.join(self.tmp_root, "Proj.csproj")
        open(csproj, "w", encoding="utf-8").close()
        self.assertEqual(sonar_lite._find_dotnet_workspace(self.tmp_root), csproj)

    def test_returns_none_when_bounded_by_git_root(self):
        os.makedirs(os.path.join(self.tmp_root, ".git"))
        nested = os.path.join(self.tmp_root, "src", "Proj")
        os.makedirs(nested)
        self.assertIsNone(sonar_lite._find_dotnet_workspace(nested))


class RunDotnetFormatTests(unittest.TestCase):
    def setUp(self):
        # Foo.cs lives in Controllers/, one level below MyProject.csproj, mirroring a real
        # ASP.NET layout where the target file is nested below its project's directory.
        self.tmp_root = tempfile.mkdtemp(prefix="sonar_lite_test_")
        self.addCleanup(shutil.rmtree, self.tmp_root, ignore_errors=True)
        self.project_dir = os.path.join(self.tmp_root, "MyProject")
        self.controllers_dir = os.path.join(self.project_dir, "Controllers")
        os.makedirs(self.controllers_dir)
        self.csproj_path = os.path.join(self.project_dir, "MyProject.csproj")
        open(self.csproj_path, "w", encoding="utf-8").close()
        self.cs_file = os.path.join(self.controllers_dir, "Foo.cs")
        open(self.cs_file, "w", encoding="utf-8").close()

    def test_parses_report_json(self):
        report_payload = [
            {
                "FilePath": self.cs_file,
                "FileChanges": [
                    {"LineNumber": 5, "CharNumber": 9, "DiagnosticId": "S1481", "FormatDescription": "Unused local variable."}
                ],
            }
        ]

        def fake_run(cmd, **kwargs):
            report_dir = cmd[cmd.index("--report") + 1]
            with open(os.path.join(report_dir, "format-report.json"), "w", encoding="utf-8") as f:
                json.dump(report_payload, f)
            return subprocess.CompletedProcess(args=cmd, returncode=1, stdout="", stderr="")

        with patch("sonar_lite.subprocess.run", side_effect=fake_run):
            issues = sonar_lite.run_dotnet_format(self.cs_file)

        self.assertEqual(len(issues), 1)
        self.assertEqual(issues[0].rule_id, "S1481")
        self.assertEqual(issues[0].message, "Unused local variable.")
        self.assertEqual(issues[0].line, 5)
        self.assertEqual(issues[0].column, 9)

    def test_missing_report_returns_no_issues(self):
        with patch("sonar_lite.subprocess.run", return_value=subprocess.CompletedProcess(args=[], returncode=0, stdout="", stderr="")):
            issues = sonar_lite.run_dotnet_format(self.cs_file)
        self.assertEqual(issues, [])

    def test_tool_not_found_raises(self):
        with patch("sonar_lite.subprocess.run", side_effect=FileNotFoundError("dotnet not found")):
            with self.assertRaises(sonar_lite.ToolUnavailableError):
                sonar_lite.run_dotnet_format(self.cs_file)

    def test_passes_discovered_project_and_cwd_set_to_its_directory(self):
        completed = subprocess.CompletedProcess(args=[], returncode=0, stdout="", stderr="")
        with patch("sonar_lite.subprocess.run", return_value=completed) as mock_run:
            sonar_lite.run_dotnet_format(self.cs_file)
        called_args, kwargs = mock_run.call_args[0][0], mock_run.call_args[1]
        self.assertEqual(kwargs["cwd"], self.project_dir)
        self.assertIn(self.csproj_path, called_args)
        self.assertEqual(called_args[called_args.index("--include") + 1], os.path.join("Controllers", "Foo.cs"))

    def test_no_workspace_found_raises_without_invoking_dotnet(self):
        no_project_dir = os.path.join(self.tmp_root, "no_project")
        os.makedirs(no_project_dir)
        os.makedirs(os.path.join(self.tmp_root, ".git"))
        orphan_file = os.path.join(no_project_dir, "Orphan.cs")
        open(orphan_file, "w", encoding="utf-8").close()

        with patch("sonar_lite.subprocess.run") as mock_run:
            with self.assertRaises(sonar_lite.ToolUnavailableError) as ctx:
                sonar_lite.run_dotnet_format(orphan_file)
        mock_run.assert_not_called()
        self.assertIn("no .csproj or .sln found", str(ctx.exception))

    def test_missing_project_with_no_report_raises(self):
        completed = subprocess.CompletedProcess(
            args=[], returncode=1, stdout="", stderr="Could not find a MSBuild project file or solution file."
        )
        with patch("sonar_lite.subprocess.run", return_value=completed):
            with self.assertRaises(sonar_lite.ToolUnavailableError) as ctx:
                sonar_lite.run_dotnet_format(self.cs_file)
        self.assertIn("MSBuild project file", str(ctx.exception))

    def test_report_dir_cleaned_up(self):
        captured_dir = {}

        def fake_run(cmd, **kwargs):
            report_dir = cmd[cmd.index("--report") + 1]
            captured_dir["path"] = report_dir
            return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="", stderr="")

        with patch("sonar_lite.subprocess.run", side_effect=fake_run):
            sonar_lite.run_dotnet_format(self.cs_file)

        self.assertFalse(os.path.exists(captured_dir["path"]))


class FormatMarkdownTests(unittest.TestCase):
    def test_groups_identical_message_and_rule(self):
        issues = [
            sonar_lite.Issue(message="Identical conditions.", rule_id="sonarjs/no-identical-conditions", path="a.ts", line=1, column=1, scope="Method `foo`"),
            sonar_lite.Issue(message="Identical conditions.", rule_id="sonarjs/no-identical-conditions", path="a.ts", line=20, column=2, scope="Method `bar`"),
            sonar_lite.Issue(message="Other issue.", rule_id="sonarjs/other", path="a.ts", line=5, column=1, scope="Class `A`"),
        ]
        output = sonar_lite.format_markdown(issues)
        self.assertEqual(output.count("### ISSUE:"), 2)
        self.assertIn("### ISSUE: Identical conditions. (sonarjs/no-identical-conditions)", output)
        self.assertIn("- **Loc**: a.ts:1:1 | **Scope**: Method `foo`", output)
        self.assertIn("- **Loc**: a.ts:20:2 | **Scope**: Method `bar`", output)
        self.assertIn("### ISSUE: Other issue. (sonarjs/other)", output)
        self.assertNotIn("---", output)
        self.assertNotIn("  \n", output)


class DetectScopeTests(unittest.TestCase):
    def _write_temp(self, suffix, content):
        fd, path = tempfile.mkstemp(suffix=suffix)
        with os.fdopen(fd, "w") as f:
            f.write(content)
        self.addCleanup(os.remove, path)
        return path

    def test_js_function_scope(self):
        path = self._write_temp(".js", "function calculateTotal(items) {\n  return items.length;\n}\n")
        self.assertEqual(sonar_lite.detect_scope(path, 2, "ts_js"), "Method `calculateTotal`")

    def test_ts_class_scope(self):
        path = self._write_temp(".ts", "class OrderService {\n  compute() {\n    return 1;\n  }\n}\n")
        self.assertEqual(sonar_lite.detect_scope(path, 3, "ts_js"), "Method `compute`")

    def test_js_variable_scope(self):
        path = self._write_temp(".js", "const total = items.reduce((a, b) => a + b, 0);\n")
        self.assertEqual(sonar_lite.detect_scope(path, 1, "ts_js"), "Variable `total`")

    def test_csharp_method_scope(self):
        path = self._write_temp(".cs", "public class Foo {\n    public int Compute(int x) {\n        return x + 1;\n    }\n}\n")
        self.assertEqual(sonar_lite.detect_scope(path, 3, "csharp"), "Method `Compute`")

    def test_no_enclosing_declaration_falls_back(self):
        path = self._write_temp(".js", "\n\n\n")
        self.assertEqual(sonar_lite.detect_scope(path, 2, "ts_js"), "Block Scope")

    def test_if_statement_not_mistaken_for_method(self):
        path = self._write_temp(
            ".js",
            "function pickBranch(x) {\n  if (x > 5) {\n    return 'big';\n  }\n  return 'small';\n}\n",
        )
        self.assertEqual(sonar_lite.detect_scope(path, 2, "ts_js"), "Method `pickBranch`")


class MainExitCodeTests(unittest.TestCase):
    def _write_temp(self, suffix):
        fd, path = tempfile.mkstemp(suffix=suffix)
        os.close(fd)
        self.addCleanup(os.remove, path)
        return path

    def test_unrecognized_extension_exits_zero_silently(self):
        path = self._write_temp(".txt")
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = sonar_lite.main(["sonar_lite.py", path])
        self.assertEqual(code, 0)
        self.assertEqual(buf.getvalue(), "")

    def test_missing_file_exits_zero(self):
        code = sonar_lite.main(["sonar_lite.py", "/nonexistent/path.ts"])
        self.assertEqual(code, 0)

    def test_no_args_exits_zero(self):
        code = sonar_lite.main(["sonar_lite.py"])
        self.assertEqual(code, 0)

    def test_clean_file_exits_zero_silently(self):
        path = self._write_temp(".ts")
        buf = io.StringIO()
        with patch("sonar_lite.run_eslint", return_value=[]):
            with redirect_stdout(buf):
                code = sonar_lite.main(["sonar_lite.py", path])
        self.assertEqual(code, 0)
        self.assertEqual(buf.getvalue(), "")

    def test_dirty_file_exits_one_with_markdown(self):
        path = self._write_temp(".ts")
        issue = sonar_lite.Issue(message="Identical conditions.", rule_id="sonarjs/x", path=path, line=1, column=1)
        buf = io.StringIO()
        with patch("sonar_lite.run_eslint", return_value=[issue]):
            with patch("sonar_lite.detect_scope", return_value="Block Scope"):
                with redirect_stdout(buf):
                    code = sonar_lite.main(["sonar_lite.py", path])
        self.assertEqual(code, 1)
        self.assertIn("### ISSUE: Identical conditions. (sonarjs/x)", buf.getvalue())

    def test_eslint_unavailable_prints_setup_instructions_and_exits_one(self):
        path = self._write_temp(".ts")
        buf = io.StringIO()
        with patch("sonar_lite.run_eslint", side_effect=sonar_lite.ToolUnavailableError("npx missing")):
            with redirect_stdout(buf):
                code = sonar_lite.main(["sonar_lite.py", path])
        self.assertEqual(code, 1)
        output = buf.getvalue()
        self.assertIn("### SETUP REQUIRED: ESLint + eslint-plugin-sonarjs not available for this repo", output)
        self.assertIn("npm install --save-dev eslint eslint-plugin-sonarjs", output)
        self.assertIn(f"edit {path} again", output)
        self.assertIn("Underlying error: npx missing", output)

    def test_dotnet_unavailable_prints_setup_instructions_and_exits_one(self):
        path = self._write_temp(".cs")
        buf = io.StringIO()
        with patch("sonar_lite.run_dotnet_format", side_effect=sonar_lite.ToolUnavailableError("dotnet missing")):
            with redirect_stdout(buf):
                code = sonar_lite.main(["sonar_lite.py", path])
        self.assertEqual(code, 1)
        output = buf.getvalue()
        self.assertIn("### SETUP REQUIRED: .NET SDK + SonarAnalyzer.CSharp not available for this repo", output)
        self.assertIn("dotnet add <project>.csproj package SonarAnalyzer.CSharp", output)
        self.assertIn(f"edit {path} again", output)
        self.assertIn("Underlying error: dotnet missing", output)


if __name__ == "__main__":
    unittest.main()
