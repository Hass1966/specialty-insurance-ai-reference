from __future__ import annotations

from typing import Any

from ..config import Settings, get_settings
from ..rag.chunker import load_corpus
from ..rag.generator import get_llm
from ..rag.index import HybridIndex
from ..rules.underwriting import RulesEngine, load_rules
from .governance import (
    AGENTS,
    HUMAN_ROLES,
    AuditLog,
    KillSwitch,
    KillSwitchEngaged,
    PermissionDenied,
    ToolRegistry,
)
from .policy_admin import FlakyPolicyAdmin, InMemoryPolicyAdmin, PolicyAdmin
from .underwriting import UnderwritingService


def build_service(settings: Settings | None = None, policy_admin: PolicyAdmin | None = None,
                  persistent: bool = False) -> UnderwritingService:
    """Local by default. With SAI_DATABASE_URL set, checkpoints and the audit log live in PostgreSQL
    (Aurora on AWS), shared by every task; with SAI_KILL_SWITCH_PARAM set, the kill switch is an SSM
    parameter, so one change stops every task."""
    s = settings or get_settings()
    index = HybridIndex(load_corpus(s.guidelines_dir, s.wordings_dir))
    audit: Any = AuditLog(s.db("audit") if persistent else ":memory:")
    checkpointer = None
    if s.database_url:
        from ..cloud.postgres import PostgresAuditLog, connect
        from ..cloud.postgres import checkpointer as pg_checkpointer

        pool = connect(s.database_url)
        audit, checkpointer = PostgresAuditLog(pool), pg_checkpointer(pool)
    kill: Any = KillSwitch(s.var_dir / "KILL_SWITCH")
    if s.kill_switch_param:
        from ..cloud.aws import SsmKillSwitch

        kill = SsmKillSwitch(s.kill_switch_param)
    return UnderwritingService(
        RulesEngine(load_rules(s.rules_file)), index, policy_admin or InMemoryPolicyAdmin(),
        llm=get_llm(s.llm_provider, s.llm_model), audit=audit, kill_switch=kill, checkpointer=checkpointer,
        checkpoint_path=str(s.db("checkpoints")) if persistent else ":memory:",
    )


__all__ = [
    "AGENTS", "HUMAN_ROLES", "AuditLog", "FlakyPolicyAdmin", "InMemoryPolicyAdmin", "KillSwitch", "KillSwitchEngaged",
    "PermissionDenied", "PolicyAdmin", "ToolRegistry", "UnderwritingService", "build_service",
]
