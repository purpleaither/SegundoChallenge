"""HTTP boundary for the repository's LangGraph pipeline. Never silently falls back to RAG."""
from __future__ import annotations

import os
import re
import sys
import threading
import time
import unicodedata
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from observabilidade import (
    ExecutionMetricsCollector,
    bind_metrics_collector,
    get_request_meta,
    log_event,
    reset_metrics_collector,
    sanitizar_mensagem_erro,
    sanitizar_traceback,
    should_include_stacktrace,
)

lock = threading.BoundedSemaphore(4)


class PipelineUnavailable(Exception):
    pass


class PipelineBusy(Exception):
    pass


def configured() -> bool:
    load_dotenv(ROOT / '.env', override=False)
    load_dotenv(ROOT / 'sistema_multiagente/.env', override=False)
    return bool(
        os.getenv('GOOGLE_API_KEY')
        or os.getenv('GEMINI_API_KEY')
        or os.getenv('LLM_FALLBACK_ORDER', '').strip()
    )


def warmup_pipeline() -> bool:
    """Pré-importa o grafo multiagente e aquece caches locais fora do caminho crítico da 1ª requisição."""
    try:
        import sistema_multiagente.graph  # noqa: F401
        from sistema_multiagente.rag import (
            VECTOR_DB_PATH,
            _mapa_programas,
            _obter_knowledge_base,
        )

        _mapa_programas()
        if VECTOR_DB_PATH.exists():
            try:
                _obter_knowledge_base()
            except Exception:
                pass
        return True
    except Exception as error:
        log_event(
            "application",
            "multiagent_warmup_warning",
            component="Back-end.multiagent_service",
            level="WARNING",
            error_category="unexpected",
            status="skipped",
        )
        log_event(
            "error",
            "multiagent_warmup_error",
            component="Back-end.multiagent_service",
            level="WARNING",
            error_type=type(error).__name__,
            error_category="unexpected",
            message_sanitized=sanitizar_mensagem_erro(error),
        )
        return False


def shutdown_pipeline() -> None:
    """Fecha com segurança o cliente KnowledgeBase cacheado pelo multiagente no encerramento."""
    rag_mod = sys.modules.get("sistema_multiagente.rag")
    if rag_mod is not None and hasattr(rag_mod, "fechar_knowledge_base"):
        try:
            rag_mod.fechar_knowledge_base()
        except Exception:
            pass


def execute_pipeline(question: str) -> dict:
    if not configured():
        log_event(
            "error",
            "pipeline_unconfigured",
            component="Back-end.multiagent_service",
            level="ERROR",
            route_template="/api/orientar",
            http_status=503,
            error_type="PipelineUnavailable",
            error_category="unavailable",
            message_sanitized="PipelineUnavailable: nenhum provedor LLM configurado.",
        )
        raise PipelineUnavailable('Assistente indisponível. A configuração do serviço precisa ser concluída.')
    wait_start = time.perf_counter()
    if not lock.acquire(timeout=5):
        log_event(
            "application",
            "pipeline_lock_busy",
            component="Back-end.multiagent_service",
            level="WARNING",
            status="busy",
        )
        raise PipelineBusy()
    lock_wait_ms = round((time.perf_counter() - wait_start) * 1000.0, 2)
    hold_start = time.perf_counter()
    collector = ExecutionMetricsCollector(lock_wait_ms=lock_wait_ms)
    token = bind_metrics_collector(collector)
    try:
        import sistema_multiagente.graph as graph_module

        return graph_module.executar_fluxo(question)
    except PipelineUnavailable:
        raise
    except Exception as error:
        tb = sanitizar_traceback(error) if should_include_stacktrace() else None
        log_event(
            "error",
            "pipeline_unexpected_error",
            component="Back-end.multiagent_service",
            level="ERROR",
            route_template="/api/orientar",
            http_status=503,
            error_type=type(error).__name__,
            error_category="unexpected",
            message_sanitized=sanitizar_mensagem_erro(error),
            traceback_sanitized=tb,
        )
        # Do not expose provider exceptions, prompts, keys or personal profiles in HTTP errors.
        raise PipelineUnavailable('Não foi possível concluir a orientação agora. Tente novamente em instantes.') from error
    finally:
        lock_hold_ms = round((time.perf_counter() - hold_start) * 1000.0, 2)
        collector.lock_hold_ms = lock_hold_ms
        post_timeout = bool(get_request_meta().get("timed_out"))
        if post_timeout:
            log_event(
                "application",
                "background_lock_released",
                component="Back-end.multiagent_service",
                level="WARNING",
                lock_hold_ms=lock_hold_ms,
                post_timeout=True,
                status="completed_after_timeout",
            )
        reset_metrics_collector(token)
        lock.release()


