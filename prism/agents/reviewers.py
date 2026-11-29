"""ReviewerAgent and its four specialists.

Each agent runs its tools on the changed files, then sends its hunks plus the tool
output to Claude and asks for JSON findings only. Parsing and schema validation are
done by the Orchestrator, which owns the REVISE/ESCALATE rules.
"""
from __future__ import annotations

import json
from pathlib import Path

from prism.domain import Hunk, ToolResult
from prism.integrations.claude_client import ClaudeClient, Completion
from prism.tools.adapters import (
    BanditAdapter,
    PerformanceHeuristicsAdapter,
    PytestCoverageAdapter,
    RadonAdapter,
    RuffAdapter,
    ToolAdapter,
)

OUTPUT_CONTRACT = """\
Respond with JSON only, no prose and no code fences, in exactly this shape:
{"findings": [{"file": "<path as shown>", "line": <new-file line number>, "severity": "high" | "medium" | "low",
  "evidence": "<code copied verbatim from that line>", "message": "<what is wrong and how to fix it, 1-2 sentences>",
  "tool_ref": "<tool_ref of the tool issue that supports this finding, or null>"}]}

Rules:
- Report only problems in lines added by this PR (lines marked "+"). Use the new-file line number printed at the left.
- `evidence` must be the exact source text of the reported line (without the line number or the "+" marker).
- One finding per distinct problem. Do not report style nits, naming of tests, or issues outside your specialty.
- Tool output can be noisy: keep a tool issue only if the code shows a real problem. You may also report problems no tool found.
- If there is nothing in your specialty worth reporting, return {"findings": []}.
"""


class ReviewerAgent:
    name = "reviewer"
    category = "security"
    specialty = ""

    def __init__(self, claude: ClaudeClient, tools: list[ToolAdapter] | None = None):
        self.claude = claude
        self.tools = tools if tools is not None else self.default_tools()

    def default_tools(self) -> list[ToolAdapter]:
        return []

    def wants(self, hunk: Hunk) -> bool:
        """Routing rule: does this hunk need this reviewer?"""
        return hunk.file.endswith(".py") and not is_test_file(hunk.file)

    def system_prompt(self) -> str:
        return (f"You are the {self.name} on PRism, a code review team for Python pull requests. "
                f"Your specialty is {self.category.replace('_', ' ')}: {self.specialty}\n\n{OUTPUT_CONTRACT}")

    def run_tools(self, files: list[str], workdir: Path | None, changed: dict[str, set[int]]) -> list[ToolResult]:
        if workdir is None:
            return [ToolResult(tool_name=t.tool_name, error="no workspace available") for t in self.tools]
        return [tool.run(files, workdir, changed) for tool in self.tools]

    def build_prompt(self, hunks: list[Hunk], tool_results: list[ToolResult], pr_title: str = "",
                     feedback: str | None = None) -> str:
        files = sorted({h.file for h in hunks})
        parts = [f"Pull request: {pr_title}".strip(), "", "Changed hunks (new-file line numbers on the left):"]
        for h in hunks:
            parts += [f"\n### {h.file} (lines {h.start_line}-{h.end_line})", h.numbered()]
        parts.append("\nTool output for these files:")
        for r in tool_results:
            if r.error:
                parts.append(f"- {r.tool_name}: unavailable ({r.error}). Review without it and leave tool_ref null.")
                continue
            relevant = [i for i in r.issues if i.get("file") in files or i.get("file") == "(suite)"]
            parts.append(f"- {r.tool_name}: {json.dumps(relevant) if relevant else 'no issues'}")
        if feedback:
            parts += ["", "Your previous answer was not accepted:", feedback,
                      "Answer again following the rules exactly."]
        return "\n".join(parts)

    def review(self, hunks: list[Hunk], tool_results: list[ToolResult], pr_title: str = "",
               feedback: str | None = None) -> tuple[Completion, str]:
        prompt = self.build_prompt(hunks, tool_results, pr_title, feedback)
        return self.claude.complete(self.system_prompt(), prompt), prompt


def is_test_file(path: str) -> bool:
    name = Path(path).name
    return path.startswith("tests/") or "/tests/" in path or name.startswith("test_") or name.endswith("_test.py")


class SecurityAgent(ReviewerAgent):
    name = "SecurityAgent"
    category = "security"
    specialty = ("injection (SQL, shell, template), unsafe deserialization (pickle, yaml.load), hard-coded secrets, "
                 "missing authentication or authorization checks, path traversal, weak crypto. Severity: exploitable "
                 "issues are high.")

    def default_tools(self):
        return [BanditAdapter()]


class MaintainabilityAgent(ReviewerAgent):
    name = "MaintainabilityAgent"
    category = "maintainability"
    specialty = ("code that is hard to read or change: deep nesting, duplicated code, very long functions, dead or "
                 "unreachable code, unclear names, high cyclomatic complexity. Not security, tests or speed.")

    def default_tools(self):
        return [RuffAdapter(), RadonAdapter()]


class TestAgent(ReviewerAgent):
    name = "TestAgent"
    category = "test_quality"
    specialty = ("whether the change is properly tested: new code with no tests, error branches no test exercises, "
                 "tests with no assertions, tests that can never fail. Use the coverage output: it lists changed "
                 "lines that no test executes. Report on the untested code line or on the weak test.")
    __test__ = False  # not a pytest class

    def default_tools(self):
        return [PytestCoverageAdapter()]

    def wants(self, hunk: Hunk) -> bool:  # test files always go to the Test Agent
        return hunk.file.endswith(".py")


class PerformanceAgent(ReviewerAgent):
    name = "PerformanceAgent"
    category = "performance"
    specialty = ("code that will be slow as data grows: database queries inside loops (N+1), quadratic algorithms, "
                 "repeated file or network reads, loading unbounded result sets into memory.")

    def default_tools(self):
        return [RadonAdapter(min_complexity=8, long_function_lines=1000), PerformanceHeuristicsAdapter()]


def default_team(claude: ClaudeClient) -> list[ReviewerAgent]:
    return [SecurityAgent(claude), MaintainabilityAgent(claude), TestAgent(claude), PerformanceAgent(claude)]
