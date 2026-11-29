"""ToolAdapters: run one analysis tool on the changed files and parse its output.

Every adapter returns a ToolResult. A crash or timeout never raises: it returns a
ToolResult with `error` set, and the agent reviews the code without that tool
(UC-01-02 exception 2).
"""
from __future__ import annotations

import ast
import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path

from prism.domain import ToolResult
from prism.persistence.redact import redact_text

PY = sys.executable
TIMEOUT = 180


def _run(cmd: list[str], cwd: Path, timeout: int = TIMEOUT) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=timeout)


class ToolAdapter:
    tool_name = "tool"

    def run(self, files: list[str], workdir: Path, changed: dict[str, set[int]] | None = None) -> ToolResult:
        py_files = [f for f in files if f.endswith(".py") and (Path(workdir) / f).exists()]
        if not py_files:
            return ToolResult(tool_name=self.tool_name, raw_output="no Python files to analyse")
        try:
            return self._run(py_files, Path(workdir), changed or {})
        except subprocess.TimeoutExpired:
            return ToolResult(tool_name=self.tool_name, error=f"{self.tool_name} timed out after {TIMEOUT}s")
        except Exception as exc:  # noqa: BLE001 - any tool failure is reported, not raised
            return ToolResult(tool_name=self.tool_name, error=redact_text(f"{self.tool_name} crashed: {exc!r}"))

    def _run(self, files: list[str], workdir: Path, changed: dict[str, set[int]]) -> ToolResult:
        raise NotImplementedError


class BanditAdapter(ToolAdapter):
    tool_name = "bandit"

    def _run(self, files, workdir, changed):
        proc = _run([PY, "-m", "bandit", "-f", "json", "-q", "-s", "B101", *files], workdir)
        data = json.loads(proc.stdout or "{}")
        issues = [
            {"file": r["filename"].removeprefix("./"), "line": r["line_number"], "code": r["test_id"],
             "severity": r["issue_severity"].lower(), "message": r["issue_text"], "tool_ref": f"bandit:{r['test_id']}"}
            for r in data.get("results", [])
        ]
        return ToolResult(tool_name=self.tool_name, raw_output=json.dumps(issues)[:6000], issues=issues)


class RuffAdapter(ToolAdapter):
    tool_name = "ruff"
    rules = "F,B,C90,PLR,SIM,E722"

    def _run(self, files, workdir, changed):
        proc = _run([PY, "-m", "ruff", "check", "--isolated", "--no-cache", "--output-format", "json",
                     "--select", self.rules, "--ignore", "PLR2004", *files], workdir)
        data = json.loads(proc.stdout or "[]")
        issues = []
        for r in data:
            path = Path(r["filename"])
            rel = str(path.relative_to(workdir.resolve())) if path.is_absolute() else str(path)
            issues.append({"file": rel, "line": r["location"]["row"], "code": r["code"], "message": r["message"],
                           "tool_ref": f"ruff:{r['code']}"})
        return ToolResult(tool_name=self.tool_name, raw_output=json.dumps(issues)[:6000], issues=issues)


class RadonAdapter(ToolAdapter):
    """Cyclomatic complexity per function (blocks of rank B or worse, or long functions)."""

    tool_name = "radon"

    def __init__(self, min_complexity: int = 6, long_function_lines: int = 40):
        self.min_complexity = min_complexity
        self.long_function_lines = long_function_lines

    def _run(self, files, workdir, changed):
        proc = _run([PY, "-m", "radon", "cc", "-j", "-s", *files], workdir)
        data = json.loads(proc.stdout or "{}")
        issues = []
        for file, blocks in data.items():
            if not isinstance(blocks, list):
                continue
            for b in blocks:
                length = b.get("endline", b["lineno"]) - b["lineno"] + 1
                if b["complexity"] >= self.min_complexity or length >= self.long_function_lines:
                    issues.append({"file": file, "line": b["lineno"], "end_line": b.get("endline"), "code": f"CC-{b['rank']}",
                                   "message": f"{b['type']} {b['name']}: complexity {b['complexity']} (rank {b['rank']}), {length} lines",
                                   "tool_ref": f"radon:{b['name']}"})
        return ToolResult(tool_name=self.tool_name, raw_output=json.dumps(issues)[:6000], issues=issues)


class PytestCoverageAdapter(ToolAdapter):
    """Runs the PR branch's test suite under coverage.py and reports changed lines no test executes.

    Also runs a small static check on changed test functions: tests with no assert / pytest.raises,
    and assertions swallowed by `except AssertionError`.
    """

    tool_name = "pytest-coverage"

    def _run(self, files, workdir, changed):
        with tempfile.TemporaryDirectory() as tmp:
            cov_json = Path(tmp) / "coverage.json"
            data_file = Path(tmp) / ".coverage"
            env_cmd = [PY, "-m", "coverage", "run", f"--data-file={data_file}", "--branch", "--source=.",
                       "-m", "pytest", "-q", "-p", "no:cacheprovider", "-x", "--no-header"]
            proc = _run(env_cmd, workdir)
            summary = (proc.stdout.strip().splitlines() or [""])[-1]
            _run([PY, "-m", "coverage", "json", f"--data-file={data_file}", "-o", str(cov_json)], workdir)
            cov = json.loads(cov_json.read_text()) if cov_json.exists() else {"files": {}}
        issues = [{"file": "(suite)", "line": 0, "code": "pytest", "message": f"test run: {summary}", "tool_ref": "pytest"}]
        for file in files:
            if self._is_test(file):
                continue
            fcov = cov.get("files", {}).get(file)
            missing = set(fcov.get("missing_lines", [])) if fcov else set()
            want = changed.get(file, set())
            uncovered = sorted(want & missing) if fcov else sorted(want)
            for start, end in _ranges(uncovered):
                issues.append({"file": file, "line": start, "end_line": end, "code": "uncovered",
                               "message": f"changed lines {start}-{end} are not executed by any test",
                               "tool_ref": "coverage:uncovered"})
        for file in files:
            if self._is_test(file):
                issues += _test_smells(workdir / file, file, changed.get(file))
        return ToolResult(tool_name=self.tool_name, raw_output=json.dumps(issues)[:6000], issues=issues)

    @staticmethod
    def _is_test(file: str) -> bool:
        name = Path(file).name
        return file.startswith("tests/") or name.startswith("test_") or name.endswith("_test.py")


