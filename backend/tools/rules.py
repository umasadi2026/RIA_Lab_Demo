"""Exact V1.0 rule lookup and potential exposure in USD cents."""
import json
import re
from dataclasses import dataclass
from ._instrument import _observed
from typing import Literal

from .sources import resolve_source

_REGISTRY = "configuration/business_rules.json"


@dataclass(frozen=True)
class Rule:
    id: str
    name: str
    condition: str
    action: str
    version: str
    source: str = "data/registries/business_rules.json"


@dataclass(frozen=True)
class RuleResult:
    status: Literal["ok", "invalid_input", "not_found", "technical_failure"]
    rules: tuple[Rule, ...] = ()
    error: str | None = None


@_observed
def get_payer_rules(rule_id: str | None = None) -> RuleResult:
    """Omit the ID to list the registry in source order."""
    if rule_id is not None and (
        type(rule_id) is not str or not re.fullmatch(r"BR[0-9]{2}", rule_id)
    ):
        return RuleResult("invalid_input", error="invalid_rule_id")
    try:
        registry = json.loads(resolve_source(_REGISTRY).read_text(encoding="utf-8"))
        if registry["version"] != "1.0" or not isinstance(registry["rules"], list):
            raise ValueError
        rules = tuple(Rule(**entry, version=registry["version"])
                      for entry in registry["rules"])
        if not rules or len({rule.id for rule in rules}) != len(rules):
            raise ValueError
        for rule in rules:
            if not re.fullmatch(r"BR[0-9]{2}", rule.id) or not all(
                isinstance(value, str) and value.strip()
                for value in (rule.name, rule.condition, rule.action)
            ):
                raise ValueError
    except OSError:
        return RuleResult("technical_failure", error="registry_unavailable")
    except (KeyError, TypeError, ValueError):
        return RuleResult("technical_failure", error="invalid_registry")
    if rule_id is not None:
        rules = tuple(rule for rule in rules if rule.id == rule_id)
    return RuleResult("ok", rules) if rules else RuleResult("not_found")


@dataclass(frozen=True)
class Exposure:
    status: Literal["ok", "missing_input", "invalid_input"]
    potential_exposure_cents: int | None = None
    currency: str = "USD"


@_observed
def calculate_exposure(expected_payment_cents: int | None,
                       paid_amount_cents: int | None) -> Exposure:
    """V1.0 exposure_formula. BR02 eligibility and collections are separate."""
    amounts = (expected_payment_cents, paid_amount_cents)
    if any(x is not None and (type(x) is not int or x < 0) for x in amounts):
        return Exposure("invalid_input")
    if expected_payment_cents is None or paid_amount_cents is None:
        return Exposure("missing_input")
    return Exposure("ok", max(0, expected_payment_cents - paid_amount_cents))
