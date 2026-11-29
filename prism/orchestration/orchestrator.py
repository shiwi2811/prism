"""Orchestrator: route hunks, chunk large diffs, and validate agent output against the Finding schema."""
from __future__ import annotations

import json
import re

from pydantic import ValidationError

from prism.agents.reviewers import ReviewerAgent
from prism.domain import Finding, Hunk, HunkLine

_DEF = re.compile(r"^\s*(async\s+def|def|class)\s")


class OutputInvalid(ValueError):
    """Agent output that is not valid JSON or does not match the Finding schema."""


def estimate_tokens(text: str) -> int:
    """Cheap token estimate (about 4 characters per token)."""
    return len(text) // 4 + 1


class Orchestrator:
    max_revisions = 1

    def __init__(self, agents: list[ReviewerAgent], chunk_token_limit: int = 12000):
        self.agents = agents
        self.chunk_token_limit = chunk_token_limit
        self.routing_rules = {a.name: a.wants for a in agents}

    # -------------------------------------------------------------- routing
    def route(self, hunks: list[Hunk]) -> dict[str, list[Hunk]]:
        """Which hunks each reviewer needs (test files always go to the Test Agent)."""
        return {name: [h for h in hunks if wants(h)] for name, wants in self.routing_rules.items()}

    # -------------------------------------------------------------- chunking (FR-05)
    def chunk(self, hunks: list[Hunk]) -> list[list[Hunk]]:
        """Group hunks by file into chunks under the token limit; split oversized hunks by function."""
        pieces: list[Hunk] = []
        for h in hunks:
            pieces += self._split_by_function(h) if estimate_tokens(h.numbered()) > self.chunk_token_limit else [h]
        chunks: list[list[Hunk]] = []
        current: list[Hunk] = []
        size = 0
        for piece in sorted(pieces, key=lambda h: (h.file, h.start_line)):
            cost = estimate_tokens(piece.numbered())
            new_file = bool(current) and current[-1].file != piece.file
            if current and (size + cost > self.chunk_token_limit or (new_file and size > self.chunk_token_limit // 2)):
                chunks.append(current)
                current, size = [], 0
            current.append(piece)
            size += cost
        if current:
            chunks.append(current)
        return chunks

    def _split_by_function(self, hunk: Hunk) -> list[Hunk]:
        groups: list[list[HunkLine]] = [[]]
        size = 0
        for ln in hunk.lines:
            starts_def = _DEF.match(ln.text) is not None
            if groups[-1] and (starts_def or size > self.chunk_token_limit) and size > 0:
                groups.append([])
                size = 0
            groups[-1].append(ln)
            size += estimate_tokens(ln.text)
        out = []
        for g in groups:
            numbers = [ln.new_line for ln in g if ln.new_line]
            if not numbers:
                continue
            out.append(Hunk(file=hunk.file, start_line=min(numbers), end_line=max(numbers),
                            code="\n".join(f"{ln.kind}{ln.text}" for ln in g), lines=g))
        return out or [hunk]

    # -------------------------------------------------------------- validation (FR-07)
    @staticmethod
    def validate(output: str, agent: ReviewerAgent) -> list[Finding]:
        """Parse an agent's answer; the agent name and category are set from the agent itself."""
        return [to_finding(item, index, agent=agent.name, category=agent.category)
                for index, item in enumerate(extract_findings(output))]


def extract_findings(output: str) -> list[dict]:
    """Return the raw `findings` list from a JSON answer, or raise OutputInvalid."""
    text = (output or "").strip()
    if not text:
        raise OutputInvalid("empty output")
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z]*\s*|\s*```$", "", text)
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        raise OutputInvalid("no JSON object found in the output")
    try:
        data = json.loads(text[start:end + 1])
    except json.JSONDecodeError as exc:
        raise OutputInvalid(f"invalid JSON: {exc.msg} at position {exc.pos}") from exc
    if not isinstance(data, dict) or not isinstance(data.get("findings"), list):
        raise OutputInvalid('top-level object must be {"findings": [...]}')
    for index, item in enumerate(data["findings"]):
        if not isinstance(item, dict):
            raise OutputInvalid(f"findings[{index}] is not an object")
    return data["findings"]


def to_finding(item: dict, index: int, agent: str, category: str | None = None) -> Finding:
    data = {**item, "agent": agent, "verified": False}
    if category is not None:
        data["category"] = category
    try:
        return Finding.model_validate(data)
    except ValidationError as exc:
        problems = "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors())
        raise OutputInvalid(f"findings[{index}] does not match the Finding schema: {problems}") from exc
