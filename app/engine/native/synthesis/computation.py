"""AXIOM Native Deterministic Calculation & Quantitative Verification Engine.

Implements Phase 04 bounded, reproducible computation using Python standard
library arithmetic and statistics only (no dynamic code execution, no eval/exec,
no unverified external libraries). Every calculation preserves inputs, units,
evidence IDs, formula, assumptions, rounding, and limitations.
"""

from __future__ import annotations

import math
import re
import statistics
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple
import uuid

from app.engine.native.synthesis.models import (
    AtomicClaim,
    CalculationInput,
    CalculationRecord,
    ClaimValidationStatus,
)


# Canonical unit groups: unit_alias -> (dimension_group, canonical_unit, factor_to_canonical)
# Factor means: value_in_canonical = value * factor_to_canonical.
_UNIT_REGISTRY: Dict[str, Tuple[str, str, float]] = {
    # Time (canonical: s)
    "ms": ("time", "s", 0.001),
    "millisecond": ("time", "s", 0.001),
    "milliseconds": ("time", "s", 0.001),
    "s": ("time", "s", 1.0),
    "sec": ("time", "s", 1.0),
    "secs": ("time", "s", 1.0),
    "second": ("time", "s", 1.0),
    "seconds": ("time", "s", 1.0),
    "min": ("time", "s", 60.0),
    "mins": ("time", "s", 60.0),
    "minute": ("time", "s", 60.0),
    "minutes": ("time", "s", 60.0),
    "h": ("time", "s", 3600.0),
    "hr": ("time", "s", 3600.0),
    "hrs": ("time", "s", 3600.0),
    "hour": ("time", "s", 3600.0),
    "hours": ("time", "s", 3600.0),
    # Data storage decimal-binary normalized in MB (canonical: mb)
    "b": ("storage", "mb", 1.0 / (1024.0 * 1024.0)),
    "bytes": ("storage", "mb", 1.0 / (1024.0 * 1024.0)),
    "kb": ("storage", "mb", 1.0 / 1024.0),
    "mb": ("storage", "mb", 1.0),
    "gb": ("storage", "mb", 1024.0),
    "tb": ("storage", "mb", 1024.0 * 1024.0),
    # Throughput (canonical: tps/ops)
    "tps": ("rate_ops", "tps", 1.0),
    "qps": ("rate_ops", "qps", 1.0),
    "rps": ("rate_ops", "rps", 1.0),
    "ops/s": ("rate_ops", "ops/s", 1.0),
    # Bandwidth (canonical: mbps)
    "bps": ("bandwidth", "mbps", 1e-6),
    "kbps": ("bandwidth", "mbps", 1e-3),
    "mbps": ("bandwidth", "mbps", 1.0),
    "gbps": ("bandwidth", "mbps", 1000.0),
    # Mass (canonical: kg)
    "ug": ("mass", "kg", 1e-9),
    "mg": ("mass", "kg", 1e-6),
    "g": ("mass", "kg", 1e-3),
    "kg": ("mass", "kg", 1.0),
    # Distance (canonical: m)
    "mm": ("length", "m", 1e-3),
    "cm": ("length", "m", 1e-2),
    "m": ("length", "m", 1.0),
    "km": ("length", "m", 1000.0),
    # Ratio / Percentage (canonical: %)
    "%": ("percent", "%", 1.0),
    "percent": ("percent", "%", 1.0),
    "pct": ("percent", "%", 1.0),
    "fraction": ("percent", "%", 100.0),
    # Currency USD scale (canonical: usd)
    "usd": ("currency_usd", "usd", 1.0),
    "$": ("currency_usd", "usd", 1.0),
    "usd_k": ("currency_usd", "usd", 1_000.0),
    "usd_m": ("currency_usd", "usd", 1_000_000.0),
    "usd_b": ("currency_usd", "usd", 1_000_000_000.0),
}

_NUMERIC_METRIC_RE = re.compile(
    r"(?P<val>-?\d+(?:,\d{3})*(?:\.\d+)?)\s*"
    r"(?P<unit>%|percent|ms|milliseconds?|secs?|seconds?|mins?|minutes?|hrs?|hours?|"
    r"kb|mb|gb|tb|tps|qps|rps|kbps|mbps|gbps|mg|kg|km|cm|mm|usd)\b",
    re.IGNORECASE,
)

