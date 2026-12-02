"""Gerador offline (stdlib-only) de dashboard HTML/SVG de performance Multiagente + RAG."""

from __future__ import annotations

import argparse
from html import escape
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
from typing import Any

from .logger import DEFAULT_LOG_DIR
from .metrics_aggregator import aggregate_logs

_PALETTE = [
    "#1d4ed8",  # azul institucional
    "#0f766e",  # verde-petróleo
    "#d97706",  # âmbar
    "#7c3aed",  # violeta
    "#dc2626",  # vermelho erro
    "#0284c7",  # ciano
    "#4f46e5",  # índigo
    "#059669",  # esmeralda
    "#ea580c",  # laranja
    "#64748b",  # cinza ardósia
]


def _fmt_ms(val: float | None) -> str:
    if val is None:
        return "—"
    if val >= 1000:
        return f"{val / 1000.0:.2f} s"
    return f"{val:.1f} ms"


def _fmt_int(val: int | None) -> str:
    if val is None:
        return "0"
    return f"{val:,}".replace(",", ".")


def _empty_svg(mensagem: str, width: int = 620, height: int = 160) -> str:
    return (
        f'<svg viewBox="0 0 {width} {height}" class="chart-svg" role="img" aria-label="{escape(mensagem)}">'
        f'<rect x="1" y="1" width="{width - 2}" height="{height - 2}" rx="10" fill="#f8fafc" stroke="#e2e8f0" stroke-dasharray="5 5"/>'
        f'<text x="{width / 2}" y="{height / 2 + 4}" text-anchor="middle" fill="#64748b" font-size="13">{escape(mensagem)}</text>'
        "</svg>"
    )


def _svg_grouped_latency_by_pattern(by_pattern: dict[str, dict[str, Any]], sla_ms: int = 110_000) -> str:
    if not by_pattern:
        return _empty_svg("Sem execuções de pipeline registradas em performance.jsonl.")

    patterns = list(by_pattern.keys())
    width = 640
    row_h = 54
    top_pad = 36
    bottom_pad = 30
    left_pad = 148
    right_pad = 86
    height = top_pad + len(patterns) * row_h + bottom_pad
    chart_w = width - left_pad - right_pad

    max_val = max(
        [
            float(by_pattern[p].get(k) or 0.0)
            for p in patterns
            for k in ("p50_ms", "p95_ms", "p99_ms")
        ]
        or [1.0]
    )
    max_scale = max(max_val * 1.15, 10.0)

    parts = [
        f'<svg viewBox="0 0 {width} {height}" class="chart-svg" role="img" aria-label="Latência End-to-End por padrão">',
        '<g font-size="11" fill="#475569">',
        '<rect x="148" y="8" width="12" height="10" rx="2" fill="#1d4ed8"/><text x="165" y="17">p50</text>',
        '<rect x="206" y="8" width="12" height="10" rx="2" fill="#d97706"/><text x="223" y="17">p95</text>',
        '<rect x="264" y="8" width="12" height="10" rx="2" fill="#dc2626"/><text x="281" y="17">p99</text>',
        "</g>",
    ]

    for idx, pattern in enumerate(patterns):
        stats = by_pattern[pattern]
        y_base = top_pad + idx * row_h
        count = stats.get("count", 0)
        parts.append(
            f'<text x="{left_pad - 10}" y="{y_base + 18}" text-anchor="end" font-size="12" font-weight="600" fill="#0f172a">{escape(pattern)}</text>'
            f'<text x="{left_pad - 10}" y="{y_base + 33}" text-anchor="end" font-size="10" fill="#64748b">n={count}</text>'
        )
        series = [
            ("p50", stats.get("p50_ms") or 0.0, "#1d4ed8", 0),
            ("p95", stats.get("p95_ms") or 0.0, "#d97706", 13),
            ("p99", stats.get("p99_ms") or 0.0, "#dc2626", 26),
        ]
        for label, val, color, offset in series:
            bar_w = max(2.0, (float(val) / max_scale) * chart_w)
            tip = f"{pattern} — {label}: {_fmt_ms(float(val))} (n={count})"
            parts.append(
                f'<g><title>{escape(tip)}</title>'
                f'<rect x="{left_pad}" y="{y_base + offset}" width="{bar_w:.1f}" height="10" rx="3" fill="{color}"/>'
                f'<text x="{left_pad + bar_w + 6:.1f}" y="{y_base + offset + 9}" font-size="10" fill="#334155">{escape(_fmt_ms(float(val)))}</text>'
                "</g>"
            )

    if sla_ms <= max_scale:
        sla_x = left_pad + (sla_ms / max_scale) * chart_w
        parts.append(
            f'<line x1="{sla_x:.1f}" y1="{top_pad - 4}" x2="{sla_x:.1f}" y2="{height - bottom_pad}" stroke="#b91c1c" stroke-width="1.5" stroke-dasharray="4 4"/>'
            f'<text x="{sla_x:.1f}" y="{height - 10}" text-anchor="middle" font-size="10" fill="#b91c1c">SLA 110s</text>'
        )
    else:
        parts.append(
            f'<text x="{width - 10}" y="{height - 10}" text-anchor="end" font-size="10" fill="#0f766e">Todas as amostras abaixo do SLA de 110 s</text>'
        )

    parts.append("</svg>")
    return "".join(parts)