def _ranges(lines: list[int]):
    start = prev = None
    for n in lines:
        if start is None:
            start = prev = n
        elif n == prev + 1:
            prev = n
        else:
            yield start, prev
            start = prev = n
    if start is not None:
        yield start, prev


def _test_smells(path: Path, rel: str, changed_lines: set[int] | None) -> list[dict]:
    try:
        tree = ast.parse(path.read_text())
    except (SyntaxError, OSError):
        return []
    issues = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.FunctionDef) or not node.name.startswith("test"):
            continue
        span = set(range(node.lineno, (node.end_lineno or node.lineno) + 1))
        if changed_lines is not None and not span & changed_lines:
            continue
        has_assert = any(isinstance(n, ast.Assert) for n in ast.walk(node))
        has_raises = any(isinstance(n, ast.Attribute) and n.attr in ("raises", "warns") for n in ast.walk(node))
        if not has_assert and not has_raises:
            issues.append({"file": rel, "line": node.lineno, "code": "no-assert",
                           "message": f"{node.name} contains no assertion", "tool_ref": "testsmell:no-assert"})
        for handler in (n for n in ast.walk(node) if isinstance(n, ast.ExceptHandler)):
            names = ast.dump(handler.type) if handler.type else ""
            if "AssertionError" in names or handler.type is None:
                issues.append({"file": rel, "line": handler.lineno, "code": "swallowed-assert",
                               "message": f"{node.name} catches AssertionError, so the test cannot fail",
                               "tool_ref": "testsmell:swallowed-assert"})
    return issues


class PerformanceHeuristicsAdapter(ToolAdapter):
    """AST heuristics: query in loop, nested loops, file reads per call, unbounded fetchall."""

    tool_name = "perf-heuristics"
    QUERY_ATTRS = {"execute", "executemany", "query", "fetchone", "fetchall"}
    LIMIT = re.compile(r"\bLIMIT\b", re.I)

    def _run(self, files, workdir, changed):
        issues = []
        for file in files:
            try:
                tree = ast.parse((workdir / file).read_text())
            except (SyntaxError, OSError):
                continue
            issues += self._scan(tree, file)
        if changed:
            issues = [i for i in issues if i["file"] not in changed or i["line"] in _near(changed[i["file"]])]
        return ToolResult(tool_name=self.tool_name, raw_output=json.dumps(issues)[:6000], issues=issues)

    def _scan(self, tree: ast.AST, file: str) -> list[dict]:
        issues: list[dict] = []
        loops = (ast.For, ast.While, ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp, ast.AsyncFor)

        def visit(node, loop_depth, in_func):
            for child in ast.iter_child_nodes(node):
                depth = loop_depth + (1 if isinstance(child, loops) else 0)
                func = in_func or isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef))
                if isinstance(child, (ast.For, ast.While)) and loop_depth >= 1:
                    issues.append(self._issue(file, child, "nested-loop", "loop nested inside another loop (possible O(n^2))"))
                if isinstance(child, ast.Call):
                    name = child.func.attr if isinstance(child.func, ast.Attribute) else getattr(child.func, "id", "")
                    if name in ("execute", "executemany") and loop_depth >= 1:
                        issues.append(self._issue(file, child, "query-in-loop", "database query executed inside a loop"))
                    if name == "insert" and loop_depth >= 1:
                        issues.append(self._issue(file, child, "list-insert-in-loop", "list.insert inside a loop (O(n) each)"))
                    if name == "open" and in_func:
                        issues.append(self._issue(file, child, "file-read-per-call", "file opened every time this function runs"))
                    if name == "fetchall":
                        sql = _sql_of(child)
                        if sql is not None and not self.LIMIT.search(sql):
                            issues.append(self._issue(file, child, "unbounded-fetchall", "fetchall() on a query with no LIMIT"))
                if isinstance(child, ast.Compare) and loop_depth >= 2 and any(isinstance(op, (ast.In, ast.NotIn)) for op in child.ops):
                    issues.append(self._issue(file, child, "membership-in-nested-loop", "`in` test inside nested loops"))
                visit(child, depth, func)

        visit(tree, 0, False)
        return issues

    def _issue(self, file, node, code, message):
        return {"file": file, "line": node.lineno, "code": code, "message": message, "tool_ref": f"perf:{code}"}


def _sql_of(fetch_call: ast.Call) -> str | None:
    """For `<x>.execute("SQL", ...).fetchall()` return the SQL literal, else None."""
    target = fetch_call.func.value if isinstance(fetch_call.func, ast.Attribute) else None
    if isinstance(target, ast.Call) and target.args:
        first = target.args[0]
        if isinstance(first, ast.Constant) and isinstance(first.value, str):
            return first.value
        if isinstance(first, ast.JoinedStr):
            return "".join(v.value for v in first.values if isinstance(v, ast.Constant))
    return None


def _near(lines: set[int], pad: int = 3) -> set[int]:
    return {n + d for n in lines for d in range(-pad, pad + 1)}
