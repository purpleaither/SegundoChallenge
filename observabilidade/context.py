"""Correlação de contexto (`contextvars`) e acumulador em RAM de métricas por execução."""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any, Iterator
from uuid import uuid4

_REQUEST_ID_VAR: ContextVar[str | None] = ContextVar("guia_request_id", default=None)
_SOURCE_VAR: ContextVar[str] = ContextVar("guia_log_source", default="direct")
_CURRENT_NODE_VAR: ContextVar[str | None] = ContextVar("guia_current_node", default=None)
_COLLECTOR_VAR: ContextVar["ExecutionMetricsCollector | None"] = ContextVar(
    "guia_metrics_collector", default=None
)
_REQUEST_META_VAR: ContextVar[dict[str, Any] | None] = ContextVar("guia_request_meta", default=None)


@dataclass
class ExecutionMetricsCollector:
    """Acumula métricas técnicas (sem PII) de nós, RAG e LLM durante uma execução."""

    lock_wait_ms: float = 0.0
    lock_hold_ms: float | None = None
    post_timeout: bool = False
    initial_pattern: str | None = None
    nodes: list[dict[str, Any]] = field(default_factory=list)
    rag_searches: list[dict[str, Any]] = field(default_factory=list)
    llm_calls: list[dict[str, Any]] = field(default_factory=list)
    retries_count: int = 0
    _node_iterations: dict[str, int] = field(default_factory=dict)

    def record_node(
        self,
        node: str,
        duration_ms: float,
        model: str | None = None,
        status: str = "ok",
    ) -> None:
        count = self._node_iterations.get(node, 0) + 1
        self._node_iterations[node] = count
        entry: dict[str, Any] = {
            "node": node,
            "duration_ms": round(duration_ms, 2),
            "model": model,
            "status": status,
        }
        if count > 1 or node.startswith("reflexion_"):
            entry["iteration"] = count
        self.nodes.append(entry)

    def record_rag_search(self, metric: dict[str, Any]) -> None:
        self.rag_searches.append(dict(metric))

    def record_llm_call(self, metric: dict[str, Any]) -> None:
        self.llm_calls.append(dict(metric))

    def increment_retry(self) -> None:
        self.retries_count += 1

    def build_rag_summary(self, programs_final_count: int) -> dict[str, Any]:
        if not self.rag_searches:
            return {
                "searches_count": 0,
                "engine_primary_count": 0,
                "engine_fallback_count": 0,
                "total_rag_ms": 0.0,
                "total_embedding_ms": 0.0,
                "total_chromadb_ms": 0.0,
                "programs_final_count": programs_final_count,
                "similarity_min": None,
                "similarity_avg": None,
                "similarity_max": None,
                "zero_hit": programs_final_count == 0,
            }

        primary = sum(1 for item in self.rag_searches if item.get("engine") == "ollama_bge_m3")
        fallback = sum(
            1 for item in self.rag_searches if item.get("engine") == "chromadb_local_fallback"
        )
        total_rag_ms = sum(float(item.get("total_ms") or 0.0) for item in self.rag_searches)
        total_embed_ms = sum(float(item.get("embedding_ms") or 0.0) for item in self.rag_searches)
        total_chroma_ms = sum(
            float(item.get("chromadb_query_ms") or 0.0) for item in self.rag_searches
        )
        mins = [
            float(item["similarity_min"])
            for item in self.rag_searches
            if item.get("similarity_min") is not None
        ]
        avgs = [
            float(item["similarity_avg"])
            for item in self.rag_searches
            if item.get("similarity_avg") is not None
        ]
        maxs = [
            float(item["similarity_max"])
            for item in self.rag_searches
            if item.get("similarity_max") is not None
        ]
        return {
            "searches_count": len(self.rag_searches),
            "engine_primary_count": primary,
            "engine_fallback_count": fallback,
            "total_rag_ms": round(total_rag_ms, 2),
            "total_embedding_ms": round(total_embed_ms, 2),
            "total_chromadb_ms": round(total_chroma_ms, 2),
            "programs_final_count": programs_final_count,
            "similarity_min": round(min(mins), 4) if mins else None,
            "similarity_avg": round(sum(avgs) / len(avgs), 4) if avgs else None,
            "similarity_max": round(max(maxs), 4) if maxs else None,
            "zero_hit": programs_final_count == 0,
        }

    def build_llm_summary(self) -> dict[str, Any]:
        providers: list[str] = []
        models: list[str] = []
        total_ms = 0.0
        input_tokens_vals: list[int] = []
        output_tokens_vals: list[int] = []
        total_tokens_vals: list[int] = []

        for item in self.llm_calls:
            total_ms += float(item.get("latency_ms") or 0.0)
            prov = item.get("provider")
            if isinstance(prov, str) and prov and prov not in providers:
                providers.append(prov)
            mod = item.get("model")
            if isinstance(mod, str) and mod and mod not in models:
                models.append(mod)
            if isinstance(item.get("input_tokens"), int):
                input_tokens_vals.append(item["input_tokens"])
            if isinstance(item.get("output_tokens"), int):
                output_tokens_vals.append(item["output_tokens"])
            if isinstance(item.get("total_tokens"), int):
                total_tokens_vals.append(item["total_tokens"])

        in_sum = sum(input_tokens_vals) if input_tokens_vals else None
        out_sum = sum(output_tokens_vals) if output_tokens_vals else None
        tot_sum = (
            sum(total_tokens_vals)
            if total_tokens_vals
            else ((in_sum or 0) + (out_sum or 0) if (in_sum is not None or out_sum is not None) else None)
        )

        return {
            "calls_count": len(self.llm_calls),
            "retries_count": self.retries_count,
            "total_llm_ms": round(total_ms, 2),
            "providers_used": providers,
            "models_used": models,
            "input_tokens": in_sum,
            "output_tokens": out_sum,
            "total_tokens": tot_sum,
        }


