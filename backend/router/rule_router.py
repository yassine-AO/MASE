"""Deterministic rule-based router for MASE V2."""

import re
import unicodedata
from dataclasses import dataclass
from typing import Protocol

from backend.core.registry.catalog import (
    BRAINSTORM_ADVANCED_PLAN_ID,
    BRAINSTORM_SIMPLE_PLAN_ID,
    BRAINSTORM_STANDARD_PLAN_ID,
)
from backend.core.registry.exceptions import PlanNotFoundError
from backend.core.registry.plan_registry import PlanRegistry
from backend.router.exceptions import (
    InvalidRoutingInputError,
    RoutingConfigurationError,
    ServiceUnavailableError,
    UnknownServiceError,
)
from backend.schemas.enums import ServiceType
from backend.schemas.plan import ExecutionPlan


class Router(Protocol):
    """Minimal protocol shared by deterministic and future learned routers."""

    def route(self, service: ServiceType | str, user_input: str) -> ExecutionPlan:
        """Select a validated ExecutionPlan for the given service and user input."""
        ...


@dataclass(frozen=True)
class RoutingRule:
    """Immutable keyword-based routing rule with stable identifier and target plan."""

    rule_id: str
    plan_id: str
    keywords: tuple[str, ...]


DEFAULT_BRAINSTORM_RULE_ID = "DEFAULT_STANDARD"
DEFAULT_BRAINSTORM_PLAN_ID = BRAINSTORM_STANDARD_PLAN_ID
RESEARCH_PLAN_ID = "research.standard.v1"

# Ordered by descending priority: Advanced > Standard explicit > Simple.
BRAINSTORM_RULES: tuple[RoutingRule, ...] = (
    RoutingRule(
        rule_id="ADVANCED_EXPLICIT",
        plan_id=BRAINSTORM_ADVANCED_PLAN_ID,
        keywords=(
            "analyse approfondie",
            "en profondeur",
            "etude de faisabilite",
            "contraintes techniques",
            "analyse des risques",
            "analyse comparative",
            "in-depth analysis",
            "feasibility study",
            "risk analysis",
            "comprehensive analysis",
            "trade-offs",
        ),
    ),
    RoutingRule(
        rule_id="STANDARD_EXPLICIT",
        plan_id=BRAINSTORM_STANDARD_PLAN_ID,
        keywords=(
            "critique",
            "points faibles",
            "avantages et inconvenients",
            "weaknesses",
            "pros and cons",
        ),
    ),
    RoutingRule(
        rule_id="SIMPLE_EXPLICIT",
        plan_id=BRAINSTORM_SIMPLE_PLAN_ID,
        keywords=(
            "rapidement",
            "reponse courte",
            "resume rapide",
            "quelques idees",
            "quickly",
            "brief answer",
            "quick ideas",
            "short answer",
            "quick answer",
        ),
    ),
)

_WHITESPACE_RE = re.compile(r"\s+")


def normalize_routing_text(text: str) -> str:
    """Normalize text deterministically for keyword rule matching.

    Steps:
    1. Unicode NFKC normalization.
    2. Case folding.
    3. Accent/diacritic removal via NFD decomposition.
    4. Whitespace normalization (collapse runs to single spaces and strip).
    """
    nfkc = unicodedata.normalize("NFKC", text)
    folded = nfkc.casefold()
    nfd = unicodedata.normalize("NFD", folded)
    without_accents = "".join(
        ch for ch in nfd if unicodedata.category(ch) != "Mn"
    )
    nfc = unicodedata.normalize("NFC", without_accents)
    return _WHITESPACE_RE.sub(" ", nfc).strip()


def _build_rule_patterns(
    rules: tuple[RoutingRule, ...],
) -> tuple[tuple[str, str, tuple[re.Pattern[str], ...]], ...]:
    """Precompile word-boundary patterns for each rule in priority order."""
    compiled: list[tuple[str, str, tuple[re.Pattern[str], ...]]] = []
    for rule in rules:
        patterns = tuple(
            re.compile(r"(?<!\w)" + re.escape(normalize_routing_text(kw)) + r"(?!\w)")
            for kw in rule.keywords
        )
        compiled.append((rule.rule_id, rule.plan_id, patterns))
    return tuple(compiled)


_COMPILED_BRAINSTORM_RULES = _build_rule_patterns(BRAINSTORM_RULES)


