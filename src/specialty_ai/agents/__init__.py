from __future__ import annotations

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
    s = settings or get_settings()
    index = HybridIndex(load_corpus(s.guidelines_dir, s.wordings_dir))
    return UnderwritingService(
        RulesEngine(load_rules(s.rules_file)), index, policy_admin or InMemoryPolicyAdmin(),
        llm=get_llm(s.llm_provider, s.llm_model),
        audit=AuditLog(s.db("audit") if persistent else ":memory:"),
        kill_switch=KillSwitch(s.var_dir / "KILL_SWITCH"),
        checkpoint_path=str(s.db("checkpoints")) if persistent else ":memory:",
    )


__all__ = [
    "AGENTS", "HUMAN_ROLES", "AuditLog", "FlakyPolicyAdmin", "InMemoryPolicyAdmin", "KillSwitch", "KillSwitchEngaged",
    "PermissionDenied", "PolicyAdmin", "ToolRegistry", "UnderwritingService", "build_service",
]