_QUANT_CUE_RE = re.compile(
    r"\b(?:calculate|compute|delta|difference|ratio|percentage|percent|growth|increase|"
    r"decrease|compare|benchmark|cost|latency|throughput|budget|roi|average|mean|median|"
    r"margin|variance|weighted|sensitivity|scenario|savings|speedup|reduction)\b",
    re.IGNORECASE,
)


def normalize_unit(unit: str) -> str:
    """Normalize a unit string for registry lookup."""
    return (unit or "").strip().lower().replace(" ", "")


def are_units_compatible(unit_a: str, unit_b: str) -> bool:
    """Return True iff two units are identical or belong to the same convertible physical dimension."""
    na = normalize_unit(unit_a)
    nb = normalize_unit(unit_b)
    if na == nb:
        return True
    if not na or not nb:
        return False
    info_a = _UNIT_REGISTRY.get(na)
    info_b = _UNIT_REGISTRY.get(nb)
    if info_a is None or info_b is None:
        return False
    if info_a[0] == "rate_ops" and info_b[0] == "rate_ops":
        return na == nb
    return info_a[0] == info_b[0]


def convert_value(value: float, from_unit: str, to_unit: str) -> Optional[float]:
    """Convert a finite numeric value between compatible units; return None if incompatible."""
    if not _is_valid_finite(value):
        return None
    nf = normalize_unit(from_unit)
    nt = normalize_unit(to_unit)
    if nf == nt:
        return float(value)
    info_f = _UNIT_REGISTRY.get(nf)
    info_t = _UNIT_REGISTRY.get(nt)
    if info_f is None or info_t is None or info_f[0] != info_t[0]:
        return None
    if info_f[0] == "rate_ops" and nf != nt:
        return None
    canonical = float(value) * info_f[2]
    converted = canonical / info_t[2]
    return converted if _is_valid_finite(converted) else None


def _is_valid_finite(val: Any) -> bool:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        return False
    return math.isfinite(float(val))


def _dedup_ids(items: Iterable[Optional[str]]) -> List[str]:
    return list(dict.fromkeys(x for x in items if x))