def normalize(text: str) -> str:
    return ' '.join(''.join(c for c in unicodedata.normalize('NFD', text.casefold()) if not unicodedata.combining(c)).split())


def response_from_state(state: dict, benefits: list) -> dict:
    status = state.get('status_api', '')
    valid_statuses = {
        'sucesso',
        'sucesso_com_encaminhamento_ajuda',
        'sucesso_degradado',
        'sucesso_degradado_com_encaminhamento_ajuda',
        'encaminhamento_ajuda',
        'bloqueado_guardrail',
        'erro_api',
    }
    if status not in valid_statuses:
        raise PipelineUnavailable('Não foi possível concluir a orientação agora. Tente novamente em instantes.')
    support = (state.get('mensagem_apoio') or '').strip() or None
    final = (state.get('resposta_final') or '').strip()
    answer = (state.get('resposta_beneficios') or '').strip()
    if not answer:
        answer = final.replace(support, '').strip(' \n=-') if support else final
    if not answer and not support:
        raise PipelineUnavailable('O assistente não conseguiu concluir a orientação. Tente novamente.')
    # Only expose programs actually retrieved and allowed by the structured analysis.
    retrieved = {normalize(name) for doc in state.get('documentos_encontrados') or []
                 for name in re.findall(r'^Programa oficial:\s*(.+)$', doc, flags=re.MULTILINE)}
    allowed = {'elegivel', 'potencialmente_elegivel', 'criterio_nao_especificado_na_base'}
    analysis = (state.get('analise_elegibilidade') or {}).get('programas_avaliados') or []
    by_name = {normalize(b.name): b for b in benefits}
    by_name.update({normalize(b.current_name): b for b in benefits if b.current_name})
    matches, seen = [], set()
    sources = [
        {'id': b.id, 'title': b.name, 'url': b.legislation_url or b.source_url}
        for b in benefits if normalize(b.name) in retrieved and (b.legislation_url or b.source_url)
    ]
    if status in {
        'sucesso',
        'sucesso_com_encaminhamento_ajuda',
        'sucesso_degradado',
        'sucesso_degradado_com_encaminhamento_ajuda',
    }:
        for item in analysis:
            name = normalize(item.get('nome_programa', ''))
            benefit = by_name.get(name)
            if item.get('status_elegibilidade') not in allowed or not benefit or benefit.id in seen:
                continue
            if normalize(benefit.name) not in retrieved and name not in retrieved:
                continue
            seen.add(benefit.id); matches.append(benefit)
    # The graph's final message includes any support message: use it once for speech.
    spoken = final or '\n\n'.join(part for part in [answer, support] if part)
    notice = (
        'Atendimento em modo simplificado por indisponibilidade temporária da análise completa. '
        'Confirme as regras e outros possíveis direitos no CRAS ou no órgão responsável.'
        if status in {'sucesso_degradado', 'sucesso_degradado_com_encaminhamento_ajuda'}
        else ''
    )
    return {
        'answer': answer, 'support_message': support, 'speech_text': spoken,
        'benefits': matches, 'sources': sources, 'notice': notice, 'status': status,
        'execution_pattern': state.get('padrao_execucao'),
    }
