"""
src/chatbot/charts.py
Automatic, schema-aware ChartSpec generation for Chatbot query results,
investigation findings, and fraud reports.
"""

import re
from collections import Counter
from typing import Any, Dict, List, Literal, Optional
from pydantic import BaseModel, Field

ChartType = Literal["bar", "horizontal_bar", "line", "donut"]

TIME_COLUMN_HINTS = (
    "month", "summary_month", "alert_date", "dispute_date", "note_date",
    "date", "day", "week", "txn_timestamp", "paid_at", "event_time", "run_time",
)

LABEL_PRIORITY = (
    "summary_month", "month", "alert_date", "dispute_date", "note_date", "date",
    "full_name", "customer_name", "merchant_name", "category", "rule_id",
    "recommendation", "confidence", "status", "channel", "method",
    "merchant_type", "txn_city", "home_city", "city", "event_type",
    "reason", "note_type", "payer_name", "customer_id", "alert_id", "merchant_id",
)

CATEGORY_COLUMN_PRIORITY = (
    "rule_id", "recommendation", "confidence", "status", "channel", "method",
    "merchant_type", "category", "txn_city", "home_city", "city",
    "event_type", "reason", "note_type",
)

IGNORED_NUMERIC_HINTS = (
    "pincode", "zip", "postal", "year", "run_number", "step_number", "phone", "card_number",
)

CURRENCY_HINTS = (
    "amount", "spend", "revenue", "repaid", "repayment", "limit", "income",
    "observed_value", "threshold_value", "balance", "loss", "total_value",
)


class ChartSeries(BaseModel):
    name: str
    values: List[float] = Field(default_factory=list)


class ChartSpec(BaseModel):
    chart_type: ChartType = "bar"
    title: str
    subtitle: Optional[str] = None
    x_label: Optional[str] = None
    y_label: Optional[str] = None
    labels: List[str] = Field(default_factory=list)
    series: List[ChartSeries] = Field(default_factory=list)
    unit: Optional[str] = None


def _human_label(col: str) -> str:
    return col.replace("_", " ").strip().title()


def _as_float(val: Any) -> Optional[float]:
    if isinstance(val, bool) or val is None:
        return None
    if isinstance(val, (int, float)):
        return float(val)
    return None


def _is_time_col(col: str) -> bool:
    cl = col.lower()
    return any(h == cl or cl.endswith(f"_{h}") or h in cl for h in TIME_COLUMN_HINTS)


def _is_currency_col(col: str) -> bool:
    cl = col.lower()
    if any(k in cl for k in ("count", "cnt", "pct", "rate", "ratio", "score")):
        return False
    return any(h in cl for h in CURRENCY_HINTS)


def _detect_requested_chart_type(question: str) -> Optional[ChartType]:
    q = (question or "").lower()
    if any(w in q for w in ("pie", "donut", "doughnut")):
        return "donut"
    if any(w in q for w in ("line chart", "line graph", "line plot", "trend", "time series", "over time")):
        return "line"
    if "horizontal" in q:
        return "horizontal_bar"
    if any(w in q for w in ("bar chart", "bar graph", "bar plot", "histogram")):
        return "bar"
    return None


def _pick_label_column(rows: List[Dict[str, Any]], numeric_cols: List[str]) -> Optional[str]:
    cols = [c for c in rows[0].keys() if c not in numeric_cols]
    if not cols:
        return None
    col_lower_map = {c.lower(): c for c in cols}
    for pref in LABEL_PRIORITY:
        if pref in col_lower_map:
            return col_lower_map[pref]
    for c in cols:
        sample = next((r.get(c) for r in rows if r.get(c) not in (None, "")), None)
        if isinstance(sample, str):
            return c
    return cols[0]


