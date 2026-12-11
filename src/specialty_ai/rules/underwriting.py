"""Deterministic underwriting rules.

Rules decide appetite, referral, pricing and authority. The LLM is only ever asked to explain a
decision that has already been made here, so a model failure can lose an explanation but never
change a decision.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from ..models import Appetite, Assessment, ClassOfBusiness, Indication, Recommendation, RuleHit, Submission


def load_rules(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text())


def _contains_any(text: str, terms: list[str]) -> str | None:
    lowered = text.lower()
    for term in terms:
        if term in lowered:
            return term
    return None


class RulesEngine:
    def __init__(self, rules: dict[str, Any]):
        self.rules = rules
        self.authority = rules["delegated_authority"]

    def assess(self, sub: Submission) -> Assessment:
        cob = sub.class_of_business.value
        cfg = self.rules[cob]
        d = sub.details

        missing = [f for f in cfg["required"] if d.get(f) in (None, "")]
        if missing:
            return Assessment(
                appetite=Appetite.INFO_REQUIRED,
                recommendation=Recommendation.REQUEST_INFO,
                missing_fields=missing,
                rule_hits=[RuleHit(rule_id=f"{cob}.required", outcome=Appetite.INFO_REQUIRED,
                                   reason=f"Missing required information: {', '.join(missing)}")],
            )

        hits: list[RuleHit] = []
        searchable = " ".join([sub.activity, str(d.get("commodity", "")), str(d.get("occupancy", "")),
                               str(d.get("industry", "")), str(d.get("profession", "")), str(d.get("routes", ""))])
        excluded = _contains_any(searchable, cfg["excluded_activities"])
        if excluded:
            hits.append(RuleHit(rule_id=f"{cob}.excluded_activity", outcome=Appetite.OUT,
                                reason=f"'{excluded}' is out of appetite"))

        hits += getattr(self, f"_rules_{cob}")(d, cfg)

        if any(h.outcome == Appetite.OUT for h in hits):
            appetite, rec = Appetite.OUT, Recommendation.DECLINE
        elif any(h.outcome == Appetite.REFER for h in hits):
            appetite, rec = Appetite.REFER, Recommendation.REFER
        else:
            appetite, rec = Appetite.IN, Recommendation.QUOTE

        indication = None if appetite == Appetite.OUT else self._price(cob, d, cfg)
        within = (
            rec == Recommendation.QUOTE
            and indication is not None
            and indication.premium <= self.authority["max_auto_quote_premium"]
            and (indication.limit or 0) <= self.authority["max_auto_quote_limit"]
        )
        return Assessment(appetite=appetite, recommendation=rec, rule_hits=hits,
                          indication=indication, within_delegated_authority=within)

    # ---- class specific rules -------------------------------------------------------------
    @staticmethod
    def _rules_marine_cargo(d: dict, cfg: dict) -> list[RuleHit]:
        out = []
        r = cfg["refer"]
        if d["limit"] > cfg["max_line"]:
            out.append(RuleHit(rule_id="marine_cargo.max_line", outcome=Appetite.OUT,
                               reason=f"Limit {d['limit']:,} exceeds the maximum line {cfg['max_line']:,}"))
        elif d["limit"] > r["limit_over"]:
            out.append(RuleHit(rule_id="marine_cargo.refer_limit", outcome=Appetite.REFER,
                               reason=f"Limit any one conveyance {d['limit']:,} is above {r['limit_over']:,}"))
        if d.get("war_and_strikes"):
            out.append(RuleHit(rule_id="marine_cargo.refer_war", outcome=Appetite.REFER,
                               reason="War and strikes cover requested"))
        if d["loss_ratio_5y_pct"] > r["loss_ratio_over_pct"]:
            out.append(RuleHit(rule_id="marine_cargo.refer_loss_ratio", outcome=Appetite.REFER,
                               reason=f"Five year loss ratio {d['loss_ratio_5y_pct']}% is above "
                                      f"{r['loss_ratio_over_pct']}%"))
        return out

    @staticmethod
    def _rules_commercial_property(d: dict, cfg: dict) -> list[RuleHit]:
        out = []
        r = cfg["refer"]
        tiv = d["total_insured_value"]
        if tiv > cfg["max_line"]:
            out.append(RuleHit(rule_id="commercial_property.max_line", outcome=Appetite.OUT,
                               reason=f"Total insured value {tiv:,} exceeds the maximum line {cfg['max_line']:,}"))
        elif tiv > r["tiv_over"]:
            out.append(RuleHit(rule_id="commercial_property.refer_tiv", outcome=Appetite.REFER,
                               reason=f"Total insured value {tiv:,} is above {r['tiv_over']:,}"))
        if d["flood_zone"] == 3:
            out.append(RuleHit(rule_id="commercial_property.refer_flood", outcome=Appetite.REFER,
                               reason="Location in flood zone 3"))
        if d.get("warehouse") and not d["sprinklers"] and tiv > r["unsprinklered_warehouse_tiv_over"]:
            out.append(RuleHit(rule_id="commercial_property.refer_unsprinklered_warehouse", outcome=Appetite.REFER,
                               reason=f"Unsprinklered warehouse with total insured value {tiv:,} above "
                                      f"{r['unsprinklered_warehouse_tiv_over']:,}"))
        return out

    @staticmethod
    def _rules_cyber(d: dict, cfg: dict) -> list[RuleHit]:
        out = []
        r = cfg["refer"]
        lo, hi = cfg["appetite_revenue"]
        if cfg["decline_if_no_mfa"] and not d["mfa"]:
            out.append(RuleHit(rule_id="cyber.no_mfa", outcome=Appetite.OUT,
                               reason="Multi factor authentication is not enforced on remote access and email"))
        if d["annual_revenue"] < lo:
            out.append(RuleHit(rule_id="cyber.revenue_below_appetite", outcome=Appetite.OUT,
                               reason=f"Annual revenue {d['annual_revenue']:,} is below {lo:,}"))
        elif d["annual_revenue"] > hi:
            out.append(RuleHit(rule_id="cyber.refer_revenue", outcome=Appetite.REFER,
                               reason=f"Annual revenue {d['annual_revenue']:,} is above {r['revenue_over']:,}"))
        if not d["offline_backups"]:
            out.append(RuleHit(rule_id="cyber.refer_backups", outcome=Appetite.REFER,
                               reason="No offline or immutable backups"))
        if d["cards_per_year"] > r["cards_over"]:
            out.append(RuleHit(rule_id="cyber.refer_cards", outcome=Appetite.REFER,
                               reason=f"{d['cards_per_year']:,} payment cards a year is above {r['cards_over']:,}"))
        return out

    @staticmethod
    def _rules_professional_indemnity(d: dict, cfg: dict) -> list[RuleHit]:
        out = []
        r = cfg["refer"]
        if d["limit"] > cfg["max_line"]:
            out.append(RuleHit(rule_id="professional_indemnity.max_line", outcome=Appetite.OUT,
                               reason=f"Limit {d['limit']:,} exceeds the maximum {cfg['max_line']:,}"))
        elif d["limit"] > r["limit_over"]:
            out.append(RuleHit(rule_id="professional_indemnity.refer_limit", outcome=Appetite.REFER,
                               reason=f"Requested limit {d['limit']:,} is above {r['limit_over']:,}"))
        if d["us_fees_pct"] > r["us_fees_over_pct"]:
            out.append(RuleHit(rule_id="professional_indemnity.refer_us_fees", outcome=Appetite.REFER,
                               reason=f"{d['us_fees_pct']}% of fees from the United States is above "
                                      f"{r['us_fees_over_pct']}%"))
        if d["claims_5y"] > r["claims_5y_over"]:
            out.append(RuleHit(rule_id="professional_indemnity.refer_claims", outcome=Appetite.REFER,
                               reason=f"{d['claims_5y']} claims in five years is more than {r['claims_5y_over']}"))
        return out

    # ---- pricing --------------------------------------------------------------------------
    @staticmethod
    def _loads(cob: str, d: dict, cfg: dict) -> dict[str, float]:
        L = cfg["loads"]
        loads: dict[str, float] = {}
        if cob == ClassOfBusiness.MARINE_CARGO:
            if d.get("refrigerated"):
                loads["refrigerated"] = L["refrigerated"]
            if d.get("high_theft"):
                loads["high_theft"] = L["high_theft"]
        elif cob == ClassOfBusiness.COMMERCIAL_PROPERTY:
            if not d["sprinklers"]:
                loads["no_sprinklers"] = L["no_sprinklers"]
            if d["flood_zone"] == 3:
                loads["flood_zone_3"] = L["flood_zone_3"]
        elif cob == ClassOfBusiness.CYBER:
            if not d["edr"]:
                loads["no_edr"] = L["no_edr"]
            if d["claims_3y"] > 0:
                loads["claim_last_3y"] = L["claim_last_3y"]
        elif cob == ClassOfBusiness.PROFESSIONAL_INDEMNITY:
            if d["us_fees_pct"] > 10:
                loads["us_fees_over_10pct"] = L["us_fees_over_10pct"]
            claims = min(d["claims_5y"], L["max_claims_loaded"])
            if claims:
                loads["claims_5y"] = L["per_claim_5y"] * claims
        return loads

    def _price(self, cob: str, d: dict, cfg: dict) -> Indication:
        exposure = float(d[cfg["exposure_field"]])
        loads = self._loads(cob, d, cfg)
        premium = exposure * cfg["base_rate_pct"] / 100
        for pct in loads.values():
            premium *= 1 + pct / 100
        premium = max(round(premium, 2), cfg["min_premium"])
        limit = d.get("limit")
        if limit is None and cob == ClassOfBusiness.COMMERCIAL_PROPERTY:
            limit = d["total_insured_value"]
        if limit is None and cob == ClassOfBusiness.CYBER:
            limit = min(cfg["max_line"], 5000000)
        return Indication(exposure=exposure, base_rate_pct=cfg["base_rate_pct"], loads_pct=loads,
                          premium=premium, deductible=cfg["min_deductible"], limit=limit)