def _svg_node_breakdown(nodes: dict[str, dict[str, Any]]) -> str:
    if not nodes:
        return _empty_svg("Sem métricas por nó LangGraph registradas.")

    items = list(nodes.items())[:12]
    width = 640
    row_h = 38
    top_pad = 34
    bottom_pad = 16
    left_pad = 195
    right_pad = 92
    height = top_pad + len(items) * row_h + bottom_pad
    chart_w = width - left_pad - right_pad

    max_val = max(
        [max(float(s.get("avg_ms") or 0.0), float(s.get("p95_ms") or 0.0)) for _, s in items] or [1.0]
    )
    max_scale = max(max_val * 1.15, 10.0)

    parts = [
        f'<svg viewBox="0 0 {width} {height}" class="chart-svg" role="img" aria-label="Latência por nó LangGraph">',
        '<g font-size="11" fill="#475569">',
        f'<rect x="{left_pad}" y="8" width="12" height="10" rx="2" fill="#0f766e"/><text x="{left_pad + 17}" y="17">Média</text>',
        f'<rect x="{left_pad + 72}" y="8" width="12" height="10" rx="2" fill="#7c3aed"/><text x="{left_pad + 89}" y="17">p95</text>',
        "</g>",
    ]

    for idx, (node_name, stats) in enumerate(items):
        y = top_pad + idx * row_h
        avg_ms = float(stats.get("avg_ms") or 0.0)
        p95_ms = float(stats.get("p95_ms") or 0.0)
        w_avg = max(2.0, (avg_ms / max_scale) * chart_w)
        w_p95 = max(2.0, (p95_ms / max_scale) * chart_w)
        count = stats.get("count", 0)
        tip = f"{node_name}: média {_fmt_ms(avg_ms)} | p95 {_fmt_ms(p95_ms)} | execuções={count}"
        parts.append(
            f'<g><title>{escape(tip)}</title>'
            f'<text x="{left_pad - 10}" y="{y + 15}" text-anchor="end" font-size="11.5" font-weight="600" fill="#0f172a">{escape(node_name)}</text>'
            f'<text x="{left_pad - 10}" y="{y + 28}" text-anchor="end" font-size="10" fill="#64748b">n={count}</text>'
            f'<rect x="{left_pad}" y="{y + 4}" width="{w_avg:.1f}" height="10" rx="3" fill="#0f766e"/>'
            f'<text x="{left_pad + w_avg + 6:.1f}" y="{y + 13}" font-size="10" fill="#0f766e">{escape(_fmt_ms(avg_ms))}</text>'
            f'<rect x="{left_pad}" y="{y + 17}" width="{w_p95:.1f}" height="10" rx="3" fill="#7c3aed"/>'
            f'<text x="{left_pad + w_p95 + 6:.1f}" y="{y + 26}" font-size="10" fill="#5b21b6">{escape(_fmt_ms(p95_ms))}</text>'
            "</g>"
        )

    parts.append("</svg>")
    return "".join(parts)