def _pick_numeric_columns(rows: List[Dict[str, Any]]) -> List[str]:
    candidates: List[str] = []
    for col in rows[0].keys():
        cl = col.lower()
        if any(h in cl for h in IGNORED_NUMERIC_HINTS):
            continue
        vals = [_as_float(r.get(col)) for r in rows]
        non_null = [v for v in vals if v is not None]
        if len(non_null) >= 2 and any(v != 0 for v in non_null):
            candidates.append(col)

    if not candidates:
        return []

    # Keep primary metric plus up to 2 compatible-scale metrics (e.g. spend vs repaid)
    primary = candidates[0]
    p_max = max(abs(_as_float(r.get(primary)) or 0.0) for r in rows) or 1.0
    selected = [primary]
    for col in candidates[1:]:
        c_max = max(abs(_as_float(r.get(col)) or 0.0) for r in rows) or 0.0
        if c_max == 0:
            continue
        ratio = max(p_max / c_max, c_max / p_max)
        if ratio <= 50.0 and _is_currency_col(col) == _is_currency_col(primary):
            selected.append(col)
        if len(selected) >= 3:
            break
    return selected


def build_charts_for_rows(
    question: str,
    rows: List[Dict[str, Any]],
    title_hint: Optional[str] = None,
) -> List[ChartSpec]:
    """Builds 1-2 clean ChartSpec definitions from tabular query results when meaningful."""
    if not rows or len(rows) < 2 or not isinstance(rows[0], dict):
        return []

    requested_type = _detect_requested_chart_type(question)
    numeric_cols = _pick_numeric_columns(rows)
    label_col = _pick_label_column(rows, numeric_cols)

    # Case A: Quantitative table (has numeric metrics + a label column)
    if numeric_cols and label_col:
        work_rows = list(rows)
        is_time = _is_time_col(label_col)
        if is_time:
            work_rows.sort(key=lambda r: str(r.get(label_col) or ""))

        labels = [str(r.get(label_col) or "Unknown")[:40] for r in work_rows]
        distinct_labels = len(set(labels))
        if distinct_labels < 2:
            return []

        if requested_type == "donut" and len(numeric_cols) == 1 and len(work_rows) <= 8:
            chart_type: ChartType = "donut"
        elif requested_type in ("line", "bar", "horizontal_bar"):
            chart_type = requested_type
        elif is_time:
            chart_type = "line"
        elif len(numeric_cols) == 1 and len(work_rows) <= 6 and any(
            w in (question or "").lower() for w in ("breakdown", "share", "distribution", "split", "proportion")
        ):
            chart_type = "donut"
        elif len(work_rows) > 6 or max((len(l) for l in labels), default=0) > 14:
            chart_type = "horizontal_bar"
        else:
            chart_type = "bar"

        limit = 25 if chart_type == "line" else (8 if chart_type == "donut" else 12)
        work_rows = work_rows[:limit]
        labels = [str(r.get(label_col) or "Unknown")[:40] for r in work_rows]

        series = [
            ChartSeries(
                name=_human_label(col),
                values=[round(_as_float(r.get(col)) or 0.0, 2) for r in work_rows],
            )
            for col in numeric_cols
        ]
        unit = "INR" if _is_currency_col(numeric_cols[0]) else None
        metric_title = " vs ".join(s.name for s in series[:2]) if len(series) > 1 else series[0].name
        title = title_hint or f"{metric_title} by {_human_label(label_col)}"
        return [
            ChartSpec(
                chart_type=chart_type,
                title=title,
                subtitle=f"Top {len(labels)} records" if len(rows) > limit else f"{len(labels)} records",
                x_label=_human_label(label_col),
                y_label=f"{metric_title} ({unit})" if unit else metric_title,
                labels=labels,
                series=series,
                unit=unit,
            )
        ]

    # Case B: Record list without numeric metrics — compute categorical frequency breakdown
    charts: List[ChartSpec] = []
    col_lower_map = {c.lower(): c for c in rows[0].keys()}
    ordered_cat_cols = [col_lower_map[c] for c in CATEGORY_COLUMN_PRIORITY if c in col_lower_map]
    for col in ordered_cat_cols:
        vals = [str(r.get(col)).strip() for r in rows if r.get(col) not in (None, "")]
        if len(vals) < 2:
            continue
        counts = Counter(vals)
        if 2 <= len(counts) <= 10:
            sorted_items = counts.most_common(10)
            c_type: ChartType = (
                "donut"
                if (requested_type == "donut" or (requested_type is None and len(sorted_items) <= 6))
                else "bar"
            )
            charts.append(
                ChartSpec(
                    chart_type=c_type,
                    title=f"{title_hint + ' — ' if title_hint else ''}Breakdown by {_human_label(col)}",
                    subtitle=f"Distribution across {len(rows)} records",
                    x_label=_human_label(col),
                    y_label="Count",
                    labels=[k for k, _ in sorted_items],
                    series=[ChartSeries(name="Count", values=[float(v) for _, v in sorted_items])],
                )
            )
            break

    # Optional time-distribution chart if user asked for a trend/plot over dates
    if not charts or any(w in (question or "").lower() for w in ("trend", "timeline", "over time", "plot", "chart", "graph")):
        for col in rows[0].keys():
            if _is_time_col(col):
                dates = [str(r.get(col))[:10] for r in rows if r.get(col) not in (None, "")]
                d_counts = Counter(dates)
                if 2 <= len(d_counts) <= 20:
                    sorted_dates = sorted(d_counts.items(), key=lambda x: x[0])
                    charts.append(
                        ChartSpec(
                            chart_type="line",
                            title=f"Activity Timeline by {_human_label(col)}",
                            subtitle=f"{len(rows)} records across {len(sorted_dates)} dates",
                            x_label=_human_label(col),
                            y_label="Count",
                            labels=[k for k, _ in sorted_dates],
                            series=[ChartSeries(name="Records", values=[float(v) for _, v in sorted_dates])],
                        )
                    )
                    break

    return charts[:2]