def matching_levels(normalized_text: str) -> list[str]:
    """All matching plan IDs before priority resolves conflicts."""
    return [plan for _, plan, patterns in _COMPILED_BRAINSTORM_RULES
            if any(pattern.search(normalized_text) for pattern in patterns)]


def evaluate_brainstorm_rule(normalized_text: str) -> tuple[str, str]:
    """Evaluate ordered Brainstorm rules and return (rule_id, plan_id)."""
    for rule_id, plan_id, patterns in _COMPILED_BRAINSTORM_RULES:
        if any(pattern.search(normalized_text) for pattern in patterns):
            return rule_id, plan_id
    return DEFAULT_BRAINSTORM_RULE_ID, DEFAULT_BRAINSTORM_PLAN_ID


def _resolve_service(service: ServiceType | str) -> ServiceType:
    """Validate and normalize the requested service against ServiceType."""
    if isinstance(service, ServiceType):
        return service
    if not isinstance(service, str):
        raise InvalidRoutingInputError(
            f"Service must be a ServiceType or str, got {type(service).__name__}.",
            details={"received_type": type(service).__name__},
        )
    normalized = service.strip().lower()
    if not normalized:
        raise UnknownServiceError(
            "Service cannot be empty or whitespace.",
            details={"service": ""},
        )
    try:
        return ServiceType(normalized)
    except ValueError:
        raise UnknownServiceError(
            "Requested service is unknown.",
            details={"service_length": len(normalized)},
        ) from None


def _validate_user_input(user_input: str) -> str:
    """Validate that user_input is a non-empty string."""
    if not isinstance(user_input, str):
        raise InvalidRoutingInputError(
            f"user_input must be a str, got {type(user_input).__name__}.",
            details={"received_type": type(user_input).__name__},
        )
    if not user_input.strip():
        raise InvalidRoutingInputError(
            "user_input cannot be empty or whitespace-only.",
            details={"user_input_length": len(user_input)},
        )
    return user_input


class RuleRouter:
    """Deterministic rule-based router backed by a validated PlanRegistry."""

    _SUPPORTED_SERVICES = frozenset({ServiceType.BRAINSTORM})

    def __init__(self, plan_registry: PlanRegistry) -> None:
        if not isinstance(plan_registry, PlanRegistry):
            raise TypeError(
                f"Expected PlanRegistry instance, got {type(plan_registry).__name__}."
            )
        self._plan_registry = plan_registry

    def select_rule(self, service: ServiceType | str, user_input: str) -> tuple[str, str]:
        """Validate inputs and return the matching (rule_id, plan_id) without altering user_input."""
        resolved_service = _resolve_service(service)
        raw_prompt = _validate_user_input(user_input)

        if resolved_service == ServiceType.RESEARCH and self._plan_registry.list_plans(resolved_service):
            return "RESEARCH_STANDARD", RESEARCH_PLAN_ID
        if resolved_service == ServiceType.DOCUMENT_ANALYZER and self._plan_registry.list_plans(resolved_service):
            return "DOCUMENT_STANDARD", "document.standard.v1"

        if resolved_service not in self._SUPPORTED_SERVICES:
            raise ServiceUnavailableError(
                f"Service '{resolved_service.value}' is recognized but has no active routing policy.",
                details={"service": resolved_service.value},
            )

        normalized_prompt = normalize_routing_text(raw_prompt)
        return evaluate_brainstorm_rule(normalized_prompt)

    def route(self, service: ServiceType | str, user_input: str) -> ExecutionPlan:
        """Deterministically select and return a validated ExecutionPlan copy."""
        resolved_service = _resolve_service(service)
        rule_id, target_plan_id = self.select_rule(resolved_service, user_input)

        try:
            plan = self._plan_registry.get(target_plan_id)
        except PlanNotFoundError:
            raise RoutingConfigurationError(
                f"Routing rule '{rule_id}' selected unregistered plan '{target_plan_id}'.",
                reason="MISSING_TARGET_PLAN",
                details={
                    "rule_id": rule_id,
                    "plan_id": target_plan_id,
                    "service": resolved_service.value,
                },
            ) from None

        if plan.service != resolved_service:
            raise RoutingConfigurationError(
                f"Plan '{plan.plan_id}' belongs to service '{plan.service.value}', "
                f"expected '{resolved_service.value}'.",
                reason="SERVICE_MISMATCH",
                details={
                    "rule_id": rule_id,
                    "plan_id": plan.plan_id,
                    "expected_service": resolved_service.value,
                    "actual_service": plan.service.value,
                },
            )

        return plan