def generate_request_id() -> str:
    return uuid4().hex[:16]


def get_request_id() -> str | None:
    return _REQUEST_ID_VAR.get()


def get_source() -> str:
    return _SOURCE_VAR.get()


def get_current_node() -> str | None:
    return _CURRENT_NODE_VAR.get()


def get_metrics_collector() -> ExecutionMetricsCollector | None:
    return _COLLECTOR_VAR.get()


def set_request_meta(**kwargs: Any) -> None:
    meta = _REQUEST_META_VAR.get()
    if meta is not None:
        meta.update(kwargs)


def get_request_meta() -> dict[str, Any]:
    meta = _REQUEST_META_VAR.get()
    return dict(meta) if meta is not None else {}


@contextmanager
def correlation_scope(
    request_id: str | None = None,
    source: str | None = None,
    with_collector: bool = False,
) -> Iterator[str]:
    """Abre um escopo de correlação herdando `request_id` existente ou gerando um novo."""
    rid = request_id or _REQUEST_ID_VAR.get() or generate_request_id()
    tok_rid = _REQUEST_ID_VAR.set(rid)
    tok_src = _SOURCE_VAR.set(source) if source is not None else None
    tok_meta = _REQUEST_META_VAR.set({}) if _REQUEST_META_VAR.get() is None else None
    tok_col = None
    if with_collector and _COLLECTOR_VAR.get() is None:
        tok_col = _COLLECTOR_VAR.set(ExecutionMetricsCollector())
    try:
        yield rid
    finally:
        if tok_col is not None:
            _COLLECTOR_VAR.reset(tok_col)
        if tok_meta is not None:
            _REQUEST_META_VAR.reset(tok_meta)
        if tok_src is not None:
            _SOURCE_VAR.reset(tok_src)
        _REQUEST_ID_VAR.reset(tok_rid)


@contextmanager
def node_scope(node_name: str) -> Iterator[None]:
    tok = _CURRENT_NODE_VAR.set(node_name)
    try:
        yield
    finally:
        _CURRENT_NODE_VAR.reset(tok)


def bind_metrics_collector(collector: ExecutionMetricsCollector):
    return _COLLECTOR_VAR.set(collector)


def reset_metrics_collector(token) -> None:
    _COLLECTOR_VAR.reset(token)