class NativeDeterministicCalculator:
    """Bounded, reproducible stdlib calculator enforcing unit and provenance discipline."""

    DEFAULT_PRECISION = 4

    def __init__(self, precision: int = DEFAULT_PRECISION) -> None:
        self.precision = max(0, min(8, int(precision)))

    def _round(self, val: float) -> float:
        return round(float(val), self.precision)

    def compute_difference(
        self,
        a: CalculationInput,
        b: CalculationInput,
        *,
        objective: str = "",
        metric_name: str = "difference",
        assumptions: Optional[Sequence[str]] = None,
    ) -> Optional[CalculationRecord]:
        """Compute exact arithmetic difference ``b - a`` after unit compatibility verification."""
        if not (_is_valid_finite(a.value) and _is_valid_finite(b.value)):
            return None
        if not are_units_compatible(a.unit, b.unit):
            return None
        target_unit = normalize_unit(a.unit) or normalize_unit(b.unit)
        val_a = float(a.value)
        val_b = convert_value(b.value, b.unit, target_unit) if b.unit != a.unit and target_unit else float(b.value)
        if val_b is None:
            return None

        delta = val_b - val_a
        if not _is_valid_finite(delta):
            return None
        note_list = list(assumptions or ())
        if a.condition and b.condition and a.condition != b.condition:
            note_list.append(
                f"Inputs observed under different reported conditions ('{a.condition}' vs '{b.condition}')."
            )

        return CalculationRecord(
            calculation_id=f"calc_{uuid.uuid4().hex[:10]}",
            operation="difference",
            objective=objective[:300],
            metric_name=metric_name[:160],
            inputs=[a, b],
            formula=f"{b.name} - {a.name}",
            assumptions=note_list,
            output_value=self._round(delta),
            output_unit=target_unit,
            rounding=f"round({self.precision})",
            evidence_ids=_dedup_ids([a.evidence_id, b.evidence_id]),
            claim_ids=_dedup_ids([a.claim_id, b.claim_id]),
            limitations=[] if (not a.condition or not b.condition or a.condition == b.condition) else [
                "Comparison spans differing experimental/measurement conditions."
            ],
        )

    def compute_percentage_change(
        self,
        baseline: CalculationInput,
        target: CalculationInput,
        *,
        objective: str = "",
        metric_name: str = "percentage_change",
        assumptions: Optional[Sequence[str]] = None,
    ) -> Optional[CalculationRecord]:
        """Compute percentage change ``((target - baseline) / baseline) * 100`` safely."""
        if not (_is_valid_finite(baseline.value) and _is_valid_finite(target.value)):
            return None
        if not are_units_compatible(baseline.unit, target.unit):
            return None
        base_unit = normalize_unit(baseline.unit) or normalize_unit(target.unit)
        val_base = float(baseline.value)
        val_target = (
            convert_value(target.value, target.unit, base_unit)
            if target.unit != baseline.unit and base_unit
            else float(target.value)
        )
        if val_target is None or abs(val_base) < 1e-12:
            return None

        pct = ((val_target - val_base) / val_base) * 100.0
        if not _is_valid_finite(pct):
            return None

        limitations: List[str] = []
        if baseline.condition and target.condition and baseline.condition != target.condition:
            limitations.append(
                f"Baseline ('{baseline.condition}') and target ('{target.condition}') conditions differ."
            )

        return CalculationRecord(
            calculation_id=f"calc_{uuid.uuid4().hex[:10]}",
            operation="percentage_change",
            objective=objective[:300],
            metric_name=metric_name[:160],
            inputs=[baseline, target],
            formula=f"(({target.name} - {baseline.name}) / {baseline.name}) * 100",
            assumptions=list(assumptions or ("Percentage change relative to stated baseline input.",)),
            output_value=self._round(pct),
            output_unit="%",
            rounding=f"round({self.precision})",
            evidence_ids=_dedup_ids([baseline.evidence_id, target.evidence_id]),
            claim_ids=_dedup_ids([baseline.claim_id, target.claim_id]),
            limitations=limitations,
        )

    def compute_ratio(
        self,
        numerator: CalculationInput,
        denominator: CalculationInput,
        *,
        objective: str = "",
        metric_name: str = "ratio",
        assumptions: Optional[Sequence[str]] = None,
    ) -> Optional[CalculationRecord]:
        """Compute finite ratio ``numerator / denominator`` preserving units."""
        if not (_is_valid_finite(numerator.value) and _is_valid_finite(denominator.value)):
            return None
        if abs(float(denominator.value)) < 1e-12:
            return None
        val_num = float(numerator.value)
        val_den = float(denominator.value)
        same_dim = are_units_compatible(numerator.unit, denominator.unit)
        if same_dim and numerator.unit and denominator.unit:
            conv = convert_value(val_den, denominator.unit, numerator.unit)
            if conv is not None and abs(conv) >= 1e-12:
                val_den = conv
                out_unit = "x"
            else:
                out_unit = f"{numerator.unit}/{denominator.unit}"
        elif numerator.unit and denominator.unit:
            out_unit = f"{numerator.unit}/{denominator.unit}"
        else:
            out_unit = "ratio"

        res = val_num / val_den
        if not _is_valid_finite(res):
            return None

        return CalculationRecord(
            calculation_id=f"calc_{uuid.uuid4().hex[:10]}",
            operation="ratio",
            objective=objective[:300],
            metric_name=metric_name[:160],
            inputs=[numerator, denominator],
            formula=f"{numerator.name} / {denominator.name}",
            assumptions=list(assumptions or ()),
            output_value=self._round(res),
            output_unit=out_unit[:64],
            rounding=f"round({self.precision})",
            evidence_ids=_dedup_ids([numerator.evidence_id, denominator.evidence_id]),
            claim_ids=_dedup_ids([numerator.claim_id, denominator.claim_id]),
        )

    def compute_unit_conversion(
        self,
        inp: CalculationInput,
        to_unit: str,
        *,
        objective: str = "",
        metric_name: str = "unit_conversion",
    ) -> Optional[CalculationRecord]:
        """Convert one input into a compatible target unit with full provenance."""
        converted = convert_value(inp.value, inp.unit, to_unit)
        if converted is None:
            return None
        nt = normalize_unit(to_unit)
        return CalculationRecord(
            calculation_id=f"calc_{uuid.uuid4().hex[:10]}",
            operation="unit_conversion",
            objective=objective[:300],
            metric_name=metric_name[:160],
            inputs=[inp],
            formula=f"convert({inp.name}, {inp.unit} -> {nt})",
            assumptions=[f"Standard fixed conversion between '{inp.unit}' and '{nt}'."],
            output_value=self._round(converted),
            output_unit=nt,
            rounding=f"round({self.precision})",
            evidence_ids=_dedup_ids([inp.evidence_id]),
            claim_ids=_dedup_ids([inp.claim_id]),
        )

    def compute_summary_statistics(
        self,
        inputs: Sequence[CalculationInput],
        *,
        objective: str = "",
        metric_name: str = "summary_statistics",
        assumptions: Optional[Sequence[str]] = None,
    ) -> Optional[CalculationRecord]:
        """Compute mean, median, min, max, sum, and sample stdev across unit-compatible inputs."""
        valid = [i for i in inputs if _is_valid_finite(i.value)]
        if len(valid) < 2:
            return None
        base_unit = normalize_unit(valid[0].unit)
        normalized_vals: List[float] = []
        for item in valid:
            if base_unit:
                conv = convert_value(item.value, item.unit, base_unit)
                if conv is None:
                    return None
                normalized_vals.append(conv)
            elif normalize_unit(item.unit):
                return None
            else:
                normalized_vals.append(float(item.value))

        mean_v = statistics.fmean(normalized_vals)
        med_v = statistics.median(normalized_vals)
        min_v = min(normalized_vals)
        max_v = max(normalized_vals)
        sum_v = sum(normalized_vals)
        stdev_v = statistics.stdev(normalized_vals) if len(normalized_vals) >= 2 else 0.0
        stats_map = {
            "count": float(len(normalized_vals)),
            "mean": self._round(mean_v),
            "median": self._round(med_v),
            "min": self._round(min_v),
            "max": self._round(max_v),
            "sum": self._round(sum_v),
            "stdev": self._round(stdev_v),
        }
        return CalculationRecord(
            calculation_id=f"calc_{uuid.uuid4().hex[:10]}",
            operation="summary_statistics",
            objective=objective[:300],
            metric_name=metric_name[:160],
            inputs=list(valid),
            formula="summary_statistics(mean, median, min, max, stdev, sum)",
            assumptions=list(assumptions or ("Unweighted descriptive aggregation across compatible observations.",)),
            output_value=self._round(mean_v),
            output_values=stats_map,
            output_unit=base_unit,
            rounding=f"round({self.precision})",
            evidence_ids=_dedup_ids(i.evidence_id for i in valid),
            claim_ids=_dedup_ids(i.claim_id for i in valid),
        )

    def compute_weighted_combination(
        self,
        inputs: Sequence[CalculationInput],
        weights: Dict[str, float],
        *,
        objective: str = "",
        metric_name: str = "weighted_combination",
        assumptions: Optional[Sequence[str]] = None,
    ) -> Optional[CalculationRecord]:
        """Compute explicit weighted score ONLY when user/intent explicitly supplies weights."""
        if not inputs or not weights:
            return None
        weight_terms: List[Tuple[CalculationInput, float]] = []
        total_weight = 0.0
        for item in inputs:
            w = weights.get(item.name)
            if w is None or not _is_valid_finite(w) or not _is_valid_finite(item.value) or float(w) < 0.0:
                return None
            weight_terms.append((item, float(w)))
            total_weight += float(w)
        if total_weight <= 1e-12:
            return None

        weighted_sum = sum(float(i.value) * w for i, w in weight_terms)
        normalized_score = weighted_sum / total_weight
        if not _is_valid_finite(normalized_score):
            return None
        return CalculationRecord(
            calculation_id=f"calc_{uuid.uuid4().hex[:10]}",
            operation="weighted_combination",
            objective=objective[:300],
            metric_name=metric_name[:160],
            inputs=list(inputs),
            formula="sum(input_i * explicit_weight_i) / sum(explicit_weights)",
            assumptions=list(assumptions or (f"Explicit caller-specified weights applied (sum={self._round(total_weight)}).",)),
            output_value=self._round(normalized_score),
            output_unit=inputs[0].unit,
            rounding=f"round({self.precision})",
            evidence_ids=_dedup_ids(i.evidence_id for i in inputs),
            claim_ids=_dedup_ids(i.claim_id for i in inputs),
            is_conditional=True,
        )

    def compute_scenario_projection(
        self,
        base_input: CalculationInput,
        rate_per_step_fraction: float,
        steps: int,
        *,
        objective: str = "",
        metric_name: str = "scenario_projection",
        assumptions: Sequence[str] = (),
    ) -> Optional[CalculationRecord]:
        """Compute explicit conditional compound scenario projection ``base * ((1 + r) ** steps)``."""
        if not (_is_valid_finite(base_input.value) and _is_valid_finite(rate_per_step_fraction)):
            return None
        if steps <= 0 or steps > 100 or rate_per_step_fraction <= -1.0:
            return None
        projected = float(base_input.value) * ((1.0 + float(rate_per_step_fraction)) ** int(steps))
        if not _is_valid_finite(projected):
            return None
        return CalculationRecord(
            calculation_id=f"calc_{uuid.uuid4().hex[:10]}",
            operation="scenario_projection",
            objective=objective[:300],
            metric_name=metric_name[:160],
            inputs=[base_input],
            formula=f"{base_input.name} * ((1 + {rate_per_step_fraction}) ** {steps})",
            assumptions=list(assumptions) or [
                f"Conditional constant rate scenario: rate={rate_per_step_fraction} per step over {steps} step(s)."
            ],
            output_value=self._round(projected),
            output_unit=normalize_unit(base_input.unit),
            rounding=f"round({self.precision})",
            evidence_ids=_dedup_ids([base_input.evidence_id]),
            claim_ids=_dedup_ids([base_input.claim_id]),
            limitations=["Conditional mathematical projection sensitive to stated rate and horizon assumptions."],
            is_conditional=True,
        )


