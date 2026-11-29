"""Wire the real clients, stores and workflow together."""
from __future__ import annotations

from dataclasses import dataclass

from prism.config import Settings, get_settings
from prism.integrations.claude_client import ClaudeClient
from prism.integrations.github_client import GitHubClient
from prism.orchestration.workflow import ReviewWorkflow
from prism.persistence.run_repository import RunRepository
from prism.persistence.trace_logger import TraceLogger
from prism.services.services import ApprovalService, ReviewService, TraceService


@dataclass
class Services:
    review: ReviewService
    approval: ApprovalService
    trace: TraceService
    claude: ClaudeClient
    github: GitHubClient
    runs: RunRepository
    traces: TraceLogger


def build_services(settings: Settings | None = None) -> Services:
    s = settings or get_settings()
    runs = RunRepository(s.db_path)
    traces = TraceLogger(s.trace_dir)
    github = GitHubClient(s.github_token, s.github_owner, s.github_repo)
    claude = ClaudeClient(s.anthropic_api_key, s.claude_model, s.claude_temperature, s.claude_effort)
    workflow = ReviewWorkflow(claude, traces, github=github, run_token_budget=s.run_token_budget,
                              chunk_token_limit=s.chunk_token_limit, workspace_root=s.workspace_dir)
    return Services(
        review=ReviewService(github, runs, traces, workflow),
        approval=ApprovalService(github, runs, traces),
        trace=TraceService(runs, traces),
        claude=claude, github=github, runs=runs, traces=traces,
    )