def build_charts_for_investigation(findings: Any) -> List[ChartSpec]:
    """Builds visual charts summarizing an autonomous investigation dossier."""
    charts: List[ChartSpec] = []

    # 1. Monthly spend vs repayment chart if monthly_summary evidence was collected
    queries = getattr(findings, "queries_executed", []) or []
    for q in queries:
        if getattr(q, "evidence_target", "") == "monthly_summary" and getattr(q, "sample_rows", None):
            ms_charts = build_charts_for_rows(
                "monthly spend vs repaid trend",
                q.sample_rows,
                title_hint="Monthly Spend vs Repayments",
            )
            charts.extend(ms_charts)
            break

    # 2. Evidence records retrieved per source
    executed = [q for q in queries if getattr(q, "status", "") == "EXECUTED"]
    if len(executed) >= 2:
        labels = [_human_label(q.evidence_target) for q in executed]
        values = [float(getattr(q, "rows_returned", 0) or 0) for q in executed]
        if any(v > 0 for v in values):
            charts.append(
                ChartSpec(
                    chart_type="horizontal_bar",
                    title="Evidence Coverage by Data Source",
                    subtitle="Rows retrieved per 360° evidence table",
                    x_label="Evidence Source",
                    y_label="Rows Retrieved",
                    labels=labels,
                    series=[ChartSeries(name="Rows Retrieved", values=values)],
                )
            )

    # 3. Confidence breakdown chart
    conf = getattr(findings, "confidence_level", None)
    bd = getattr(conf, "breakdown", None) if conf else None
    if bd is not None:
        charts.append(
            ChartSpec(
                chart_type="bar",
                title=f"Confidence Breakdown ({conf.score}% {conf.level})",
                subtitle="Positive evidence/consistency points vs penalties",
                x_label="Factor",
                y_label="Score Points",
                labels=["Evidence & Depth", "Consistency", "Missing Info Penalty", "Contradiction Penalty"],
                series=[
                    ChartSeries(
                        name="Points",
                        values=[
                            float(bd.evidence_collected_score),
                            float(bd.consistency_score),
                            float(bd.missing_info_penalty),
                            float(bd.contradiction_penalty),
                        ],
                    )
                ],
            )
        )

    return charts[:2]


def build_charts_for_report(report: Any, question: str = "") -> List[ChartSpec]:
    """Builds up to 2 charts from structured sections inside a CopilotReport."""
    charts: List[ChartSpec] = []
    for sec in getattr(report, "sections", []) or []:
        rows = sec.get("rows") if isinstance(sec, dict) else None
        heading = sec.get("heading") if isinstance(sec, dict) else None
        if isinstance(rows, list) and len(rows) >= 2:
            sec_charts = build_charts_for_rows(question, rows, title_hint=heading)
            charts.extend(sec_charts)
        if len(charts) >= 2:
            break
    return charts[:2]