def extract_numeric_observations(
    claims: Sequence[AtomicClaim],
    entities: Sequence[str] = (),
) -> List[CalculationInput]:
    """Extract unambiguous unit-bearing numeric observations from non-unverified claims."""
    observations: List[CalculationInput] = []
    allowed_statuses = {
        ClaimValidationStatus.SUPPORTED,
        ClaimValidationStatus.PARTIALLY_SUPPORTED,
        ClaimValidationStatus.CONTESTED,
    }
    lowered_entities = [(ent, ent.lower()) for ent in entities if ent and len(ent.strip()) >= 2]

    for claim in claims:
        if claim.validation_status not in allowed_statuses:
            continue
        text = claim.claim_text or ""
        matches = list(_NUMERIC_METRIC_RE.finditer(text))
        if not matches:
            continue
        matched_entity: Optional[str] = None
        low_text = text.lower()
        for ent_orig, ent_low in lowered_entities:
            if ent_low in low_text:
                matched_entity = ent_orig
                break
        ev_id = (claim.supporting_evidence_ids or claim.evidence_ids or [None])[0]
        cond_match = re.search(
            r"\b(?:under|assuming|when|at|with)\s+([^,.;]{4,80})",
            text,
            re.IGNORECASE,
        )
        condition = cond_match.group(1).strip() if cond_match else None

        for idx, match in enumerate(matches[:2]):
            raw_num = match.group("val").replace(",", "")
            try:
                val = float(raw_num)
            except ValueError:
                continue
            unit = normalize_unit(match.group("unit"))
            if not unit or not _is_valid_finite(val):
                continue
            label_prefix = matched_entity or (claim.topic[:28] if claim.topic else claim.claim_id)
            observations.append(
                CalculationInput(
                    name=f"{label_prefix}_{unit}_{claim.claim_id}_{idx}",
                    value=val,
                    unit=unit,
                    entity=matched_entity,
                    evidence_id=ev_id,
                    claim_id=claim.claim_id,
                    condition=condition,
                    source_snippet=text[:180],
                )
            )
    return observations