def _svg_stacked_pattern_nodes(nodes_by_pattern: dict[str, dict[str, float]]) -> str:
    if not nodes_by_pattern:
        return _empty_svg("Sem composição empilhada de nós por padrão.")

    patterns = list(nodes_by_pattern.keys())
    all_nodes: list[str] = []
    for mapping in nodes_by_pattern.values():
        for node in mapping:
            if node not in all_nodes:
                all_nodes.append(node)
    color_by_node = {node: _PALETTE[idx % len(_PALETTE)] for idx, node in enumerate(all_nodes)}

    width = 640
    left_pad = 135
    right_pad = 84
    row_h = 44
    legend_rows = max(1, (len(all_nodes) + 3) // 4)
    top_pad = 24 + legend_rows * 18
    height = top_pad + len(patterns) * row_h + 20
    chart_w = width - left_pad - right_pad

    totals = {p: sum(nodes_by_pattern[p].values()) for p in patterns}
    max_total = max(totals.values() or [1.0])
    max_scale = max(max_total * 1.12, 10.0)

    parts = [
        f'<svg viewBox="0 0 {width} {height}" class="chart-svg" role="img" aria-label="Composição empilhada média de latência por padrão">'
    ]
    for idx, node in enumerate(all_nodes):
        col = idx % 4
        row = idx // 4
        lx = 12 + col * 155
        ly = 14 + row * 18
        parts.append(
            f'<rect x="{lx}" y="{ly - 9}" width="10" height="10" rx="2" fill="{color_by_node[node]}"/>'
            f'<text x="{lx + 14}" y="{ly}" font-size="10" fill="#334155">{escape(node[:22])}</text>'
        )

    for idx, pattern in enumerate(patterns):
        y = top_pad + idx * row_h
        parts.append(
            f'<text x="{left_pad - 10}" y="{y + 18}" text-anchor="end" font-size="12" font-weight="600" fill="#0f172a">{escape(pattern)}</text>'
        )
        cursor_x = float(left_pad)
        for node, avg_ms in nodes_by_pattern[pattern].items():
            seg_w = (avg_ms / max_scale) * chart_w
            if seg_w <= 0:
                continue
            tip = f"{pattern} → {node}: média {_fmt_ms(avg_ms)}"
            parts.append(
                f'<g><title>{escape(tip)}</title>'
                f'<rect x="{cursor_x:.1f}" y="{y + 4}" width="{max(1.5, seg_w):.1f}" height="22" fill="{color_by_node[node]}"/>'
                "</g>"
            )
            cursor_x += seg_w
        parts.append(
            f'<text x="{cursor_x + 6:.1f}" y="{y + 19}" font-size="10.5" font-weight="600" fill="#334155">{escape(_fmt_ms(totals[pattern]))}</text>'
        )

    parts.append("</svg>")
    return "".join(parts)


def _svg_rag_similarity_histogram(histogram: dict[str, int]) -> str:
    total = sum(histogram.values())
    if total == 0:
        return _empty_svg("Sem buscas RAG com similaridade calculada.")

    labels = list(histogram.keys())
    counts = [histogram[k] for k in labels]
    max_c = max(counts or [1])

    width = 620
    height = 210
    top_pad = 24
    bottom_pad = 44
    left_pad = 44
    right_pad = 20
    plot_w = width - left_pad - right_pad
    plot_h = height - top_pad - bottom_pad
    slot_w = plot_w / len(labels)
    bar_w = slot_w * 0.58

    colors = ["#dc2626", "#f59e0b", "#0284c7", "#0f766e", "#15803d"]
    parts = [
        f'<svg viewBox="0 0 {width} {height}" class="chart-svg" role="img" aria-label="Distribuição de similaridade RAG">',
        f'<line x1="{left_pad}" y1="{top_pad + plot_h}" x2="{width - right_pad}" y2="{top_pad + plot_h}" stroke="#cbd5e1"/>',
    ]
    for idx, (label, count) in enumerate(zip(labels, counts)):
        bh = (count / max_c) * plot_h if max_c else 0.0
        x = left_pad + idx * slot_w + (slot_w - bar_w) / 2
        y = top_pad + plot_h - bh
        pct = round((count / total) * 100.0, 1)
        tip = f"Faixa {label}: {count} busca(s) ({pct}%)"
        parts.append(
            f'<g><title>{escape(tip)}</title>'
            f'<rect x="{x:.1f}" y="{y:.1f}" width="{bar_w:.1f}" height="{max(1.0, bh):.1f}" rx="4" fill="{colors[idx % len(colors)]}"/>'
            f'<text x="{x + bar_w / 2:.1f}" y="{y - 5:.1f}" text-anchor="middle" font-size="10.5" font-weight="600" fill="#0f172a">{count}</text>'
            f'<text x="{x + bar_w / 2:.1f}" y="{top_pad + plot_h + 16}" text-anchor="middle" font-size="10.5" fill="#334155">{escape(label)}</text>'
            f'<text x="{x + bar_w / 2:.1f}" y="{top_pad + plot_h + 30}" text-anchor="middle" font-size="9.5" fill="#64748b">{pct}%</text>'
            "</g>"
        )
    parts.append("</svg>")
    return "".join(parts)


def _svg_rag_timing_and_engine(rag_data: dict[str, Any]) -> str:
    embed_avg = float((rag_data.get("embedding_latency") or {}).get("avg_ms") or 0.0)
    chroma_avg = float((rag_data.get("chromadb_latency") or {}).get("avg_ms") or 0.0)
    embed_p95 = float((rag_data.get("embedding_latency") or {}).get("p95_ms") or 0.0)
    chroma_p95 = float((rag_data.get("chromadb_latency") or {}).get("p95_ms") or 0.0)
    engines = rag_data.get("engine_counts") or {}
    if not engines and embed_avg == 0.0 and chroma_avg == 0.0:
        return _empty_svg("Sem eventos rag_retrieval registrados.")

    width = 620
    height = 170
    left_pad = 165
    right_pad = 90
    chart_w = width - left_pad - right_pad
    max_ms = max(embed_p95, chroma_p95, embed_avg, chroma_avg, 1.0) * 1.15

    rows = [
        ("Embedding (bge-m3)", embed_avg, embed_p95, "#1d4ed8"),
        ("Busca ChromaDB", chroma_avg, chroma_p95, "#0f766e"),
    ]
    parts = [
        f'<svg viewBox="0 0 {width} {height}" class="chart-svg" role="img" aria-label="Tempo Embedding vs ChromaDB">'
    ]
    for idx, (label, avg_v, p95_v, color) in enumerate(rows):
        y = 20 + idx * 52
        w_avg = max(2.0, (avg_v / max_ms) * chart_w)
        w_p95 = max(2.0, (p95_v / max_ms) * chart_w)
        parts.append(
            f'<text x="{left_pad - 10}" y="{y + 15}" text-anchor="end" font-size="11.5" font-weight="600" fill="#0f172a">{escape(label)}</text>'
            f'<rect x="{left_pad}" y="{y + 2}" width="{w_avg:.1f}" height="12" rx="3" fill="{color}"/>'
            f'<text x="{left_pad + w_avg + 6:.1f}" y="{y + 12}" font-size="10" fill="#0f172a">média {_fmt_ms(avg_v)}</text>'
            f'<rect x="{left_pad}" y="{y + 18}" width="{w_p95:.1f}" height="12" rx="3" fill="{color}" fill-opacity="0.45"/>'
            f'<text x="{left_pad + w_p95 + 6:.1f}" y="{y + 28}" font-size="10" fill="#475569">p95 {_fmt_ms(p95_v)}</text>'
        )

    primary = engines.get("ollama_bge_m3", 0)
    fallback = engines.get("chromadb_local_fallback", 0)
    total_eng = max(1, primary + fallback)
    w_prim = (primary / total_eng) * chart_w
    w_fb = (fallback / total_eng) * chart_w
    y_eng = 132
    parts.append(
        f'<text x="{left_pad - 10}" y="{y_eng + 14}" text-anchor="end" font-size="11.5" font-weight="600" fill="#0f172a">Motor RAG</text>'
        f'<rect x="{left_pad}" y="{y_eng}" width="{w_prim:.1f}" height="20" rx="3" fill="#0f766e"/>'
        f'<rect x="{left_pad + w_prim:.1f}" y="{y_eng}" width="{w_fb:.1f}" height="20" rx="3" fill="#d97706"/>'
        f'<text x="{left_pad + chart_w + 8}" y="{y_eng + 14}" font-size="10" fill="#334155">{primary} bge-m3 / {fallback} local</text>'
    )
    parts.append("</svg>")
    return "".join(parts)


def _svg_time_series(points: list[dict[str, Any]], granularity: str) -> str:
    if not points:
        return _empty_svg("Sem série temporal registrada no período selecionado.")

    visible = points[-24:]
    width = 640
    height = 220
    top_pad = 34
    bottom_pad = 54
    left_pad = 40
    right_pad = 16
    plot_w = width - left_pad - right_pad
    plot_h = height - top_pad - bottom_pad
    slot_w = plot_w / len(visible)
    bar_w = max(8.0, min(32.0, slot_w * 0.65))

    max_y = max(
        [
            p["sucesso"] + p["degradado"] + p["bloqueado_ou_ajuda"] + p["erro_api"] + p["http_429_503_504"]
            for p in visible
        ]
        or [1]
    )

    series_meta = [
        ("sucesso", "#0f766e", "Sucesso"),
        ("degradado", "#d97706", "Degradado"),
        ("bloqueado_ou_ajuda", "#1d4ed8", "Guardrail/Ajuda"),
        ("erro_api", "#dc2626", "Erro API"),
        ("http_429_503_504", "#7c3aed", "HTTP 429/503/504"),
    ]
    parts = [
        f'<svg viewBox="0 0 {width} {height}" class="chart-svg" role="img" aria-label="Série temporal de volume e status">',
    ]
    for idx, (_, color, label) in enumerate(series_meta):
        lx = left_pad + idx * 118
        parts.append(
            f'<rect x="{lx}" y="8" width="10" height="10" rx="2" fill="{color}"/>'
            f'<text x="{lx + 14}" y="17" font-size="10" fill="#334155">{escape(label)}</text>'
        )

    parts.append(
        f'<line x1="{left_pad}" y1="{top_pad + plot_h}" x2="{width - right_pad}" y2="{top_pad + plot_h}" stroke="#cbd5e1"/>'
    )
    for idx, pt in enumerate(visible):
        x = left_pad + idx * slot_w + (slot_w - bar_w) / 2
        y_cursor = float(top_pad + plot_h)
        for key, color, label in series_meta:
            val = int(pt.get(key) or 0)
            if val <= 0:
                continue
            bh = (val / max_y) * plot_h
            y_cursor -= bh
            tip = f"{pt['bucket']} ({granularity}) — {label}: {val}"
            parts.append(
                f'<g><title>{escape(tip)}</title>'
                f'<rect x="{x:.1f}" y="{y_cursor:.1f}" width="{bar_w:.1f}" height="{max(1.5, bh):.1f}" fill="{color}"/>'
                "</g>"
            )
        short_label = pt["bucket"][-5:]
        if len(visible) <= 12 or idx % 2 == 0:
            parts.append(
                f'<text x="{x + bar_w / 2:.1f}" y="{top_pad + plot_h + 16}" text-anchor="middle" font-size="9.5" fill="#475569">{escape(short_label)}</text>'
            )

    parts.append("</svg>")
    return "".join(parts)


def _svg_horizontal_counts(title: str, counts: dict[str, int], color: str = "#1d4ed8") -> str:
    if not counts:
        return _empty_svg(f"Sem eventos registrados para {title}.")

    items = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[:10]
    max_v = max(v for _, v in items) or 1
    width = 600
    row_h = 30
    left_pad = 215
    right_pad = 55
    height = 20 + len(items) * row_h + 12
    chart_w = width - left_pad - right_pad

    parts = [f'<svg viewBox="0 0 {width} {height}" class="chart-svg" role="img" aria-label="{escape(title)}">']
    for idx, (label, val) in enumerate(items):
        y = 14 + idx * row_h
        bw = max(2.0, (val / max_v) * chart_w)
        parts.append(
            f'<g><title>{escape(label)}: {val}</title>'
            f'<text x="{left_pad - 10}" y="{y + 14}" text-anchor="end" font-size="11" fill="#0f172a">{escape(label[:30])}</text>'
            f'<rect x="{left_pad}" y="{y + 3}" width="{bw:.1f}" height="15" rx="3" fill="{color}"/>'
            f'<text x="{left_pad + bw + 6:.1f}" y="{y + 14}" font-size="11" font-weight="600" fill="#334155">{val}</text>'
            "</g>"
        )
    parts.append("</svg>")
    return "".join(parts)


def render_html_dashboard(summary: dict[str, Any]) -> str:
    """Renderiza dashboard HTML/SVG 100% offline (sem CDNs externas) com conformidade LGPD."""
    kpis = summary["kpis"]
    e2e = kpis["e2e_latency"]
    pipeline = summary["pipeline"]
    rag = summary["rag"]
    outbound = summary["outbound"]
    gov = summary["governance"]
    ts = summary["time_series"]

    svg_e2e = _svg_grouped_latency_by_pattern(pipeline["by_pattern"], sla_ms=kpis["sla_timeout_ms"])
    svg_nodes = _svg_node_breakdown(pipeline["nodes"])
    svg_stacked = _svg_stacked_pattern_nodes(pipeline["nodes_by_pattern"])
    svg_rag_timing = _svg_rag_timing_and_engine(rag)
    svg_rag_sim = _svg_rag_similarity_histogram(rag["similarity_histogram"])
    svg_ts = _svg_time_series(ts["points"], ts["granularity"])
    svg_guardrail = _svg_horizontal_counts(
        "Guardrail e Apoio",
        {
            **{f"bloqueio:{k}": v for k, v in gov["block_types"].items()},
            **{f"apoio:{k}": v for k, v in gov["support_categories"].items()},
            **({"p02_cpf_detectado": gov["p02_cpf_detected"]} if gov["p02_cpf_detected"] else {}),
        },
        color="#0f766e",
    )
    svg_errors = _svg_horizontal_counts(
        "Categorias de Erro e Resiliência",
        {
            **{f"erro:{k}": v for k, v in gov["error_categories"].items()},
            **{f"cb:{k}": v for k, v in gov["circuit_breaker_transitions"].items()},
            **{f"degrad:{k}": v for k, v in gov["degradation_kinds"].items()},
        },
        color="#dc2626",
    )

    outbound_rows = "".join(
        "<tr>"
        f"<td>{escape(row['provider'])}</td>"
        f"<td><code>{escape(row['model'])}</code></td>"
        f"<td>{escape(row['tier'])}</td>"
        f"<td class='num'>{row['calls']}</td>"
        f"<td class='num'>{row['errors']} ({row['error_rate_pct']}%)</td>"
        f"<td class='num'>{escape(_fmt_ms(row['p50_ms']))}</td>"
        f"<td class='num'>{escape(_fmt_ms(row['p95_ms']))}</td>"
        f"<td class='num'>{escape(_fmt_int(row['input_tokens']))} / {escape(_fmt_int(row['output_tokens']))}</td>"
        "</tr>"
        for row in outbound["by_model"]
    ) or "<tr><td colspan='8' class='empty'>Sem chamadas outbound registradas.</td></tr>"

    token_agent_rows = "".join(
        "<tr>"
        f"<td><code>{escape(agent)}</code></td>"
        f"<td class='num'>{vals['calls']}</td>"
        f"<td class='num'>{escape(_fmt_int(vals['input']))}</td>"
        f"<td class='num'>{escape(_fmt_int(vals['output']))}</td>"
        f"<td class='num'><strong>{escape(_fmt_int(vals['total']))}</strong></td>"
        "</tr>"
        for agent, vals in outbound["tokens_by_agent"].items()
    ) or "<tr><td colspan='5' class='empty'>Sem telemetria de tokens registrada.</td></tr>"

    window_label = f"Últimas {summary['window_hours']}h" if summary.get("window_hours") else "Todo o histórico disponível"
    records_info = summary["records_loaded"]

    return f"""<!DOCTYPE html>
<html lang="pt-BR">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>GuIA Social — Painel de Observabilidade e Performance</title>
  <style>
    :root {{
      --bg: #f1f5f9;
      --card: #ffffff;
      --ink: #0f172a;
      --muted: #475569;
      --border: #e2e8f0;
      --primary: #1d4ed8;
      --ok: #0f766e;
      --warn: #d97706;
      --err: #dc2626;
    }}
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0;
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
      background: var(--bg);
      color: var(--ink);
      line-height: 1.45;
    }}
    header {{
      background: #0f172a;
      color: #f8fafc;
      padding: 20px 28px;
      border-bottom: 4px solid var(--primary);
    }}
    header h1 {{ margin: 0 0 6px; font-size: 1.4rem; }}
    header .meta {{ color: #cbd5e1; font-size: 0.85rem; display: flex; flex-wrap: wrap; gap: 16px; }}
    main {{ max-width: 1360px; margin: 0 auto; padding: 22px 24px 48px; }}
    .toolbar {{
      display: flex; flex-wrap: wrap; gap: 8px; margin-bottom: 18px; align-items: center;
    }}
    .toolbar button {{
      border: 1px solid var(--border); background: var(--card); color: var(--ink);
      padding: 6px 12px; border-radius: 8px; cursor: pointer; font-size: 0.85rem; font-weight: 600;
    }}
    .toolbar button.active {{ background: var(--primary); color: #fff; border-color: var(--primary); }}
    .kpi-grid {{
      display: grid; grid-template-columns: repeat(auto-fit, minmax(195px, 1fr));
      gap: 12px; margin-bottom: 22px;
    }}
    .kpi {{
      background: var(--card); border: 1px solid var(--border); border-radius: 12px;
      padding: 14px 16px; box-shadow: 0 1px 2px rgba(15, 23, 42, 0.04);
    }}
    .kpi .label {{ font-size: 0.78rem; color: var(--muted); text-transform: uppercase; letter-spacing: 0.04em; }}
    .kpi .value {{ font-size: 1.45rem; font-weight: 700; margin: 4px 0 2px; }}
    .kpi .sub {{ font-size: 0.8rem; color: var(--muted); }}
    .grid-2 {{
      display: grid; grid-template-columns: repeat(auto-fit, minmax(520px, 1fr)); gap: 18px; margin-bottom: 18px;
    }}
    .panel {{
      background: var(--card); border: 1px solid var(--border); border-radius: 12px;
      padding: 16px 18px; box-shadow: 0 1px 2px rgba(15, 23, 42, 0.04);
    }}
    .panel h2 {{ margin: 0 0 4px; font-size: 1.05rem; }}
    .panel p.desc {{ margin: 0 0 12px; font-size: 0.83rem; color: var(--muted); }}
    .chart-svg {{ width: 100%; height: auto; display: block; }}
    table {{ width: 100%; border-collapse: collapse; font-size: 0.84rem; }}
    th, td {{ padding: 8px 10px; border-bottom: 1px solid var(--border); text-align: left; }}
    th {{ background: #f8fafc; font-weight: 600; color: var(--muted); font-size: 0.78rem; text-transform: uppercase; }}
    td.num, th.num {{ text-align: right; font-variant-numeric: tabular-nums; }}
    td.empty {{ text-align: center; color: var(--muted); padding: 18px; }}
    code {{ background: #f1f5f9; padding: 2px 5px; border-radius: 4px; font-size: 0.8rem; }}
    .badge {{
      display: inline-block; padding: 2px 8px; border-radius: 999px; font-size: 0.75rem; font-weight: 600;
      background: #e0f2fe; color: #0369a1;
    }}
    .privacy-note {{
      margin-top: 24px; padding: 12px 16px; border-radius: 10px; background: #ecfdf5;
      border: 1px solid #a7f3d0; color: #065f46; font-size: 0.84rem;
    }}
    .hidden {{ display: none !important; }}
    @media (max-width: 640px) {{
      .grid-2 {{ grid-template-columns: 1fr; }}
    }}
  </style>
</head>
<body>
  <header>
    <h1>GuIA Social — Observabilidade e Performance (Multiagente + RAG)</h1>
    <div class="meta">
      <span><strong>Gerado em:</strong> {escape(summary["generated_at"])}</span>
      <span><strong>Janela:</strong> {escape(window_label)}</span>
      <span><strong>Eventos lidos:</strong> perf={records_info["performance"]} · access={records_info["access"]} · app={records_info["application"]} · error={records_info["error"]} · audit={records_info["audit"]}</span>
      <span><strong>LGPD / RNF05:</strong> 100% telemetria técnica sem PII</span>
    </div>
  </header>

  <main>
    <div class="toolbar" role="group" aria-label="Filtrar seções do painel">
      <button type="button" class="active" data-filter="all">Visão Geral</button>
      <button type="button" data-filter="multiagente">Multiagente</button>
      <button type="button" data-filter="rag">RAG</button>
      <button type="button" data-filter="outbound">APIs &amp; Tokens</button>
      <button type="button" data-filter="governanca">Governança &amp; Erros</button>
    </div>

    <section class="kpi-grid">
      <div class="kpi">
        <div class="label">Execuções Pipeline</div>
        <div class="value">{kpis["pipeline_executions"]}</div>
        <div class="sub">HTTP: {kpis["http_requests"]} · Degradadas: {kpis["degraded_count"]} ({kpis["degraded_rate_pct"]}%)</div>
      </div>
      <div class="kpi">
        <div class="label">Latência End-to-End</div>
        <div class="value">{escape(_fmt_ms(e2e["p50_ms"]))}</div>
        <div class="sub">p95: {escape(_fmt_ms(e2e["p95_ms"]))} · p99: {escape(_fmt_ms(e2e["p99_ms"]))} · SLA&gt;110s: {kpis["sla_exceeded_count"]}</div>
      </div>
      <div class="kpi">
        <div class="label">Buscas RAG</div>
        <div class="value">{kpis["rag_searches"]}</div>
        <div class="sub">Fallback local: {kpis["rag_fallback_rate_pct"]}% · Zero-hit: {kpis["rag_zero_hit_rate_pct"]}%</div>
      </div>
      <div class="kpi">
        <div class="label">Chamadas Outbound</div>
        <div class="value">{kpis["outbound_calls"]}</div>
        <div class="sub">Erros: {kpis["outbound_errors"]} ({kpis["outbound_error_rate_pct"]}%) · Retries: {kpis["retries_scheduled"]}</div>
      </div>
      <div class="kpi">
        <div class="label">Uso de Tokens LLM</div>
        <div class="value">{escape(_fmt_int(kpis["total_tokens"]))}</div>
        <div class="sub">In: {escape(_fmt_int(kpis["total_input_tokens"]))} · Out: {escape(_fmt_int(kpis["total_output_tokens"]))}</div>
      </div>
      <div class="kpi">
        <div class="label">Contenção &amp; Erros HTTP</div>
        <div class="value">{kpis["http_429_busy"]} / {kpis["http_503_unavailable"]} / {kpis["http_504_timeout"]}</div>
        <div class="sub">429 busy · 503 indisp. · 504 timeout (pós-504: {kpis["post_timeout_lock_releases"]})</div>
      </div>
    </section>

    <div class="grid-2" data-section="multiagente">
      <section class="panel">
        <h2>1. Latência End-to-End por Padrão de Execução</h2>
        <p class="desc">Percentis p50 / p95 / p99 comparados ao limite de timeout de 110 s (<code>/api/orientar</code>).</p>
        {svg_e2e}
      </section>
      <section class="panel">
        <h2>2. Latência por Nó LangGraph (Média vs p95)</h2>
        <p class="desc">Identifica gargalos cognitivos vs recuperação vetorial ao longo dos 12 nós do grafo.</p>
        {svg_nodes}
      </section>
    </div>

    <div class="grid-2" data-section="multiagente">
      <section class="panel">
        <h2>3. Composição Empilhada Média por Padrão</h2>
        <p class="desc">Contribuição média de cada nó no tempo total. Reflexion média: <strong>{pipeline["reflexion_avg_iterations"]}</strong> iterações · ReWOO média: <strong>{pipeline["rewoo_avg_steps"]}</strong> passos · Downgrades ReWOO→Padrão: <strong>{pipeline["rewoo_downgrades"]}</strong>.</p>
        {svg_stacked}
      </section>
      <section class="panel">
        <h2>4. Série Temporal Operacional ({escape(ts["granularity"])})</h2>
        <p class="desc">Volume de execuções por janela temporal, status operacional e ocorrências HTTP 429/503/504.</p>
        {svg_ts}
      </section>
    </div>

    <div class="grid-2" data-section="rag">
      <section class="panel">
        <h2>5. RAG — Embedding vs ChromaDB e Motor Utilizado</h2>
        <p class="desc">Decomposição de tempo entre geração de embedding (<code>bge-m3</code>) e consulta vetorial, além da taxa de fallback local. Programas médios/busca: <strong>{rag["avg_programs_returned"]}</strong>.</p>
        {svg_rag_timing}
      </section>
      <section class="panel">
        <h2>6. RAG — Distribuição de Similaridade</h2>
        <p class="desc">Similaridade média: <strong>{rag["similarity_avg"] if rag["similarity_avg"] is not None else "—"}</strong> · Limiares de referência: <code>0.25</code> (local) e <code>0.532</code> (<code>bge-m3</code>).</p>
        {svg_rag_sim}
      </section>
    </div>

    <div class="grid-2" data-section="outbound">
      <section class="panel">
        <h2>7. Saúde e Latência por Provedor / Modelo / Tier</h2>
        <p class="desc">Chamadas de saída a Gemini, Ollama (LLM e embeddings) e OpenAI-compatible.</p>
        <table>
          <thead>
            <tr>
              <th>Provedor</th><th>Modelo</th><th>Tier</th>
              <th class="num">Chamadas</th><th class="num">Erros</th>
              <th class="num">p50</th><th class="num">p95</th><th class="num">Tokens (In/Out)</th>
            </tr>
          </thead>
          <tbody>{outbound_rows}</tbody>
        </table>
      </section>
      <section class="panel">
        <h2>8. Consumo de Tokens por Agente</h2>
        <p class="desc">Agregação a partir de <code>usage_metadata</code> (Gemini), <code>eval_count</code> (Ollama) e <code>usage</code> (OpenAI-compat).</p>
        <table>
          <thead>
            <tr>
              <th>Agente</th><th class="num">Chamadas</th>
              <th class="num">Input</th><th class="num">Output</th><th class="num">Total</th>
            </tr>
          </thead>
          <tbody>{token_agent_rows}</tbody>
        </table>
      </section>
    </div>

    <div class="grid-2" data-section="governanca">
      <section class="panel">
        <h2>9. Auditoria Guardrail &amp; Proteção (Sem PII)</h2>
        <p class="desc">Decisões: <strong>{gov["guardrail_decisions"]}</strong> (no escopo: {gov["in_scope"]}, fora/bloqueado: {gov["out_of_scope"]}, resposta dupla: {gov["dual_response"]}).</p>
        {svg_guardrail}
      </section>
      <section class="panel">
        <h2>10. Categorias de Erro, Circuit Breaker e Degradações</h2>
        <p class="desc">Visão consolidada de falhas sanitizadas, transições do circuit breaker e acionamentos das camadas de resiliência.</p>
        {svg_errors}
      </section>
    </div>

    <div class="privacy-note">
      <strong>Conformidade LGPD / RNF05:</strong> este relatório é gerado localmente a partir de logs técnicos estruturados sob política de allowlist. Nenhum relato de cidadão, CPF, perfil socioeconômico, prompt, resposta gerada, áudio ou chave de API é coletado ou exibido.
    </div>
  </main>

  <script>
    (function() {{
      var buttons = document.querySelectorAll('.toolbar button[data-filter]');
      var sections = document.querySelectorAll('[data-section]');
      buttons.forEach(function(btn) {{
        btn.addEventListener('click', function() {{
          var target = btn.getAttribute('data-filter');
          buttons.forEach(function(b) {{ b.classList.toggle('active', b === btn); }});
          sections.forEach(function(sec) {{
            var show = target === 'all' || sec.getAttribute('data-section') === target;
            sec.classList.toggle('hidden', !show);
          }});
        }});
      }});
    }})();
  </script>
</body>
</html>
"""


def generate_report(
    log_dir: str | Path = DEFAULT_LOG_DIR,
    out_html: str | Path | None = None,
    out_json: str | Path | None = None,
    *,
    hours: float | None = None,
    include_rotated: bool = True,
) -> dict[str, Any]:
    """Lê os logs JSONL, grava o dashboard HTML/SVG e o resumo JSON e retorna o resumo."""
    log_path = Path(log_dir)
    summary = aggregate_logs(log_path, hours=hours, include_rotated=include_rotated)
    html_content = render_html_dashboard(summary)

    html_target = Path(out_html) if out_html is not None else (log_path / "reports" / "performance.html")
    json_target = Path(out_json) if out_json is not None else (html_target.parent / "summary.json")

    html_target.parent.mkdir(parents=True, exist_ok=True)
    html_target.write_text(html_content, encoding="utf-8")

    json_target.parent.mkdir(parents=True, exist_ok=True)
    json_target.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")

    return {
        "summary": summary,
        "html_path": str(html_target),
        "json_path": str(json_target),
    }


def serve_dashboard(
    log_dir: str | Path = DEFAULT_LOG_DIR,
    *,
    port: int = 8050,
    hours: float | None = None,
) -> None:
    """Sobe servidor local somente-leitura em 127.0.0.1 que atualiza o dashboard a cada refresh."""
    log_path = Path(log_dir)

    class _DashboardHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            if self.path in ("/", "/index.html", "/performance.html"):
                summary = aggregate_logs(log_path, hours=hours)
                body = render_html_dashboard(summary).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            if self.path == "/summary.json":
                summary = aggregate_logs(log_path, hours=hours)
                body = json.dumps(summary, ensure_ascii=False, indent=2).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            self.send_error(404, "Not Found")

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

    server = HTTPServer(("127.0.0.1", port), _DashboardHandler)
    print(f"Dashboard local de observabilidade disponível em http://127.0.0.1:{port} (Ctrl+C para encerrar)", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Gera ou serve localmente o dashboard HTML/SVG de performance do GuIA Social."
    )
    parser.add_argument(
        "--log-dir",
        default=str(DEFAULT_LOG_DIR),
        help="Diretório contendo os arquivos *.jsonl (padrão: logs/).",
    )
    parser.add_argument(
        "--out",
        default=None,
        help="Caminho do HTML de saída (padrão: <log-dir>/reports/performance.html).",
    )
    parser.add_argument(
        "--json-out",
        default=None,
        help="Caminho do JSON agregado (padrão: summary.json ao lado do HTML).",
    )
    parser.add_argument(
        "--hours",
        type=float,
        default=None,
        help="Filtra eventos das últimas N horas (omitido = todo o histórico).",
    )
    parser.add_argument(
        "--no-rotated",
        action="store_true",
        help="Lê apenas os arquivos ativos *.jsonl sem incluir backups rotacionados.",
    )
    parser.add_argument(
        "--serve",
        action="store_true",
        help="Inicia servidor HTTP local em 127.0.0.1 atualizando gráficos a cada acesso.",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=8050,
        help="Porta local usada com --serve (padrão: 8050).",
    )
    args = parser.parse_args(argv)

    if args.serve:
        serve_dashboard(args.log_dir, port=args.port, hours=args.hours)
        return 0

    result = generate_report(
        log_dir=args.log_dir,
        out_html=args.out,
        out_json=args.json_out,
        hours=args.hours,
        include_rotated=not args.no_rotated,
    )
    print(f"Relatório HTML gerado em: {result['html_path']}", flush=True)
    print(f"Resumo JSON gerado em:    {result['json_path']}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
