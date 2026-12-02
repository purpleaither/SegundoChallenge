"""Leitura e agregação pura de logs JSONL para relatórios e gráficos de performance."""

from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
import json
import math
from pathlib import Path
from typing import Any


def _parse_iso_timestamp(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    raw = value.strip()
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def percentile(values: list[float], pct: float) -> float | None:
    """Calcula percentil por interpolação linear (0..100)."""
    if not values:
        return None
    ordered = sorted(float(v) for v in values)
    if len(ordered) == 1:
        return round(ordered[0], 2)
    rank = (pct / 100.0) * (len(ordered) - 1)
    low = int(math.floor(rank))
    high = int(math.ceil(rank))
    if low == high:
        return round(ordered[low], 2)
    frac = rank - low
    return round(ordered[low] + (ordered[high] - ordered[low]) * frac, 2)


def summarize_latencies(values: list[float]) -> dict[str, Any]:
    if not values:
        return {
            "count": 0,
            "min_ms": None,
            "avg_ms": None,
            "p50_ms": None,
            "p95_ms": None,
            "p99_ms": None,
            "max_ms": None,
        }
    floats = [float(v) for v in values]
    return {
        "count": len(floats),
        "min_ms": round(min(floats), 2),
        "avg_ms": round(sum(floats) / len(floats), 2),
        "p50_ms": percentile(floats, 50),
        "p95_ms": percentile(floats, 95),
        "p99_ms": percentile(floats, 99),
        "max_ms": round(max(floats), 2),
    }


def load_channel_records(
    log_dir: Path,
    channel: str,
    *,
    since: datetime | None = None,
    include_rotated: bool = True,
) -> tuple[list[dict[str, Any]], int]:
    """Lê registros JSONL de um canal (incluindo arquivos rotacionados opcionais)."""
    if not log_dir.exists():
        return [], 0

    base_file = log_dir / f"{channel}.jsonl"
    files: list[Path] = []
    if include_rotated:
        rotated = sorted(
            (p for p in log_dir.glob(f"{channel}.jsonl.*") if p.is_file()),
            key=lambda p: p.name,
            reverse=True,
        )
        files.extend(rotated)
    if base_file.is_file():
        files.append(base_file)

    records: list[dict[str, Any]] = []
    malformed = 0
    for path in files:
        try:
            with path.open("r", encoding="utf-8") as handle:
                for line in handle:
                    raw = line.strip()
                    if not raw:
                        continue
                    try:
                        obj = json.loads(raw)
                    except json.JSONDecodeError:
                        malformed += 1
                        continue
                    if not isinstance(obj, dict):
                        malformed += 1
                        continue
                    if since is not None:
                        dt = _parse_iso_timestamp(obj.get("timestamp"))
                        if dt is not None and dt < since:
                            continue
                    records.append(obj)
        except OSError:
            continue
    return records, malformed


def _similarity_bucket(value: float) -> str:
    if value < 0.25:
        return "< 0.25"
    if value < 0.532:
        return "0.25 - 0.532"
    if value < 0.70:
        return "0.532 - 0.70"
    if value < 0.85:
        return "0.70 - 0.85"
    return "0.85 - 1.00"


def aggregate_logs(
    log_dir: str | Path,
    *,
    hours: float | None = None,
    include_rotated: bool = True,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Agrega métricas de performance, access, application, error e audit a partir dos JSONL."""
    root = Path(log_dir)
    reference_now = now or datetime.now(timezone.utc)
    since = reference_now - timedelta(hours=hours) if hours and hours > 0 else None

    perf_records, bad_perf = load_channel_records(root, "performance", since=since, include_rotated=include_rotated)
    access_records, bad_acc = load_channel_records(root, "access", since=since, include_rotated=include_rotated)
    app_records, bad_app = load_channel_records(root, "application", since=since, include_rotated=include_rotated)
    err_records, bad_err = load_channel_records(root, "error", since=since, include_rotated=include_rotated)
    audit_records, bad_aud = load_channel_records(root, "audit", since=since, include_rotated=include_rotated)

    malformed_total = bad_perf + bad_acc + bad_app + bad_err + bad_aud

    # 1. Pipeline Multiagente (end-to-end, por padrão e por nó)
    pipeline_events = [r for r in perf_records if r.get("event") == "pipeline_execution"]
    rag_events = [r for r in perf_records if r.get("event") == "rag_retrieval"]

    e2e_all: list[float] = []
    e2e_by_pattern: dict[str, list[float]] = defaultdict(list)
    node_latencies: dict[str, list[float]] = defaultdict(list)
    node_status_counts: dict[str, Counter[str]] = defaultdict(Counter)
    node_by_pattern: dict[str, dict[str, list[float]]] = defaultdict(lambda: defaultdict(list))
    status_api_counts: Counter[str] = Counter()
    degraded_count = 0
    reflexion_iterations_total = 0
    reflexion_runs = 0
    rewoo_steps_total = 0
    rewoo_runs = 0
    rewoo_downgrades = 0
    sla_exceeded_count = 0

    for item in pipeline_events:
        total_ms = item.get("total_ms")
        if isinstance(total_ms, (int, float)):
            val = float(total_ms)
            e2e_all.append(val)
            if val >= 110_000.0:
                sla_exceeded_count += 1
            pattern_key = str(item.get("execution_pattern") or "bloqueado_ou_ajuda")
            e2e_by_pattern[pattern_key].append(val)
        else:
            pattern_key = str(item.get("execution_pattern") or "bloqueado_ou_ajuda")

        status_api = str(item.get("status_api") or "desconhecido")
        status_api_counts[status_api] += 1
        if item.get("degraded_mode"):
            degraded_count += 1
        if item.get("initial_pattern") == "rewoo" and item.get("execution_pattern") == "padrao":
            rewoo_downgrades += 1

        refl_it = item.get("reflexion_iterations")
        if isinstance(refl_it, int) and (pattern_key == "reflexion" or refl_it > 0):
            reflexion_runs += 1
            reflexion_iterations_total += refl_it
        rewoo_steps = item.get("rewoo_steps_count")
        if isinstance(rewoo_steps, int) and rewoo_steps > 0:
            rewoo_runs += 1
            rewoo_steps_total += rewoo_steps

        for node_entry in item.get("nodes") or []:
            if not isinstance(node_entry, dict):
                continue
            node_name = str(node_entry.get("node") or "")
            dur = node_entry.get("duration_ms")
            if node_name and isinstance(dur, (int, float)):
                node_latencies[node_name].append(float(dur))
                node_by_pattern[pattern_key][node_name].append(float(dur))
                node_status_counts[node_name][str(node_entry.get("status") or "ok")] += 1

    # 2. RAG Performance & Qualidade
    rag_total_ms: list[float] = []
    rag_embed_ms: list[float] = []
    rag_chroma_ms: list[float] = []
    rag_engine_counts: Counter[str] = Counter()
    rag_fallback_reasons: Counter[str] = Counter()
    rag_zero_hit_count = 0
    rag_expanded_count = 0
    similarity_values: list[float] = []
    similarity_histogram: dict[str, int] = {
        "< 0.25": 0,
        "0.25 - 0.532": 0,
        "0.532 - 0.70": 0,
        "0.70 - 0.85": 0,
        "0.85 - 1.00": 0,
    }
    rag_programs_counts: list[int] = []

    for item in rag_events:
        if isinstance(item.get("total_ms"), (int, float)):
            rag_total_ms.append(float(item["total_ms"]))
        if isinstance(item.get("embedding_ms"), (int, float)):
            rag_embed_ms.append(float(item["embedding_ms"]))
        if isinstance(item.get("chromadb_query_ms"), (int, float)):
            rag_chroma_ms.append(float(item["chromadb_query_ms"]))
        engine = str(item.get("engine") or "desconhecido")
        rag_engine_counts[engine] += 1
        if item.get("fallback_triggered"):
            rag_fallback_reasons[str(item.get("fallback_reason") or "desconhecido")] += 1
        if item.get("zero_hit"):
            rag_zero_hit_count += 1
        if item.get("query_expanded"):
            rag_expanded_count += 1
        if isinstance(item.get("programs_returned_count"), int):
            rag_programs_counts.append(item["programs_returned_count"])
        sim_avg = item.get("similarity_avg")
        if isinstance(sim_avg, (int, float)):
            sim_f = float(sim_avg)
            similarity_values.append(sim_f)
            similarity_histogram[_similarity_bucket(sim_f)] += 1

    # 3. Access Inbound + Outbound (LLM & Embeddings)
    inbound_events = [r for r in access_records if r.get("direction") == "inbound"]
    outbound_events = [r for r in access_records if r.get("direction") == "outbound"]

    http_status_counts: Counter[str] = Counter()
    http_latencies_by_route: dict[str, list[float]] = defaultdict(list)
    http_429_count = 0
    http_503_count = 0
    http_504_count = 0

    for item in inbound_events:
        code = item.get("status_code")
        code_str = str(code) if code is not None else "unknown"
        http_status_counts[code_str] += 1
        if code == 429:
            http_429_count += 1
        elif code == 503:
            http_503_count += 1
        elif code == 504:
            http_504_count += 1
        route = str(item.get("route_template") or "<unknown>")
        if isinstance(item.get("latency_ms"), (int, float)):
            http_latencies_by_route[route].append(float(item["latency_ms"]))

    outbound_groups: dict[tuple[str, str, str], dict[str, Any]] = {}
    tokens_by_agent: dict[str, dict[str, int]] = defaultdict(lambda: {"input": 0, "output": 0, "total": 0, "calls": 0})
    total_input_tokens = 0
    total_output_tokens = 0
    total_tokens = 0
    outbound_errors = 0

    for item in outbound_events:
        provider = str(item.get("provider") or "desconhecido")
        model = str(item.get("model") or "desconhecido")
        tier = str(item.get("tier") or "-")
        key = (provider, model, tier)
        bucket = outbound_groups.setdefault(
            key,
            {
                "provider": provider,
                "model": model,
                "tier": tier,
                "calls": 0,
                "errors": 0,
                "latencies": [],
                "input_tokens": 0,
                "output_tokens": 0,
                "total_tokens": 0,
            },
        )
        bucket["calls"] += 1
        if not item.get("success", False):
            bucket["errors"] += 1
            outbound_errors += 1
        if isinstance(item.get("latency_ms"), (int, float)):
            bucket["latencies"].append(float(item["latency_ms"]))
        inp = item.get("input_tokens")
        out = item.get("output_tokens")
        tot = item.get("total_tokens")
        agent = str(item.get("agent") or "desconhecido")
        tokens_by_agent[agent]["calls"] += 1
        if isinstance(inp, int):
            bucket["input_tokens"] += inp
            tokens_by_agent[agent]["input"] += inp
            total_input_tokens += inp
        if isinstance(out, int):
            bucket["output_tokens"] += out
            tokens_by_agent[agent]["output"] += out
            total_output_tokens += out
        if isinstance(tot, int):
            bucket["total_tokens"] += tot
            tokens_by_agent[agent]["total"] += tot
            total_tokens += tot

    outbound_summary: list[dict[str, Any]] = []
    for bucket in sorted(outbound_groups.values(), key=lambda b: (-b["calls"], b["provider"], b["model"])):
        stats = summarize_latencies(bucket["latencies"])
        calls = bucket["calls"]
        outbound_summary.append(
            {
                "provider": bucket["provider"],
                "model": bucket["model"],
                "tier": bucket["tier"],
                "calls": calls,
                "errors": bucket["errors"],
                "error_rate_pct": round((bucket["errors"] / calls) * 100.0, 2) if calls else 0.0,
                "p50_ms": stats["p50_ms"],
                "p95_ms": stats["p95_ms"],
                "avg_ms": stats["avg_ms"],
                "input_tokens": bucket["input_tokens"],
                "output_tokens": bucket["output_tokens"],
                "total_tokens": bucket["total_tokens"],
            }
        )

    # 4. Resiliência, Erros e Auditoria Guardrail
    retries_scheduled = sum(1 for r in app_records if r.get("event") == "llm_retry_scheduled")
    cb_transitions: Counter[str] = Counter(
        str(r.get("to_state") or "unknown")
        for r in app_records
        if r.get("event") == "circuit_breaker_transition"
    )
    degradation_kinds: Counter[str] = Counter(
        str(r.get("degradation_kind") or "unknown")
        for r in app_records
        if r.get("event") == "pipeline_degradation"
    )
    post_timeout_releases = sum(
        1 for r in app_records if r.get("event") == "background_lock_released"
    )
    error_categories: Counter[str] = Counter(
        str(r.get("error_category") or "unknown") for r in err_records
    )

    guardrail_events = [r for r in audit_records if r.get("event") == "guardrail_decision"]
    guardrail_blocks: Counter[str] = Counter()
    guardrail_support: Counter[str] = Counter()
    guardrail_in_scope = 0
    guardrail_out_of_scope = 0
    guardrail_dual_response = 0
    guardrail_p02_cpf = 0

    for item in guardrail_events:
        if item.get("in_scope"):
            guardrail_in_scope += 1
        else:
            guardrail_out_of_scope += 1
        if item.get("block_type"):
            guardrail_blocks[str(item["block_type"])] += 1
        if item.get("support_category"):
            guardrail_support[str(item["support_category"])] += 1
        if item.get("dual_response"):
            guardrail_dual_response += 1
        if item.get("p02_cpf_detected"):
            guardrail_p02_cpf += 1

    # 5. Série Temporal (agrupada por hora UTC ou por minuto se range <= 2h)
    timestamps = [
        dt
        for r in (*pipeline_events, *inbound_events)
        if (dt := _parse_iso_timestamp(r.get("timestamp"))) is not None
    ]
    use_minute_bucket = False
    if len(timestamps) >= 2:
        span_seconds = (max(timestamps) - min(timestamps)).total_seconds()
        use_minute_bucket = span_seconds <= 7200

    fmt = "%Y-%m-%d %H:%M" if use_minute_bucket else "%Y-%m-%d %H:00"
    series_map: dict[str, dict[str, int]] = defaultdict(
        lambda: {
            "sucesso": 0,
            "degradado": 0,
            "bloqueado_ou_ajuda": 0,
            "erro_api": 0,
            "http_429_503_504": 0,
        }
    )
    for item in pipeline_events:
        dt = _parse_iso_timestamp(item.get("timestamp"))
        if dt is None:
            continue
        key = dt.strftime(fmt)
        st = str(item.get("status_api") or "")
        if st in ("sucesso", "sucesso_com_encaminhamento_ajuda"):
            series_map[key]["sucesso"] += 1
        elif st in ("sucesso_degradado", "sucesso_degradado_com_encaminhamento_ajuda"):
            series_map[key]["degradado"] += 1
        elif st in ("bloqueado_guardrail", "encaminhamento_ajuda"):
            series_map[key]["bloqueado_ou_ajuda"] += 1
        else:
            series_map[key]["erro_api"] += 1

    for item in inbound_events:
        if item.get("status_code") not in (429, 503, 504):
            continue
        dt = _parse_iso_timestamp(item.get("timestamp"))
        if dt is None:
            continue
        series_map[dt.strftime(fmt)]["http_429_503_504"] += 1

    time_series = [
        {"bucket": bucket_key, **series_map[bucket_key]}
        for bucket_key in sorted(series_map.keys())
    ]

    total_pipelines = len(pipeline_events)
    total_rag = len(rag_events)
    rag_fallback_count = rag_engine_counts.get("chromadb_local_fallback", 0)

    return {
        "generated_at": reference_now.isoformat(timespec="seconds").replace("+00:00", "Z"),
        "log_dir": str(root),
        "window_hours": hours,
        "records_loaded": {
            "performance": len(perf_records),
            "access": len(access_records),
            "application": len(app_records),
            "error": len(err_records),
            "audit": len(audit_records),
            "malformed_skipped": malformed_total,
        },
        "kpis": {
            "pipeline_executions": total_pipelines,
            "e2e_latency": summarize_latencies(e2e_all),
            "sla_timeout_ms": 110_000,
            "sla_exceeded_count": sla_exceeded_count,
            "degraded_count": degraded_count,
            "degraded_rate_pct": round((degraded_count / total_pipelines) * 100.0, 2) if total_pipelines else 0.0,
            "rag_searches": total_rag,
            "rag_fallback_rate_pct": round((rag_fallback_count / total_rag) * 100.0, 2) if total_rag else 0.0,
            "rag_zero_hit_rate_pct": round((rag_zero_hit_count / total_rag) * 100.0, 2) if total_rag else 0.0,
            "outbound_calls": len(outbound_events),
            "outbound_errors": outbound_errors,
            "outbound_error_rate_pct": round((outbound_errors / len(outbound_events)) * 100.0, 2) if outbound_events else 0.0,
            "retries_scheduled": retries_scheduled,
            "total_input_tokens": total_input_tokens,
            "total_output_tokens": total_output_tokens,
            "total_tokens": total_tokens,
            "http_requests": len(inbound_events),
            "http_429_busy": http_429_count,
            "http_503_unavailable": http_503_count,
            "http_504_timeout": http_504_count,
            "post_timeout_lock_releases": post_timeout_releases,
            "errors_logged": len(err_records),
        },
        "pipeline": {
            "by_pattern": {
                pattern: summarize_latencies(vals)
                for pattern, vals in sorted(e2e_by_pattern.items())
            },
            "status_api_counts": dict(status_api_counts),
            "nodes": {
                node: {
                    **summarize_latencies(vals),
                    "statuses": dict(node_status_counts[node]),
                }
                for node, vals in sorted(
                    node_latencies.items(),
                    key=lambda kv: -(sum(kv[1]) / len(kv[1])) if kv[1] else 0.0,
                )
            },
            "nodes_by_pattern": {
                pattern: {
                    node: round(sum(vals) / len(vals), 2)
                    for node, vals in nodes_map.items()
                    if vals
                }
                for pattern, nodes_map in sorted(node_by_pattern.items())
            },
            "reflexion_runs": reflexion_runs,
            "reflexion_avg_iterations": round(reflexion_iterations_total / reflexion_runs, 2) if reflexion_runs else 0.0,
            "rewoo_runs": rewoo_runs,
            "rewoo_avg_steps": round(rewoo_steps_total / rewoo_runs, 2) if rewoo_runs else 0.0,
            "rewoo_downgrades": rewoo_downgrades,
        },
        "rag": {
            "total_latency": summarize_latencies(rag_total_ms),
            "embedding_latency": summarize_latencies(rag_embed_ms),
            "chromadb_latency": summarize_latencies(rag_chroma_ms),
            "engine_counts": dict(rag_engine_counts),
            "fallback_reasons": dict(rag_fallback_reasons),
            "zero_hit_count": rag_zero_hit_count,
            "query_expanded_count": rag_expanded_count,
            "avg_programs_returned": round(sum(rag_programs_counts) / len(rag_programs_counts), 2)
            if rag_programs_counts
            else 0.0,
            "similarity_avg": round(sum(similarity_values) / len(similarity_values), 4)
            if similarity_values
            else None,
            "similarity_histogram": similarity_histogram,
        },
        "outbound": {
            "by_model": outbound_summary,
            "tokens_by_agent": {
                agent: dict(vals)
                for agent, vals in sorted(
                    tokens_by_agent.items(), key=lambda kv: (-kv[1]["total"], -kv[1]["calls"], kv[0])
                )
            },
        },
        "http": {
            "status_counts": dict(http_status_counts),
            "by_route": {
                route: summarize_latencies(vals)
                for route, vals in sorted(http_latencies_by_route.items())
            },
        },
        "governance": {
            "guardrail_decisions": len(guardrail_events),
            "in_scope": guardrail_in_scope,
            "out_of_scope": guardrail_out_of_scope,
            "dual_response": guardrail_dual_response,
            "p02_cpf_detected": guardrail_p02_cpf,
            "block_types": dict(guardrail_blocks),
            "support_categories": dict(guardrail_support),
            "circuit_breaker_transitions": dict(cb_transitions),
            "degradation_kinds": dict(degradation_kinds),
            "error_categories": dict(error_categories),
        },
        "time_series": {
            "granularity": "minute" if use_minute_bucket else "hour",
            "points": time_series,
        },
    }