def should_run_calculations(
    *,
    objective: str,
    claims: Sequence[AtomicClaim],
    entities: Sequence[str] = (),
    criteria: Sequence[str] = (),
) -> bool:
    """Return True only when analytical objectives or extracted claims warrant deterministic calculations."""
    if _QUANT_CUE_RE.search(objective or ""):
        return True
    if any(_QUANT_CUE_RE.search(c or "") for c in criteria):
        return True
    unit_obs = extract_numeric_observations(claims, entities=entities)
    return len(unit_obs) >= 2


def run_conditional_calculations(
    *,
    objective: str,
    claims: Sequence[AtomicClaim],
    entities: Sequence[str] = (),
    criteria: Sequence[str] = (),
    explicit_weights: Optional[Dict[str, float]] = None,
) -> Tuple[List[CalculationRecord], List[str]]:
    """Conditionally compute verified deterministic metrics when numeric evidence warrants them.

    Returns ``(calculations, calculation_limitations)``. Never fabricates inputs,
    refuses cross-dimension arithmetic, and never creates hidden scoring weights.
    """
    if not should_run_calculations(
        objective=objective,
        claims=claims,
        entities=entities,
        criteria=criteria,
    ):
        return [], []

    observations = extract_numeric_observations(claims, entities=entities)
    if len(observations) < 2:
        return [], []

    calculator = NativeDeterministicCalculator()
    records: List[CalculationRecord] = []
    notes: List[str] = []

    # Group compatible observations by unit dimension
    by_dim: Dict[str, List[CalculationInput]] = {}
    for obs in observations:
        info = _UNIT_REGISTRY.get(obs.unit)
        dim_key = info[0] if info is not None else f"raw_{obs.unit}"
        if info is not None and info[0] == "rate_ops":
            dim_key = f"rate_ops_{obs.unit}"
        by_dim.setdefault(dim_key, []).append(obs)

    # Bounded number of clean, non-redundant calculations per dimension (max 6 records total)
    for dim_key, group in by_dim.items():
        if len(records) >= 6:
            break
        distinct_entities: Dict[str, CalculationInput] = {}
        for item in group:
            ent_key = item.entity or item.claim_id or item.name
            if ent_key not in distinct_entities:
                distinct_entities[ent_key] = item

        group_items = list(distinct_entities.values())
        if len(group_items) >= 2:
            # 1. Summary statistics across comparable observations when >= 3 items
            if len(group_items) >= 3:
                stat_rec = calculator.compute_summary_statistics(
                    group_items[:8],
                    objective=objective,
                    metric_name=f"{dim_key}_summary",
                )
                if stat_rec is not None:
                    records.append(stat_rec)

            # 2. Pairwise comparative delta & percentage change between first two distinct entities
            if entities and len(entities) >= 2:
                ent_a, ent_b = group_items[0], group_items[1]
                if ent_a.entity and ent_b.entity and ent_a.entity != ent_b.entity:
                    diff_rec = calculator.compute_difference(
                        ent_a,
                        ent_b,
                        objective=objective,
                        metric_name=f"{dim_key}_difference_{ent_b.entity}_vs_{ent_a.entity}",
                    )
                    if diff_rec is not None:
                        records.append(diff_rec)
                    pct_rec = calculator.compute_percentage_change(
                        ent_a,
                        ent_b,
                        objective=objective,
                        metric_name=f"{dim_key}_pct_change_{ent_b.entity}_vs_{ent_a.entity}",
                    )
                    if pct_rec is not None:
                        records.append(pct_rec)

    if explicit_weights and observations:
        w_rec = calculator.compute_weighted_combination(
            observations[: len(explicit_weights)],
            explicit_weights,
            objective=objective,
            metric_name="explicit_weighted_score",
        )
        if w_rec is not None:
            records.append(w_rec)

    if not records and observations:
        notes.append(
            "Quantitative observations had heterogeneous units or metrics and were not combined arithmetically."
        )
    return records[:6], notes
