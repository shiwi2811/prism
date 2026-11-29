from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import pytest

from prism.agents.reviewers import MaintainabilityAgent, PerformanceAgent, SecurityAgent, TestAgent
from prism.orchestration.workflow import ReviewWorkflow
from prism.persistence.run_repository import RunRepository
from prism.persistence.trace_logger import TraceLogger
from prism.services.services import ApprovalService, ReviewService, TraceService
from tests.fakes import FakeClaude, FakeGitHub


def make_agents(claude, real_tools: bool = False):
    classes = [SecurityAgent, MaintainabilityAgent, TestAgent, PerformanceAgent]
    return [cls(claude) if real_tools else cls(claude, tools=[]) for cls in classes]


@dataclass
class Stack:
    claude: FakeClaude
    github: FakeGitHub
    runs: RunRepository
    traces: TraceLogger
    workflow: ReviewWorkflow
    review: ReviewService
    approval: ApprovalService
    trace: TraceService
    tmp: Path


def build_stack(tmp_path: Path, claude: FakeClaude | None = None, github: FakeGitHub | None = None,
                real_tools: bool = False, background: bool = False, budget: int = 200_000, chunk_limit: int = 12_000) -> Stack:
    claude = claude or FakeClaude()
    github = github or FakeGitHub()
    runs = RunRepository(tmp_path / "prism.db")
    traces = TraceLogger(tmp_path / "traces")
    workflow = ReviewWorkflow(claude, traces, github=github, agents=make_agents(claude, real_tools),
                              run_token_budget=budget, chunk_token_limit=chunk_limit, workspace_root=tmp_path / "ws")
    return Stack(claude, github, runs, traces, workflow,
                 ReviewService(github, runs, traces, workflow, background=background),
                 ApprovalService(github, runs, traces), TraceService(runs, traces), tmp_path)


@pytest.fixture
def stack(tmp_path):
    return build_stack(tmp_path)
