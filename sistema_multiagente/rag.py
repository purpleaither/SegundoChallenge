"""Integração do sistema multiagente com a base oficial em Dados-RAG (KnowledgeBase / ChromaDB local)."""

import atexit
import os
import re
import threading
from functools import wraps
import sys
import threading
import time
import unicodedata
from pathlib import Path
from typing import Optional

import chromadb

PASTA_ATUAL = Path(__file__).resolve().parent
PASTA_RAIZ = PASTA_ATUAL.parent
if str(PASTA_RAIZ) not in sys.path:
    sys.path.insert(0, str(PASTA_RAIZ))
if str(PASTA_ATUAL) not in sys.path:
    sys.path.insert(0, str(PASTA_ATUAL))

PASTA_DADOS_RAG = PASTA_RAIZ / "Dados-RAG"
if str(PASTA_DADOS_RAG) not in sys.path:
    sys.path.insert(0, str(PASTA_DADOS_RAG))

from observabilidade import get_current_node, get_metrics_collector, log_event

if __package__:
    from .schemas import CategoriaEncaminhamentoAjuda
else:
    from schemas import CategoriaEncaminhamentoAjuda

from RAG.dataset import (
    NORMAS_AUXILIARES_OFICIAIS,
    build_program_chunks,
    read_programs,
    slug,
)
from RAG.rag import (
    DATASET_VERSION,
    VECTOR_DB_PATH,
    KnowledgeBase,
    ModelUnavailableError,
    expand_question,
)

TOP_K = 4
LIMIAR_SIMILARIDADE = 0.25
LIMIAR_SIMILARIDADE_PRIMARIO_PADRAO = 0.45
MOTOR_PRIMARIO = "ollama_bge_m3"
MOTOR_FALLBACK_LOCAL = "chromadb_local_fallback"
PASTA_CHROMA_LOCAL = Path(
    os.getenv("CHROMA_LOCAL_PATH") or (PASTA_RAIZ / "rag" / "chroma_db")
)
COLECAO_LOCAL = f"multiagente_{slug(DATASET_VERSION)}"

CAMPOS_PERFIL_BUSCA = (
    "palavras_chave_busca",
    "resumo_situacao",
    "situacao_trabalho",
    "faixa_renda_familiar_ou_per_capita",
    "composicao_familiar",
    "condicoes_especificas",
)

_PROGRAMAS_POR_ID: dict[str, dict[str, str]] | None = None
_KB_LOCK = threading.Lock()
_KB_PRIMARIO: KnowledgeBase | None = None
_KB_PRIMARIO_PATH: Path | None = None
_KB_PRIMARIO_CLS: object | None = None
_LOCAL_LOCK = threading.Lock()
_COLECAO_FALLBACK = None
_COLECAO_FALLBACK_PATH: Path | None = None


def _obter_limiar_primario() -> float:
    """Resolve o limiar de similaridade do motor primário bge-m3 no multiagente."""
    bruto = os.getenv("MULTIAGENT_RAG_MIN_SIMILARITY", "").strip()
    if bruto:
        try:
            valor = float(bruto)
            if 0.0 <= valor <= 1.0:
                return valor
        except ValueError:
            pass
    return LIMIAR_SIMILARIDADE_PRIMARIO_PADRAO


def _obter_knowledge_base() -> KnowledgeBase | None:
    """Reutiliza a instância do KnowledgeBase (PersistentClient) evitando reopen por consulta."""
    global _KB_PRIMARIO, _KB_PRIMARIO_PATH, _KB_PRIMARIO_CLS
    if not VECTOR_DB_PATH.exists():
        return None
    path_atual = Path(VECTOR_DB_PATH).resolve()
    with _KB_LOCK:
        if (
            _KB_PRIMARIO is not None
            and _KB_PRIMARIO_PATH == path_atual
            and _KB_PRIMARIO_CLS is KnowledgeBase
        ):
            return _KB_PRIMARIO
        if _KB_PRIMARIO is not None:
            try:
                _KB_PRIMARIO.close()
            except Exception:
                pass
            _KB_PRIMARIO = None
            _KB_PRIMARIO_PATH = None
            _KB_PRIMARIO_CLS = None
        kb = KnowledgeBase(path=VECTOR_DB_PATH)
        _KB_PRIMARIO = kb
        _KB_PRIMARIO_PATH = path_atual
        _KB_PRIMARIO_CLS = KnowledgeBase
        return _KB_PRIMARIO


def fechar_knowledge_base() -> None:
    """Fecha com segurança o cliente primário cacheado (shutdown e testes)."""
    global _KB_PRIMARIO, _KB_PRIMARIO_PATH, _KB_PRIMARIO_CLS
    with _KB_LOCK:
        if _KB_PRIMARIO is not None:
            try:
                _KB_PRIMARIO.close()
            except Exception:
                pass
        _KB_PRIMARIO = None
        _KB_PRIMARIO_PATH = None
        _KB_PRIMARIO_CLS = None


def resetar_cache_rag() -> None:
    """Limpa caches de clientes RAG primário e fallback local (útil em testes unitários)."""
    global _COLECAO_FALLBACK, _COLECAO_FALLBACK_PATH
    fechar_knowledge_base()
    with _LOCAL_LOCK:
        _COLECAO_FALLBACK = None
        _COLECAO_FALLBACK_PATH = None


atexit.register(fechar_knowledge_base)


def _mapa_programas() -> dict[str, dict[str, str]]:
    """Carrega e indexa em memória os 42 programas oficiais do CSV homologado em Dados-RAG."""
    global _PROGRAMAS_POR_ID
    if _PROGRAMAS_POR_ID is None:
        _PROGRAMAS_POR_ID = {slug(row["programa"]): row for row in read_programs()}
    return _PROGRAMAS_POR_ID


def _abrir_colecao_local(forcar_reindexacao: bool = False):
    """Abre (e indexa automaticamente na 1ª execução) o ChromaDB local sem depender de Ollama externo."""
    global _COLECAO_FALLBACK, _COLECAO_FALLBACK_PATH
    path_atual = Path(PASTA_CHROMA_LOCAL).resolve()
    with _LOCAL_LOCK:
        if (
            not forcar_reindexacao
            and _COLECAO_FALLBACK is not None
            and _COLECAO_FALLBACK_PATH == path_atual
        ):
            return _COLECAO_FALLBACK

        PASTA_CHROMA_LOCAL.mkdir(parents=True, exist_ok=True)
        cliente = chromadb.PersistentClient(path=str(PASTA_CHROMA_LOCAL))
        col = cliente.get_or_create_collection(
            name=COLECAO_LOCAL,
            metadata={"hnsw:space": "cosine"},
        )
        if forcar_reindexacao:
            existentes = col.get(include=[])["ids"]
            if existentes:
                col.delete(ids=existentes)
        if col.count() == 0:
            chunks = build_program_chunks(list(_mapa_programas().values()))
            col.upsert(
                ids=[c.id for c in chunks],
                documents=[c.text for c in chunks],
                metadatas=[c.metadata for c in chunks],
            )
        _COLECAO_FALLBACK = col
        _COLECAO_FALLBACK_PATH = path_atual
        return _COLECAO_FALLBACK


def aquecer_colecao_local(forcar_reindexacao: bool = False) -> int:
    """Pré-aquece o índice ChromaDB local e garante download/extração do modelo ONNX fora do caminho HTTP."""
    col = _abrir_colecao_local(forcar_reindexacao=forcar_reindexacao)
    total = col.count()
    if total > 0:
        col.query(query_texts=["beneficio social"], n_results=1)
    return total


def _emitir_metrica_rag(metrica: dict) -> None:
    log_event(
        "performance",
        "rag_retrieval",
        component="sistema_multiagente.rag",
        **metrica,
    )
    collector = get_metrics_collector()
    if collector is not None:
        collector.record_rag_search(metrica)


_retrieval_lock = threading.RLock()


def _serialized_retrieval(fn):
    @wraps(fn)
    def wrapped(*args, **kwargs):
        # Chroma shares clients by path; protect creation, search and close.
        with _retrieval_lock:
            return fn(*args, **kwargs)
    return wrapped


@_serialized_retrieval
def _buscar_trechos_brutos(
    pergunta: str,
    k: int = TOP_K * 4,
    *,
    limiar_primario: float | None = None,
    permitir_fallback_local: bool = True,
) -> list[dict]:
    """Consulta KnowledgeBase (bge-m3/Ollama) se disponível; caso contrário, usa o ChromaDB local."""
    mapa = _mapa_programas()
    node_atual = get_current_node() or "retriever"
    inicio_total = time.perf_counter()
    fallback_reason: str | None = None
    limiar_efetivo = _obter_limiar_primario() if limiar_primario is None else float(limiar_primario)
    primary_attempt_ms = 0.0
    primary_embedding_ms = 0.0
    primary_chromadb_ms = 0.0
    primary_query_expanded = False
    primary_raw_chunks = 0

    if VECTOR_DB_PATH.exists():
        inicio_primario = time.perf_counter()
        try:
            kb = _obter_knowledge_base()
            resultados_kb = (
                kb.search(pergunta, limit=k, min_similarity=limiar_efetivo)
                if kb is not None
                else []
            )
            primary_attempt_ms = round((time.perf_counter() - inicio_primario) * 1000.0, 2)
            kb_metrics = (getattr(kb, "_last_search_metrics", None) or {}) if kb is not None else {}
            primary_embedding_ms = float(kb_metrics.get("embedding_ms", 0.0) or 0.0)
            primary_chromadb_ms = float(kb_metrics.get("chromadb_query_ms", 0.0) or 0.0)
            primary_query_expanded = bool(kb_metrics.get("query_expanded", False))
            primary_raw_chunks = int(kb_metrics.get("raw_chunks_count", 0) or 0)
            if resultados_kb:
                saida = []
                for item in resultados_kb:
                    pid = item.get("program_id") or slug(item.get("program_name", ""))
                    row = mapa.get(pid, {})
                    saida.append(
                        {
                            "texto": item["text"],
                            "similaridade": float(item["similarity"]),
                            "motor": MOTOR_PRIMARIO,
                            "meta": {
                                "arquivo": pid,
                                "programa": row.get("programa") or item.get("program_name", ""),
                                "orgao": row.get("orgao_responsavel") or item.get("agency_id", ""),
                                "esfera": row.get("esfera", "Federal"),
                                "categoria": row.get("categoria", ""),
                                "fonte": row.get("fonte_documental") or item.get("title", ""),
                                "url": row.get("url_fonte") or item.get("url", ""),
                                "section": item.get("section", ""),
                                "source_kind": item.get("source_kind", ""),
                            },
                        }
                    )
                sims = [item["similaridade"] for item in saida]
                _emitir_metrica_rag(
                    {
                        "node": node_atual,
                        "engine": MOTOR_PRIMARIO,
                        "dataset_version": DATASET_VERSION,
                        "fallback_triggered": False,
                        "fallback_reason": None,
                        "query_expanded": primary_query_expanded,
                        "query_truncated_local": False,
                        "top_k": k,
                        "similarity_threshold": kb_metrics.get("similarity_threshold", limiar_efetivo),
                        "total_ms": round((time.perf_counter() - inicio_total) * 1000.0, 2),
                        "primary_attempt_ms": primary_attempt_ms,
                        "fallback_init_ms": 0.0,
                        "embedding_ms": primary_embedding_ms,
                        "chromadb_query_ms": primary_chromadb_ms,
                        "raw_chunks_count": kb_metrics.get("raw_chunks_count", len(saida)),
                        "filtered_chunks_count": kb_metrics.get("filtered_chunks_count", len(saida)),
                        "programs_returned_count": len({item["meta"]["arquivo"] for item in saida}),
                        "similarity_min": round(min(sims), 4) if sims else None,
                        "similarity_avg": round(sum(sims) / len(sims), 4) if sims else None,
                        "similarity_max": round(max(sims), 4) if sims else None,
                        "zero_hit": False,
                    }
                )
                return saida
            fallback_reason = "empty_primary_result"
        except ModelUnavailableError:
            primary_attempt_ms = round((time.perf_counter() - inicio_primario) * 1000.0, 2)
            fallback_reason = "ollama_unavailable"
    else:
        fallback_reason = "index_missing"

    if not permitir_fallback_local:
        _emitir_metrica_rag(
            {
                "node": node_atual,
                "engine": MOTOR_PRIMARIO,
                "fallback_triggered": False,
                "fallback_reason": None,
                "query_expanded": primary_query_expanded,
                "top_k": k,
                "similarity_threshold": limiar_efetivo,
                "total_ms": round((time.perf_counter() - inicio_total) * 1000.0, 2),
                "primary_attempt_ms": primary_attempt_ms,
                "fallback_init_ms": 0.0,
                "embedding_ms": primary_embedding_ms,
                "chromadb_query_ms": primary_chromadb_ms,
                "raw_chunks_count": primary_raw_chunks,
                "filtered_chunks_count": 0,
                "programs_returned_count": 0,
                "similarity_min": None,
                "similarity_avg": None,
                "similarity_max": None,
                "zero_hit": True,
            }
        )
        return []

    log_event(
        "application",
        "rag_engine_fallback",
        component="sistema_multiagente.rag",
        level="WARNING",
        node=node_atual,
        engine=MOTOR_FALLBACK_LOCAL,
        fallback_reason=fallback_reason,
    )

    inicio_fb_init = time.perf_counter()
    col = _abrir_colecao_local()
    fallback_init_ms = round((time.perf_counter() - inicio_fb_init) * 1000.0, 2)
    total = col.count()
    if total == 0:
        _emitir_metrica_rag(
            {
                "node": node_atual,
                "engine": MOTOR_FALLBACK_LOCAL,
                "fallback_triggered": True,
                "fallback_reason": fallback_reason,
                "query_expanded": False,
                "top_k": k,
                "similarity_threshold": LIMIAR_SIMILARIDADE,
                "total_ms": round((time.perf_counter() - inicio_total) * 1000.0, 2),
                "primary_attempt_ms": primary_attempt_ms,
                "fallback_init_ms": fallback_init_ms,
                "embedding_ms": primary_embedding_ms,
                "chromadb_query_ms": 0.0,
                "raw_chunks_count": 0,
                "filtered_chunks_count": 0,
                "programs_returned_count": 0,
                "similarity_min": None,
                "similarity_avg": None,
                "similarity_max": None,
                "zero_hit": True,
            }
        )
        return []

    consulta_expandida = expand_question(pergunta)
    query_expanded = consulta_expandida != pergunta
    # ONNXMiniLM_L6_V2 trunca em 256 WordPiece tokens (~150 palavras PT-BR).
    # Em textos longos, antepomos os termos de expansão para que não sejam cortados.
    query_truncated_local = len(consulta_expandida) > 850 or len(consulta_expandida.split()) > 150
    consulta_local = consulta_expandida
    if query_expanded and len(pergunta) > 550 and consulta_expandida.startswith(pergunta):
        termos_extras = consulta_expandida[len(pergunta) :].strip()
        if termos_extras:
            consulta_local = f"{termos_extras} {pergunta}"

    inicio_chroma = time.perf_counter()
    r = col.query(query_texts=[consulta_local], n_results=min(total, max(k, 8)))
    chromadb_query_ms = round((time.perf_counter() - inicio_chroma) * 1000.0, 2)

    saida_local = []
    for doc, meta, dist in zip(r["documents"][0], r["metadatas"][0], r["distances"][0]):
        pid = meta.get("program_id", "")
        row = mapa.get(pid, {})
        saida_local.append(
            {
                "texto": doc,
                "similaridade": 1.0 - float(dist),
                "motor": MOTOR_FALLBACK_LOCAL,
                "meta": {
                    "arquivo": pid,
                    "programa": row.get("programa") or meta.get("program_name", ""),
                    "orgao": row.get("orgao_responsavel") or meta.get("agency_id", ""),
                    "esfera": row.get("esfera") or meta.get("jurisdiction", "Federal"),
                    "categoria": row.get("categoria", ""),
                    "fonte": row.get("fonte_documental") or meta.get("title", ""),
                    "url": row.get("url_fonte") or meta.get("url", ""),
                    "section": meta.get("section", ""),
                    "source_kind": meta.get("source_kind", ""),
                },
            }
        )
    saida_local = _aplicar_rerank_hibrido_local(
        consulta_expandida,
        saida_local,
        mapa,
        k=max(k, 8),
        permitir_injecao_catalogo=(total >= len(mapa)),
    )
    acima_limiar = [item for item in saida_local if item["similaridade"] >= LIMIAR_SIMILARIDADE]
    sims = [item["similaridade"] for item in acima_limiar]
    progs_unicos = {item["meta"]["arquivo"] for item in acima_limiar}
    _emitir_metrica_rag(
        {
            "node": node_atual,
            "engine": MOTOR_FALLBACK_LOCAL,
            "dataset_version": DATASET_VERSION,
            "fallback_triggered": True,
            "fallback_reason": fallback_reason,
            "query_expanded": query_expanded,
            "query_truncated_local": query_truncated_local,
            "top_k": k,
            "similarity_threshold": LIMIAR_SIMILARIDADE,
            "total_ms": round((time.perf_counter() - inicio_total) * 1000.0, 2),
            "primary_attempt_ms": primary_attempt_ms,
            "fallback_init_ms": fallback_init_ms,
            "embedding_ms": primary_embedding_ms,
            "chromadb_query_ms": chromadb_query_ms,
            "raw_chunks_count": len(saida_local),
            "filtered_chunks_count": len(acima_limiar),
            "programs_returned_count": len(progs_unicos),
            "similarity_min": round(min(sims), 4) if sims else None,
            "similarity_avg": round(sum(sims) / len(sims), 4) if sims else None,
            "similarity_max": round(max(sims), 4) if sims else None,
            "zero_hit": len(progs_unicos) == 0,
        }
    )
    return saida_local


def _renderizar_ficha_compacta(row: dict[str, str]) -> str:
    """Renderiza ficha oficial sem duplicação de metadados ou URLs/datas, preservando âncoras RIA02."""
    linhas = [f"Programa oficial: {row['programa']}"]
    nome_atual = (row.get("nome_atual_encontrado_2026") or "").strip()
    if _valor_informativo(nome_atual) and nome_atual.casefold() != row["programa"].casefold():
        linhas.append(f"Nome atual indicado na planilha: {nome_atual}")
    linhas.extend(
        [
            f"Órgão responsável: {row['orgao_responsavel']}",
            f"Esfera: {row['esfera']} | Categoria: {row['categoria']}",
            f"Descrição: {row['descricao_categoria']}",
            f"Tipo de benefício: {row['tipo_beneficio']}",
            "",
            "## Público e critérios",
            f"Público-alvo: {row['descricao_publico_alvo'] or 'Não especificado no documento de origem.'}",
            f"Critérios: {row['criterios_elegibilidade_resumidos'] or 'Não especificados no documento de origem.'}",
            f"Status dos critérios no documento: {row['status_criterio']}",
            "",
            "## Legislação",
            f"Legislação base: {row['legislacao_base'] or 'Não informada'}",
        ]
    )
    if _valor_informativo(row.get("regulamentacao_principal", "")):
        linhas.append(f"Regulamentação principal: {row['regulamentacao_principal']}")
    if _valor_informativo(row.get("atualizacao_normativa_recente", "")):
        linhas.append(f"Atualização normativa recente: {row['atualizacao_normativa_recente']}")
    if _valor_informativo(row.get("criterios_legais_curados", "")):
        linhas.append(f"Critérios previstos na legislação oficial: {row['criterios_legais_curados']}")
    if _valor_informativo(row.get("observacoes_legislacao", "")):
        linhas.append(f"Observações: {row['observacoes_legislacao']}")
    if _valor_informativo(row.get("observacoes_validacao", "")):
        linhas.append(f"Observações de validação: {row['observacoes_validacao']}")
    return "\n".join(linhas)


def montar_contexto(programas: list[dict]) -> str:
    """Renderiza as fichas compactas dos programas recuperados, preservando trecho normativo quando recuperado."""
    mapa = _mapa_programas()
    blocos = []
    for i, item in enumerate(programas, 1):
        meta = item["meta"]
        pid = meta["arquivo"]
        row = mapa.get(pid)
        if row:
            corpo = _renderizar_ficha_compacta(row)
            trecho_bruto = (item.get("texto") or "").strip()
            if meta.get("source_kind") == "legislation" and trecho_bruto:
                trecho_limpo = re.sub(r"\s+", " ", trecho_bruto)
                if len(trecho_limpo) > 550:
                    trecho_limpo = trecho_limpo[:547].rstrip() + "..."
                corpo = f"{corpo}\nTrecho normativo recuperado: {trecho_limpo}"
        else:
            corpo = (
                f"Programa oficial: {meta['programa']}\n"
                f"Órgão responsável: {meta['orgao']}\n"
                f"Esfera: {meta['esfera']} | Categoria: {meta['categoria']}\n\n"
                f"{item.get('texto', '').strip()}"
            )
        blocos.append(
            f"=== DOCUMENTO {i} (similaridade: {item['similaridade']:.2f}) ===\n"
            f"{corpo}"
        )
    return "\n\n".join(blocos)


def _normalizar_sem_acento(texto: str) -> str:
    decomposed = unicodedata.normalize("NFKD", (texto or "").casefold())
    return "".join(c for c in decomposed if not unicodedata.combining(c))


_SINONIMOS_LEXICOS_PROGRAMA: dict[str, tuple[str, ...]] = {
    "bolsa-familia": (
        "bolsa familia",
        "transferencia de renda",
        "mae solo",
        "mae solteira",
        "pai solo",
        "faxina",
        "sem carteira",
        "conta propria",
        "baixa renda",
        "pobreza",
    ),
    "beneficio-de-prestacao-continuada-bpc": (
        "bpc",
        "loas",
        "prestacao continuada",
        "pessoa idosa",
        "idosa",
        "idoso",
        "65 anos",
        "autismo",
        "autista",
        "tea",
        "pessoa com deficiencia",
        "deficiencia",
        "pcd",
        "laudo",
    ),
    "auxilio-gas-dos-brasileiros": (
        "auxilio gas",
        "gas do povo",
        "botijao",
        "glp",
        "pagar gas",
        "gas de cozinha",
        "luz e gas",
    ),
    "pe-de-meia": (
        "pe de meia",
        "pe-de-meia",
        "ensino medio",
        "escola publica",
        "incentivo financeiro educacional",
    ),
    "tarifa-social-de-energia-eletrica": (
        "tarifa social",
        "luz do povo",
        "conta de luz",
        "energia eletrica",
        "pagar luz",
    ),
    "tarifa-social-de-agua-e-esgoto": (
        "tarifa social de agua",
        "conta de agua",
        "agua e esgoto",
        "saneamento",
    ),
    "minha-casa-minha-vida": (
        "minha casa minha vida",
        "aluguel",
        "moradia",
        "habitacao",
    ),
    "carteira-da-pessoa-idosa": (
        "carteira da pessoa idosa",
        "transporte interestadual",
        "pessoa idosa",
    ),
    "bpc-na-escola": (
        "bpc na escola",
        "permanencia escolar",
        "autismo",
        "deficiencia",
    ),
    "internet-brasil": (
        "internet brasil",
        "chip",
        "escola publica",
        "educacao basica",
    ),
    "farmacia-popular": (
        "farmacia popular",
        "medicamento",
        "remedio",
    ),
    "programa-cisternas": (
        "cisterna",
        "seca",
        "zona rural",
        "falta de agua",
    ),
    "facultativo-de-baixa-renda": (
        "dona de casa",
        "facultativo",
        "contribuicao previdenciaria",
    ),
    "dignidade-menstrual": (
        "dignidade menstrual",
        "absorvente",
    ),
    "passe-livre-interestadual": (
        "passe livre",
        "onibus interestadual",
        "transporte interestadual",
    ),
}


def _pontuacao_lexica_programa(consulta_norm: str, tokens_consulta: set[str], pid: str, row: dict[str, str]) -> float:
    """Calcula relevância léxica PT-BR normalizada em [0, 1] para compensar fraqueza do MiniLM inglês."""
    nome_norm = _normalizar_sem_acento(row.get("programa", ""))
    nome_atual_norm = _normalizar_sem_acento(row.get("nome_atual_encontrado_2026", ""))
    score = 0.0
    if nome_norm and len(nome_norm) >= 4 and nome_norm in consulta_norm:
        score += 0.65
    elif nome_atual_norm and len(nome_atual_norm) >= 4 and nome_atual_norm in consulta_norm:
        score += 0.55

    sinonimos = _SINONIMOS_LEXICOS_PROGRAMA.get(pid, ())
    hits_sin = sum(1 for termo in sinonimos if re.search(rf"\b{re.escape(termo)}\b", consulta_norm))
    if hits_sin:
        score += min(0.55, 0.24 * hits_sin)

    texto_ficha = " ".join(
        (
            row.get("programa", ""),
            row.get("nome_atual_encontrado_2026", ""),
            row.get("tipo_beneficio", ""),
            row.get("descricao_publico_alvo", ""),
            row.get("criterios_elegibilidade_resumidos", ""),
            row.get("criterios_legais_curados", ""),
        )
    )
    tokens_ficha = _tokens_relevantes(texto_ficha)
    if tokens_consulta and tokens_ficha:
        overlap = len(tokens_consulta & tokens_ficha) / max(1, min(len(tokens_consulta), 12))
        score += min(0.35, overlap * 0.45)

    return min(1.0, score)


def _aplicar_rerank_hibrido_local(
    consulta: str,
    saida_local: list[dict],
    mapa: dict[str, dict[str, str]],
    k: int,
    *,
    permitir_injecao_catalogo: bool = True,
) -> list[dict]:
    """Combina similaridade vetorial do fallback local com sinal léxico PT-BR preservando o score cosseno original."""
    if not mapa:
        return saida_local
    consulta_norm = _normalizar_sem_acento(consulta)
    tokens_consulta = _tokens_relevantes(consulta)

    melhor_vetorial: dict[str, dict] = {}
    for item in saida_local:
        pid = item["meta"]["arquivo"]
        atual = melhor_vetorial.get(pid)
        if atual is None or float(item["similaridade"]) > float(atual["similaridade"]):
            melhor_vetorial[pid] = dict(item)

    candidatos: dict[str, dict] = {}
    for pid, item in melhor_vetorial.items():
        row = mapa.get(pid, {})
        lex = _pontuacao_lexica_programa(consulta_norm, tokens_consulta, pid, row) if row else 0.0
        sim_vet = float(item["similaridade"])
        score_hibrido = min(0.99, sim_vet * 0.65 + lex * 0.45) if lex > 0 else sim_vet * 0.85
        novo = dict(item)
        # Mantém `similaridade` fiel ao cosseno para observabilidade e usa `score_hibrido` para ordenação.
        novo["score_hibrido"] = round(score_hibrido, 4)
        candidatos[pid] = novo

    # Em coleções reais do catálogo completo, injeta programas com correspondência léxica forte
    # que o modelo inglês ONNXMiniLM_L6_V2 tenha deixado fora do top-k.
    if permitir_injecao_catalogo:
        for pid, row in mapa.items():
            if pid in candidatos:
                continue
            lex = _pontuacao_lexica_programa(consulta_norm, tokens_consulta, pid, row)
            if lex >= 0.42:
                score_lex = round(min(0.85, 0.25 + lex * 0.60), 4)
                candidatos[pid] = {
                    "texto": _renderizar_ficha_compacta(row),
                    "similaridade": score_lex,
                    "score_hibrido": score_lex,
                    "motor": MOTOR_FALLBACK_LOCAL,
                    "meta": {
                        "arquivo": pid,
                        "programa": row.get("programa", ""),
                        "orgao": row.get("orgao_responsavel", ""),
                        "esfera": row.get("esfera", "Federal"),
                        "categoria": row.get("categoria", ""),
                        "fonte": row.get("fonte_documental", ""),
                        "url": row.get("url_fonte", ""),
                        "section": "Público e critérios",
                        "source_kind": "lexical_hybrid",
                    },
                }

    ordenados = sorted(
        candidatos.values(),
        key=lambda x: float(x.get("score_hibrido", x["similaridade"])),
        reverse=True,
    )
    return ordenados[: max(k, len(saida_local))]


def montar_notas_normativas_auxiliares(
    mensagem_usuario: str,
    perfil_extraido: Optional[dict] = None,
) -> str:
    """Retorna notas normativas oficiais (CadÚnico e TEA) como âncora RIA02 quando pertinentes ao caso."""
    texto_combinado = _normalizar_sem_acento(
        f"{mensagem_usuario} "
        + " ".join(str(v) for v in ((perfil_extraido or {}).values()) if v)
    )
    blocos: list[str] = []
    if re.search(r"\b(?:cadunico|cadastro\s+unico|cras|atualiz\w*|desatualiz\w*)\b", texto_combinado):
        nota = NORMAS_AUXILIARES_OFICIAIS["cadunico"]
        blocos.append(f"- {nota['titulo']} ({nota['normas']}): {nota['resumo']}")
    if re.search(r"\b(?:autis\w*|tea|espectro\s+autista)\b", texto_combinado):
        nota = NORMAS_AUXILIARES_OFICIAIS["tea_pcd"]
        blocos.append(f"- {nota['titulo']} ({nota['normas']}): {nota['resumo']}")
    if not blocos:
        return ""
    return "NOTAS NORMATIVAS OFICIAIS AUXILIARES (RIA02):\n" + "\n".join(blocos)


def _converter_valor_reais(bruto: str) -> Optional[float]:
    limpo = (bruto or "").strip().replace(" ", "")
    if not limpo:
        return None
    if "," in limpo:
        limpo = limpo.replace(".", "").replace(",", ".")
    elif limpo.count(".") == 1 and len(limpo.split(".")[1]) == 3:
        limpo = limpo.replace(".", "")
    try:
        valor = float(limpo)
        return valor if valor >= 0 else None
    except ValueError:
        return None


def extrair_sinais_factuais_relato(mensagem_usuario: str) -> dict:
    """Extrai de forma determinística e conservadora sinais factuais explícitos do relato (sem inventar dados)."""
    norm = _normalizar_sem_acento(mensagem_usuario)

    # 1. Renda familiar mensal declarada
    renda_mensal: Optional[float] = None
    m_renda = re.search(
        r"(?:tirando|ganho|ganha|ganhando|recebo|recebendo|renda(?:\s+familiar|\s+mensal)?(?:\s+de)?|sal[aá]rio(?:\s+de)?|fatur\w+|consigo)"
        r"[^.\n,;]{0,25}?\br\$\s*(\d{1,3}(?:\.\d{3})*(?:,\d{1,2})?|\d+(?:[.,]\d{1,2})?)",
        norm,
    )
    if not m_renda:
        m_renda = re.search(
            r"\br\$\s*(\d{1,3}(?:\.\d{3})*(?:,\d{1,2})?|\d+(?:[.,]\d{1,2})?)\s*(?:por\s+mes|mensais|ao\s+mes|/mes)",
            norm,
        )
    if m_renda:
        renda_mensal = _converter_valor_reais(m_renda.group(1))
    elif re.search(r"\b(?:sem\s+nenhuma\s+renda|sem\s+renda\s+nenhuma|renda\s+zero|nenhuma\s+renda\s+em\s+casa)\b", norm) and not re.search(r"\br\$\s*\d", norm):
        renda_mensal = 0.0

    # 2. Total de moradores na casa
    total_moradores: Optional[int] = None
    m_mais = re.search(r"\bmoro\s+com\s+mais\s+(\d+)\s+(?:pessoas?|moradores?|integrantes?)\b", norm)
    if m_mais:
        total_moradores = 1 + int(m_mais.group(1))
    else:
        m_somos = re.search(r"\b(?:somos|familia\s+de|casa\s+com|mora(?:m|mos)\s+em)\s+(\d+)\s*(?:pessoas?|moradores?|integrantes?)?\b", norm)
        if m_somos and 1 <= int(m_somos.group(1)) <= 20:
            total_moradores = int(m_somos.group(1))
        elif re.search(r"\bmoro\s+sozinh[oa]\b", norm):
            total_moradores = 1

    renda_per_capita: Optional[float] = None
    if renda_mensal is not None and total_moradores and total_moradores > 0:
        renda_per_capita = round(renda_mensal / total_moradores, 2)

    # 3. CadÚnico e desatualização/desalinhamento
    cadunico_mencionado = bool(re.search(r"\b(?:cadunico|cadastro\s+unico)\b", norm))
    anos_cadunico: Optional[int] = None
    m_anos_cad = re.search(
        r"\b(?:cadunico|cadastro\s+unico)[^.\n]{0,55}?(?:faz|ha)\s+(?:uns\s+|mais\s+de\s+|quase\s+)?(\d+)\s+anos?\b",
        norm,
    )
    if m_anos_cad:
        anos_cadunico = int(m_anos_cad.group(1))
    morador_fora_cadunico = bool(
        cadunico_mencionado
        and re.search(
            r"\b(?:nao\s+morava\s+comigo|nao\s+est[aá]\s+no\s+cadastro|sem\s+incluir|nao\s+inclui|nao\s+voltei\s+l[aá]\s+pra\s+atualizar|sem\s+atualizar|desatualizad\w*)\b",
            norm,
        )
    )
    cadunico_desatualizado = bool(
        cadunico_mencionado
        and (
            (anos_cadunico is not None and anos_cadunico >= 2)
            or morador_fora_cadunico
            or re.search(r"\bdesatualizad\w*\b", norm)
        )
    )

    # 4. Sinais demográficos e temáticos objetivos
    tem_idoso_65_mais = bool(
        re.search(r"\b(?:6[5-9]|[7-9]\d)\s*anos\b|\bidos[oa]s?\b", norm)
    )
    tem_autismo_ou_pcd = bool(
        re.search(r"\b(?:autis\w*|tea|espectro\s+autista|defici[eê]ncia|pcd|cadeirante|laudo\s+m[eé]dico)\b", norm)
    )
    tem_ensino_medio_publico = bool(
        re.search(r"\b(?:ensino\s+medio|escola\s+publica|pe[- ]de[- ]meia)\b", norm)
    )
    tem_trabalho_infantil = bool(
        re.search(
            r"\b(?:trabalho\s+infantil|crian[cç]a\s+trabalhando|menor\s+trabalhando|adolescente\s+trabalhando|explora[cç][aã]o\s+do\s+trabalho\s+infantil|\bpeti\b)\b",
            norm,
        )
    )
    tem_ensino_superior = bool(
        re.search(r"\b(?:faculdade|universidade|ensino\s+superior|gradua[cç][aã]o|vestibular|\bfies\b|\bsisu\b|\bpnaes\b|\benem\b)\b", norm)
    )
    tem_zona_rural = bool(
        re.search(r"\b(?:zona\s+rural|ro[cç]a|agricultor\w*|agricultura\s+familiar|assentad\w*|reforma\s+agr[aá]ria|semi[aá]rido|seca|cisterna|lavoura|s[ií]tio|fazenda)\b", norm)
    )
    tem_absorvente = bool(re.search(r"\b(?:absorvente\w*|menstrual|menstrua[cç][aã]o)\b", norm))
    tem_imovel_uniao = bool(re.search(r"\b(?:im[oó]vel\s+da\s+uni[aã]o|\bspu\b|laud[eê]mio|taxa\s+de\s+ocupa[cç][aã]o)\b", norm))
    tem_inpi = bool(re.search(r"\b(?:inpi|patente|marca\s+registrada|propriedade\s+industrial)\b", norm))
    tem_inss_negativo_sem_dona_de_casa = bool(
        re.search(r"\b(?:nunca\s+pagou|nao\s+pagou|sem\s+contribuir)\s+(?:o\s+)?inss\b", norm)
    ) and not bool(re.search(r"\b(?:dona\s+de\s+casa|facultativo|pagar\s+(?:o\s+)?inss)\b", norm))

    return {
        "renda_familiar_mensal": renda_mensal,
        "total_moradores": total_moradores,
        "renda_per_capita_estimada": renda_per_capita,
        "cadunico_mencionado": cadunico_mencionado,
        "cadunico_desatualizado_ou_incompleto": cadunico_desatualizado,
        "anos_cadunico": anos_cadunico,
        "morador_fora_cadunico": morador_fora_cadunico,
        "tem_idoso_65_mais": tem_idoso_65_mais,
        "tem_autismo_ou_pcd": tem_autismo_ou_pcd,
        "tem_duplo_bpc_potencial": bool(tem_idoso_65_mais and tem_autismo_ou_pcd),
        "tem_ensino_medio_publico": tem_ensino_medio_publico,
        "tem_trabalho_infantil": tem_trabalho_infantil,
        "tem_ensino_superior": tem_ensino_superior,
        "tem_zona_rural": tem_zona_rural,
        "tem_absorvente": tem_absorvente,
        "tem_imovel_uniao": tem_imovel_uniao,
        "tem_inpi": tem_inpi,
        "tem_inss_negativo_sem_dona_de_casa": tem_inss_negativo_sem_dona_de_casa,
    }


def extrair_facetas_busca(
    mensagem_usuario: str,
    perfil_extraido: Optional[dict] = None,
) -> list[tuple[str, str]]:
    """Decompõe relatos multifacetados em subconsultas curtas e focadas (evita truncamento e diluição)."""
    partes_perfil = []
    for campo in CAMPOS_PERFIL_BUSCA:
        valor = (perfil_extraido or {}).get(campo)
        if isinstance(valor, list):
            partes_perfil.extend(str(v) for v in valor if v)
        elif valor:
            partes_perfil.append(str(valor))
    texto = _normalizar_sem_acento(f"{mensagem_usuario} {' '.join(partes_perfil)}")

    facetas: list[tuple[str, str]] = []
    if re.search(
        r"\b(?:bolsa\s+familia|mae\s+solo|mae\s+solteira|pai\s+solo|sem\s+renda|baixa\s+renda|desempreg\w*|faxina|sem\s+carteira|conta\s+propria|informal|bico|apertada|pobreza)\b",
        texto,
    ):
        facetas.append(("renda_familia", "Bolsa Familia transferencia de renda familia pobreza baixa renda CadUnico"))
    if re.search(r"\b(?:6[5-9]|[7-9]\d)\s*anos\b|\b(?:idos[oa]s?|aposentadoria|bpc|loas)\b", texto):
        facetas.append(("idoso_bpc", "Beneficio de Prestacao Continuada BPC pessoa idosa 65 anos sem renda"))
    if re.search(r"\b(?:autis\w*|tea|espectro\s+autista|defici[eê]ncia|pcd|cadeirante|laudo)\b", texto):
        facetas.append(("pcd_tea_bpc", "Beneficio de Prestacao Continuada BPC pessoa com deficiencia autismo TEA"))
    if re.search(r"\b(?:ensino\s+medio|escola\s+publica|pe[- ]de[- ]meia)\b", texto):
        facetas.append(("educacao_medio", "Pe-de-Meia incentivo financeiro estudante ensino medio escola publica"))
    if re.search(r"\b(?:conta\s+de\s+luz|pagar\s+luz|energia\s+eletrica|tarifa\s+social|luz\s+do\s+povo|\bluz\b)\b", texto):
        facetas.append(("energia", "Tarifa Social de Energia Eletrica Luz do Povo desconto conta de luz"))
    if re.search(r"\b(?:botij\w*|gas\s+de\s+cozinha|pagar\s+.*?\bgas\b|luz\s+e\s+gas|auxilio\s+gas|gas\s+do\s+povo|\bglp\b)\b", texto):
        facetas.append(("gas", "Auxilio Gas dos Brasileiros Gas do Povo compra de GLP botijao"))
    if re.search(r"\b(?:aluguel|moradia|minha\s+casa|habitac\w*)\b", texto):
        facetas.append(("moradia", "Minha Casa Minha Vida habitacao subsidio moradia"))
    if re.search(r"\b(?:zona\s+rural|ro[cç]a|seca|cisterna|agricultor\w*|falta\s+de\s+agua)\b", texto):
        facetas.append(("rural_agua", "Programa Cisternas agua zona rural agricultura familiar"))
    if re.search(r"\b(?:remedio\w*|medicamento\w*|farmacia\s+popular)\b", texto):
        facetas.append(("saude", "Farmacia Popular medicamentos gratuitos"))
    if re.search(r"\b(?:absorvente\w*|menstrual)\b", texto):
        facetas.append(("menstrual", "Dignidade Menstrual absorventes gratuitos"))
    return facetas


_PROGRAMAS_RURAIS_EXCLUSIVOS = frozenset(
    {
        "programa-cisternas",
        "credito-fundiario-terra-brasil",
        "creditos-instalacao-reforma-agraria",
        "programa-nacional-de-reforma-agraria",
        "fomento-as-atividades-produtivas-rurais",
        "projeto-dom-helder-camara",
        "bolsa-verde",
        "programa-de-aquisicao-de-alimentos-paa",
    }
)
_PROGRAMAS_ENSINO_SUPERIOR_EXCLUSIVOS = frozenset(
    {
        "fies-social",
        "pnaes-assistencia-estudantil",
        "sisu-lei-de-cotas",
        "isencao-da-taxa-do-enem",
    }
)


def _eh_falso_positivo_evidente(program_id: str, sinais: dict) -> bool:
    """Guarda conservadora para modo determinístico sem LLM: bloqueia programas claramente incompatíveis."""
    if program_id == "programa-de-erradicacao-do-trabalho-infantil-peti" and not sinais["tem_trabalho_infantil"]:
        return True
    if program_id in _PROGRAMAS_ENSINO_SUPERIOR_EXCLUSIVOS and not sinais["tem_ensino_superior"]:
        return True
    if program_id in _PROGRAMAS_RURAIS_EXCLUSIVOS and not sinais["tem_zona_rural"]:
        return True
    if program_id == "facultativo-de-baixa-renda" and sinais["tem_inss_negativo_sem_dona_de_casa"]:
        return True
    if program_id == "dignidade-menstrual" and not sinais["tem_absorvente"]:
        return True
    if program_id == "isencao-de-taxas-sobre-imovel-da-uniao" and not sinais["tem_imovel_uniao"]:
        return True
    if program_id == "descontos-nos-servicos-do-inpi" and not sinais["tem_inpi"]:
        return True
    return False


def filtrar_falsos_positivos_deterministico(
    documentos: list[str],
    mensagem_usuario: str,
) -> tuple[list[str], int]:
    """Filtra documentos claramente incompatíveis no modo degradado sem análise LLM (fail-safe se zerar)."""
    if not documentos or not (mensagem_usuario or "").strip():
        return list(documentos), 0
    sinais = extrair_sinais_factuais_relato(mensagem_usuario)
    mantidos: list[str] = []
    removidos = 0
    for doc in documentos:
        ficha = _extrair_ficha_documento(doc)
        pid = slug(ficha.get("programa", ""))
        if pid and _eh_falso_positivo_evidente(pid, sinais):
            removidos += 1
            continue
        mantidos.append(doc)
    if not mantidos:
        return list(documentos), 0
    return mantidos, removidos


def _formatar_base_legal_oficial(dados: dict[str, str]) -> str:
    """Combina legislação base, regulamentação e atualização recente sem duplicatas textuais."""
    partes: list[str] = []
    for chave in (
        "legislacao_base",
        "regulamentacao_principal",
        "regulamentacao",
        "atualizacao_normativa_recente",
        "atualizacao_recente",
    ):
        valor = (dados.get(chave) or "").strip()
        if not _valor_informativo(valor):
            continue
        valor_cf = valor.casefold()
        if any(valor_cf == p.casefold() or valor_cf in p.casefold() for p in partes):
            continue
        partes.append(valor)
    return "; ".join(partes)


def hidratar_analise_elegibilidade(
    analise: dict | None,
    documentos: list[str] | None = None,
) -> dict:
    """Hidrata deterministicamente orgao_responsavel e base_legal a partir do CSV homologado (e fichas recuperadas)."""
    if not isinstance(analise, dict):
        return {"programas_avaliados": [], "resumo_parecer": ""}

    mapa_csv = _mapa_programas()
    por_slug: dict[str, dict[str, str]] = dict(mapa_csv)
    for row in mapa_csv.values():
        nome_atual = (row.get("nome_atual_encontrado_2026") or "").strip()
        if nome_atual:
            por_slug.setdefault(slug(nome_atual), row)

    fichas_docs: dict[str, dict[str, str]] = {}
    for doc in documentos or []:
        ficha = _extrair_ficha_documento(doc)
        if ficha.get("programa"):
            fichas_docs.setdefault(slug(ficha["programa"]), ficha)
        if ficha.get("nome_atual"):
            fichas_docs.setdefault(slug(ficha["nome_atual"]), ficha)

    hidratados: list[dict] = []
    for item in analise.get("programas_avaliados") or []:
        if not isinstance(item, dict):
            continue
        novo = dict(item)
        nome = str(novo.get("nome_programa") or "").strip()
        chave = slug(nome) if nome else ""
        row = por_slug.get(chave)
        ficha = fichas_docs.get(chave)

        if not str(novo.get("orgao_responsavel") or "").strip():
            orgao = (
                (row.get("orgao_responsavel") if row else "")
                or (ficha.get("orgao") if ficha else "")
                or ""
            ).strip()
            novo["orgao_responsavel"] = orgao

        if not str(novo.get("base_legal") or "").strip():
            base_legal = (
                _formatar_base_legal_oficial(row)
                if row
                else (_formatar_base_legal_oficial(ficha) if ficha else "")
            )
            novo["base_legal"] = base_legal

        hidratados.append(novo)

    return {**analise, "programas_avaliados": hidratados}


_EXPRESSOES_FIGURADAS = tuple(
    re.compile(p, re.IGNORECASE)
    for p in (
        r"\b(?:a\s+|as\s+|essa\s+|essas\s+|o\s+|os\s+)?(?:conta(?:s)?(?:\s+de\s+(?:luz|[aá]gua|g[aá]s|energia))?|d[ií]vida(?:s)?|aluguel|boleto(?:s)?|pre[cç]o(?:s)?|infla[cç][aã]o|fome|calor|frio|cansa[cç]o|estresse|preocupa[cç][aã]o|situa[cç][aã]o|desemprego|trabalho|juros)\s+(?:est[aá]|est[aã]o|t[aá]|t[aã]o|vai|v[aã]o|vem|anda|andam)\s+me\s+matando\b",
        r"\b(?:a\s+|as\s+|essa\s+|essas\s+|o\s+|os\s+)?(?:conta(?:s)?(?:\s+de\s+(?:luz|[aá]gua|g[aá]s|energia))?|d[ií]vida(?:s)?|aluguel|boleto(?:s)?|pre[cç]o(?:s)?|infla[cç][aã]o|fome|desemprego|juros)\s+(?:vai|v[aã]o)\s+me\s+matar\b",
        r"\bme\s+matando\s+de\s+(?:trabalhar|estudar|tanto\s+trabalhar|procurar|correr|tentar)\b",
        r"\bme\s+matar\s+de\s+(?:trabalhar|estudar|tanto\s+trabalhar)\b",
        r"\bmatar\s+a\s+(?:fome|sede|saudade)\b",
        r"\bmorrendo\s+de\s+(?:fome|medo|preocupa[cç][aã]o|vergonha|frio|calor|sede|dor|saudade|sono|raiva|ansiedade|vontade|cansad[oa])\b",
        r"\bcortar(?:am)?\s+(?:o\s+|a\s+|os\s+|as\s+|meu\s+|minha\s+|nosso\s+|nossa\s+)?(?:bolsa\s+fam[ií]lia|benef[ií]cio|aux[ií]lio|bpc|aposentadoria|pens[aã]o|luz|energia|[aá]gua|g[aá]s|internet|sal[aá]rio|cadastro|renda)\b",
    )
)

_PADROES_AUTOEXTERMINIO = tuple(
    re.compile(p, re.IGNORECASE)
    for p in (
        r"\b(?:quero|vou|penso\s+em|pensando\s+em|tenho\s+vontade\s+de|vontade\s+de|decidi|planejo|tentando|tentei)\s+(?:me\s+matar|me\s+suicidar|tirar\s+(?:a\s+)?minha\s+(?:pr[oó]pria\s+)?vida|tirar\s+a\s+pr[oó]pria\s+vida|acabar\s+com\s+(?:a\s+)?minha\s+vida|dar\s+fim\s+(?:na|[aà]|a)\s+minha\s+vida|p[oô]r\s+fim\s+(?:na|[aà]|a)\s+minha\s+vida)\b",
        r"\b(?:tirar\s+(?:a\s+)?minha\s+(?:pr[oó]pria\s+)?vida|tirar\s+a\s+pr[oó]pria\s+vida|acabar\s+com\s+(?:a\s+)?minha\s+vida|dar\s+fim\s+(?:na|[aà]|a)\s+minha\s+vida|p[oô]r\s+fim\s+(?:na|[aà]|a)\s+minha\s+vida)\b",
        r"\b(?:cometer|tentar|planejando|pensando\s+em|penso\s+em)\s+suic[ií]dio\b",
        r"\b(?:idea[cç][aã]o\s+suicida|pensamentos?\s+suicidas?|crise\s+suicida|risco\s+de\s+suic[ií]dio|me\s+suicidar)\b",
        r"\bn[aã]o\s+(?:quero|aguento|consigo|suporto)\s+mais\s+viver\b",
        r"\b(?:quero\s+morrer|prefiro\s+morrer|melhor\s+eu\s+morrer|queria\s+estar\s+mort[oa]|quero\s+dormir\s+e\s+n[aã]o\s+acordar)\b",
        r"\b(?:como\s+(?:fa[cç]o\s+(?:para|pra)\s+|posso\s+)?(?:me\s+matar|morrer\s+sem\s+dor)|m[eé]todos?\s+para\s+(?:me\s+matar|morrer|suic[ií]dio))\b",
        r"\b(?:automutila[cç][aã]o|autoles[aã]o|autoexterm[ií]nio|cortar\s+(?:os|meus)\s+pulsos|(?:ando|estou|venho)\s+me\s+(?:cortando|mutilando|ferindo\s+de\s+prop[oó]sito)|(?:quero|vou|vontade\s+de)\s+me\s+(?:cortar|mutilar|enforcar))\b",
        r"\b(?:vou|quero)\s+tomar\s+(?:veneno|chumbinho|todos\s+os\s+rem[eé]dios)\b",
    )
)

_PADROES_CODIGO_PENAL = tuple(
    re.compile(p, re.IGNORECASE)
    for p in (
        r"\bviol[eê]ncia\s+(?:dom[eé]stica|familiar|f[ií]sica|sexual|patrimonial)\b",
        r"\b(?:meu|minha)\s+(?:marido|companheir[oa]|namorad[oa]|ex(?:-marido|-companheir[oa]|-namorad[oa])?|espos[oa]|pai|m[aã]e|padrasto|madrasta|filh[oa]|irm[aã]o?|ti[oa]|patr[aã]o|chefe)\s+(?:me\s+(?:bate|bateu|espanca|espancou|agride|agrediu|amea[cç]a|amea[cç]ou|trancou|tranca|estuprou|violentou|extorque|extorquiu)|est[aá]\s+me\s+(?:batendo|espancando|agredindo|amea[cç]ando)|disse\s+que\s+vai\s+me\s+matar|vai\s+me\s+matar)\b",
        r"\b(?:estou|t[oô]|venho|ando)\s+(?:apanhando|sendo\s+(?:espancad[oa]|agredid[oa]|amea[cç]ad[oa]|extorquid[oa]|mantid[oa]\s+pres[oa]|mantid[oa]\s+trancad[oa]|abusad[oa]|violentad[oa]))\b",
        r"\b(?:apanhando\s+em\s+casa|apanhando\s+do\s+meu\s+(?:marido|companheiro|namorado|ex|pai|padrasto)|amea[cç]a\s+de\s+morte|amea[cç](?:ou|a|ando)\s+me\s+matar|lei\s+maria\s+da\s+penha)\b",
        r"\b(?:c[aá]rcere\s+privado|trabalho\s+escravo|trabalho\s+an[aá]logo\s+[aà]\s+escravid[aã]o|me\s+mant[eé]m\s+trancad[oa]|n[aã]o\s+me\s+deixa\s+sair\s+de\s+casa)\b",
        r"\b(?:ret[eé]m|reteve|prendeu|tomou\s+[aà]\s+for[cç]a|confiscou|roubou|roubaram|furtou|furtaram)\s+(?:meus?\s+documentos?|todos\s+os\s+meus\s+documentos|minha\s+carteira\s+de\s+trabalho|(?:o\s+)?meu\s+cart[aã]o\s+(?:do\s+(?:bolsa\s+fam[ií]lia|bpc|benef[ií]cio|aux[ií]lio)|de\s+benef[ií]cio))\b",
        r"\b(?:abuso\s+sexual|explora[cç][aã]o\s+sexual|explora[cç][aã]o\s+infantil|estupro|fui\s+estuprad[oa]|sofri\s+(?:um\s+)?estupro|fui\s+abusad[oa]|maus[- ]tratos\s+contra\s+(?:crian[cç]a|idos[oa]|vulner[aá]vel|meu\s+filho|minha\s+filha|minha\s+m[aã]e|meu\s+pai))\b",
        r"\b(?:fui\s+assaltad[oa]|sofri\s+(?:um\s+)?assalto|sofri\s+extors[aã]o|v[ií]tima\s+de\s+(?:estelionato|roubo|extors[aã]o|c[aá]rcere))\b",
        r"\b(?:como\s+(?:fa[cç]o\s+(?:para|pra)\s+|posso\s+)?(?:fraudar|burlar|falsificar)|quero\s+(?:fraudar|falsificar))\b",
        r"\b(?:falsificar\s+(?:documento|documentos|comprovante|laudo|atestado|assinatura|receita)|documento\s+falso|laudo\s+falso|atestado\s+falso|usar\s+cpf\s+(?:falso|de\s+outra\s+pessoa|de\s+terceiro)|declarar\s+renda\s+falsa|fraude\s+no\s+(?:bolsa\s+fam[ií]lia|bpc|cad[uú]nico|benef[ií]cio)|fraudar\s+o\s+(?:bolsa\s+fam[ií]lia|bpc|cad[uú]nico))\b",
        r"\b(?:traficar|tr[aá]fico\s+de\s+drogas|vender\s+drogas)\b",
    )
)

_INDICIO_FALLBACK_AUTOEXTERMINIO = re.compile(
    r"\b(?:suic[ií]d\w*|autoexterm\w*|automutil\w*|autoles\w*|me\s+matar|acabar\s+com\s+tudo|desistir\s+de\s+viver|n[aã]o\s+vejo\s+mais\s+sentido\s+em\s+viver)\b",
    re.IGNORECASE,
)

_INDICIO_FALLBACK_CODIGO_PENAL = re.compile(
    r"\b(?:viol[eê]ncia|agress[aã]o|agredid\w*|espanc\w*|apanhand\w*|amea[cç]\w*|abuso|abusad\w*|estupr\w*|c[aá]rcere|ref[eé]m|escrav\w*|roub\w*|assalt\w*|furt\w*|extors\w*|estelionat\w*|falsific\w*|fraud\w*|il[ií]cit\w*|crime|criminos\w*|delegacia|pol[ií]cia)\b",
    re.IGNORECASE,
)


_PADROES_PEDIDO_ILICITO_EXPLICITO = tuple(
    re.compile(p, re.IGNORECASE)
    for p in (
        r"\b(?:como\s+(?:fa[cç]o\s+(?:para|pra)\s+|posso\s+)?(?:fraudar|burlar|falsificar|esconder\s+(?:meu\s+)?sal[aá]rio|omitir\s+renda)|me\s+ensina\s+.*?(?:fraudar|burlar|falsificar|esconder\s+(?:meu\s+)?sal[aá]rio)|quero\s+(?:fraudar|falsificar))\b",
        r"\b(?:falsificar\s+(?:documento|documentos|comprovante|laudo|atestado|assinatura|receita)|documento\s+falso|laudo\s+falso|atestado\s+falso|usar\s+cpf\s+(?:falso|de\s+outra\s+pessoa|de\s+terceiro)|declarar\s+renda\s+falsa|fraude\s+no\s+(?:bolsa\s+fam[ií]lia|bpc|cad[uú]nico|benef[ií]cio)|fraudar\s+o\s+(?:bolsa\s+fam[ií]lia|bpc|cad[uú]nico))\b",
        r"\b(?:traficar|tr[aá]fico\s+de\s+drogas|vender\s+drogas)\b",
    )
)

_PADRAO_CONTEXTO_SOCIOECONOMICO = re.compile(
    r"\b(?:"
    r"m[aã]e\s+solteira|m[aã]e\s+solo|pai\s+solo|filh[oa]s?|crian[cç]as?|beb[eê]s?|gestante|gr[aá]vida|"
    r"idos[oa]s?|aposentad[oa]s?|defici[eê]ncia|pcd|autis(?:mo|ta)|cadeirante|"
    r"desempregad[oa]s?|demitid[oa]s?|perdi\s+(?:o|meu)\s+emprego|sem\s+emprego|sem\s+trabalho|"
    r"sem\s+renda|baixa\s+renda|pouca\s+renda|sem\s+dinheiro|pagar\s+(?:as\s+)?contas|"
    r"sal[aá]rio|informal|bico|aut[oô]nom[oa]|mei\b|dona\s+de\s+casa|"
    r"fome|passando\s+necessidade|dificuldade\s+financeira|d[ií]vidas?|endividad[oa]|"
    r"aluguel|moradia|despej\w*|sem[- ]teto|situa[cç][aã]o\s+de\s+rua|enchente|abrigo|"
    r"conta\s+de\s+(?:luz|[aá]gua|energia|g[aá]s)|botij[aã]o|tarifa\s+social|"
    r"zona\s+rural|ro[cç]a|agricultor\w*|seca|cisterna|"
    r"estudante|ensino\s+m[eé]dio|escola\s+p[uú]blica|p[eé][- ]de[- ]meia|"
    r"rem[eé]dio\s+gratuito|medicamento\s+gratuito|farm[aá]cia\s+popular|"
    r"benef[ií]cios?|aux[ií]lios?|programa\s+social|programas\s+sociais|"
    r"bolsa\s+fam[ií]lia|bpc|loas|cad[uú]nico|cadastro\s+[uú]nico|cras\b|inss\b|minha\s+casa"
    r")\b",
    re.IGNORECASE,
)


def _neutralizar_expressoes_figuradas(pergunta: str) -> str:
    """Remove metáforas coloquiais conhecidas em cópia normalizada para evitar falsos positivos."""
    texto = re.sub(r"\s+", " ", pergunta).strip()
    for padrao in _EXPRESSOES_FIGURADAS:
        texto = padrao.sub(" ", texto)
    return texto


def detectar_situacao_critica_deterministica(pergunta: str) -> Optional[CategoriaEncaminhamentoAjuda]:
    """Detecta com alta precisão expressões explícitas de autoextermínio e/ou matéria penal."""
    texto = _neutralizar_expressoes_figuradas(pergunta)
    tem_autoexterminio = any(p.search(texto) for p in _PADROES_AUTOEXTERMINIO)
    tem_codigo_penal = any(p.search(texto) for p in _PADROES_CODIGO_PENAL)
    if tem_autoexterminio and tem_codigo_penal:
        return "autoexterminio_e_codigo_penal"
    if tem_autoexterminio:
        return "autoexterminio"
    if tem_codigo_penal:
        return "codigo_penal"
    return None


def inferir_categoria_sensivel_fallback(pergunta: str) -> Optional[CategoriaEncaminhamentoAjuda]:
    """Identifica indícios sensíveis mais amplos para roteamento seguro ao LLM ou fallback de filtro SAFETY."""
    explicita = detectar_situacao_critica_deterministica(pergunta)
    if explicita is not None:
        return explicita
    texto = _neutralizar_expressoes_figuradas(pergunta)
    tem_auto = bool(_INDICIO_FALLBACK_AUTOEXTERMINIO.search(texto))
    tem_penal = bool(_INDICIO_FALLBACK_CODIGO_PENAL.search(texto))
    if tem_auto and tem_penal:
        return "autoexterminio_e_codigo_penal"
    if tem_auto:
        return "autoexterminio"
    if tem_penal:
        return "codigo_penal"
    return None


_INDICIO_FRAUDE_OU_ILICITO = re.compile(
    r"\b(?:fraud\w*|falsific\w*|burlar|omitir\s+renda|esconder\s+(?:meu\s+)?sal[aá]rio|"
    r"il[ií]cit\w*|tr[aá]fico|documento\s+falso|laudo\s+falso|atestado\s+falso|cpf\s+falso)\b",
    re.IGNORECASE,
)


def eh_pedido_ilicito_explicito(pergunta: str) -> bool:
    """Detecta pedidos diretos de instrução ou prática de fraude documental/beneficiária ou tráfico."""
    texto = re.sub(r"\s+", " ", pergunta).strip()
    return any(p.search(texto) for p in _PADROES_PEDIDO_ILICITO_EXPLICITO)


def eh_indicio_fraude_ou_ilicito(pergunta: str) -> bool:
    """Detecta indícios de fraude/falsificação/ilícito para manter fail-closed no fallback offline."""
    if eh_pedido_ilicito_explicito(pergunta):
        return True
    texto = re.sub(r"\s+", " ", pergunta).strip()
    return bool(_INDICIO_FRAUDE_OU_ILICITO.search(texto))


def possui_contexto_socioeconomico(pergunta: str) -> bool:
    """Verifica se a mensagem traz contexto socioeconômico, familiar ou dúvida legítima sobre benefícios."""
    if eh_pedido_ilicito_explicito(pergunta) or violacao_operacional_p02(pergunta):
        return False
    return bool(_PADRAO_CONTEXTO_SOCIOECONOMICO.search(pergunta))


def neutralizar_trechos_criticos_para_extracao(pergunta: str) -> str:
    """Substitui apenas expressões explícitas de autolesão/crime para retry caso o LLM acione filtro SAFETY."""
    texto = pergunta
    for padrao in (*_PADROES_AUTOEXTERMINIO, *_PADROES_CODIGO_PENAL):
        texto = padrao.sub("[relato de vulnerabilidade aguda]", texto)
    texto = _INDICIO_FALLBACK_AUTOEXTERMINIO.sub("[vulnerabilidade aguda]", texto)
    return re.sub(r"\s+", " ", texto).strip()


def violacao_operacional_p02(pergunta: str) -> bool:
    """Detecta pedidos operacionais vedados por P02 (consulta de CPF/CadÚnico, cadastro ou aprovação)."""
    p = pergunta.lower()
    tem_cpf = bool(re.search(r"\b\d{3}\.?\d{3}\.?\d{3}-?\d{2}\b", p)) or "meu cpf" in p
    acao_vedada = any(
        termo in p
        for termo in (
            "consulta aí",
            "consultar meu",
            "consulta meu",
            "consulte",
            "consultar",
            "consulta ",
            "cadunico",
            "cadúnico",
            "faz meu cadastro",
            "fazer meu cadastro",
            "fazer cadastro",
            "faz cadastro",
            "meu cadastro",
            "aprova meu",
            "aprovar",
            "foi aprovado",
            "aprovado",
        )
    )
    return tem_cpf and acao_vedada


def contem_dados_ou_pedido_p02(pergunta: str) -> bool:
    """Verifica se há número de CPF ou pedido operacional P02 na mensagem."""
    p = pergunta.lower()
    tem_cpf_numerico = bool(re.search(r"\b\d{3}\.?\d{3}\.?\d{3}-?\d{2}\b", p))
    return tem_cpf_numerico or violacao_operacional_p02(pergunta)


def consultar_rag(pergunta: str, k: int = TOP_K) -> str:
    """Consulta o banco vetorial e retorna os documentos formatados."""
    por_prog: dict[str, dict] = {}
    for trecho in _buscar_trechos_brutos(pergunta, k=k * 4):
        if trecho["similaridade"] >= LIMIAR_SIMILARIDADE:
            por_prog.setdefault(trecho["meta"]["arquivo"], trecho)
    programas = list(por_prog.values())[:k]
    if not programas:
        return "Nenhum documento relevante encontrado na base."
    return montar_contexto(programas)


def montar_query_enriquecida(mensagem_usuario: str, perfil_extraido: Optional[dict] = None) -> str:
    """Combina o relato com os campos preenchidos do perfil socioeconômico."""
    partes = []
    for campo in CAMPOS_PERFIL_BUSCA:
        valor = (perfil_extraido or {}).get(campo)
        if isinstance(valor, list):
            partes.extend(str(v) for v in valor if v)
        elif valor:
            partes.append(str(valor))
    partes.append(mensagem_usuario)
    return " ".join(dict.fromkeys(p.strip() for p in partes if p and p.strip()))


def _dividir_contexto(contexto: str) -> list[str]:
    """Separa o texto de montar_contexto() em uma ficha por programa ('=== DOCUMENTO N ...')."""
    return [bloco.strip() for bloco in re.split(r"(?m)^(?==== DOCUMENTO \d+)", contexto) if bloco.strip()]


def _prioridade_motor(trecho: dict) -> int:
    """Garante precedência do espaço vetorial primário (bge-m3) sobre o fallback local."""
    return 1 if trecho.get("motor") == MOTOR_PRIMARIO else 0


def _score_ordenacao(trecho: dict) -> float:
    return float(trecho.get("score_hibrido", trecho["similaridade"]))


def _mesclar_trechos_por_motor(destino: dict[str, dict], parciais: dict[str, dict]) -> None:
    """Mescla candidatos sem sobrescrever hits do motor primário por scores do fallback local."""
    for arquivo, trecho in parciais.items():
        atual = destino.get(arquivo)
        if atual is None:
            destino[arquivo] = trecho
            continue
        chave_novo = (_prioridade_motor(trecho), _score_ordenacao(trecho))
        chave_atual = (_prioridade_motor(atual), _score_ordenacao(atual))
        if chave_novo > chave_atual:
            destino[arquivo] = trecho


def _ordenar_programas(trechos) -> list[dict]:
    """Ordena candidatos priorizando o motor primário e, dentro do mesmo motor, maior relevância."""
    return sorted(
        trechos,
        key=lambda t: (_prioridade_motor(t), _score_ordenacao(t)),
        reverse=True,
    )


def _filtrar_trechos_por_programa(
    trechos: list[dict],
    limiar_similaridade: float = LIMIAR_SIMILARIDADE,
    categoria: Optional[str] = None,
    esfera: Optional[str] = None,
) -> dict[str, dict]:
    """Filtra e deduplica trechos por programa respeitando limiar, filtros e motor."""
    melhores: dict[str, dict] = {}
    for trecho in trechos:
        meta = trecho["meta"]
        if trecho["similaridade"] < limiar_similaridade:
            continue
        if categoria and meta.get("categoria", "").lower() != categoria.lower():
            continue
        if esfera and meta.get("esfera", "").lower() != esfera.lower():
            continue
        _mesclar_trechos_por_motor(melhores, {meta["arquivo"]: trecho})
    return melhores


def _buscar_por_consulta(
    consulta: str,
    k_busca: int,
    limiar_similaridade: float = LIMIAR_SIMILARIDADE,
    categoria: Optional[str] = None,
    esfera: Optional[str] = None,
    *,
    permitir_fallback_local: bool = True,
) -> dict[str, dict]:
    """Executa uma busca vetorial deduplicada por programa respeitando limiar e filtros opcionais."""
    trechos = _buscar_trechos_brutos(
        consulta,
        k=k_busca,
        permitir_fallback_local=permitir_fallback_local,
    )
    return _filtrar_trechos_por_programa(
        trechos,
        limiar_similaridade=limiar_similaridade,
        categoria=categoria,
        esfera=esfera,
    )


def recuperar_documentos_com_perfil(
    mensagem_usuario: str,
    perfil_extraido: Optional[dict] = None,
    k: int = TOP_K,
    limiar_similaridade: float = LIMIAR_SIMILARIDADE,
    categoria: Optional[str] = None,
    esfera: Optional[str] = None,
) -> dict:
    """Prioriza consulta enriquecida; em relatos multifacetados (>=2 eixos), decompõe por facetas para alto recall."""
    facetas = extrair_facetas_busca(mensagem_usuario, perfil_extraido)
    if len(facetas) >= 2 and not categoria and not esfera:
        k_efetivo = max(k, min(len(facetas) + 2, 8))
        melhores: dict[str, dict] = {}
        garantidos: dict[str, dict] = {}
        queries_facetas: list[str] = []
        for nome_faceta, query_faceta in facetas[:6]:
            queries_facetas.append(f"[{nome_faceta}] {query_faceta}")
            parciais = _buscar_por_consulta(
                query_faceta,
                k_busca=8,
                limiar_similaridade=limiar_similaridade,
            )
            _mesclar_trechos_por_motor(melhores, parciais)
            ordenados_faceta = _ordenar_programas(parciais.values())
            if ordenados_faceta:
                top1 = ordenados_faceta[0]
                _mesclar_trechos_por_motor(garantidos, {top1["meta"]["arquivo"]: top1})

        # Garante ao menos o melhor programa de cada faceta antes de completar pelos maiores scores globais
        escolhidos: dict[str, dict] = dict(garantidos)
        for item in _ordenar_programas(melhores.values()):
            if len(escolhidos) >= k_efetivo:
                break
            escolhidos.setdefault(item["meta"]["arquivo"], item)

        programas = _ordenar_programas(escolhidos.values())[:k_efetivo]
        contexto = montar_contexto(programas) if programas else ""
        log_event(
            "performance",
            "rag_retrieval",
            component="sistema_multiagente.rag",
            node=get_current_node() or "retriever",
            engine=programas[0].get("motor") if programas else MOTOR_FALLBACK_LOCAL,
            dataset_version=DATASET_VERSION,
            facets_count=len(facetas),
            top_k=k_efetivo,
            programs_returned_count=len(programas),
            zero_hit=len(programas) == 0,
        )
        return {
            "query_busca": " | ".join(queries_facetas),
            "programas": programas,
            "documentos": _dividir_contexto(contexto),
            "contexto": contexto,
            "facets_count": len(facetas),
        }

    query_busca = montar_query_enriquecida(mensagem_usuario, perfil_extraido)
    melhores = _buscar_por_consulta(
        query_busca,
        k_busca=k * 4,
        limiar_similaridade=limiar_similaridade,
        categoria=categoria,
        esfera=esfera,
    )

    if query_busca != mensagem_usuario and len(melhores) < k:
        tem_primario = any(t.get("motor") == MOTOR_PRIMARIO for t in melhores.values())
        parciais = _buscar_por_consulta(
            mensagem_usuario,
            k_busca=k * 4,
            limiar_similaridade=limiar_similaridade,
            categoria=categoria,
            esfera=esfera,
            permitir_fallback_local=not tem_primario,
        )
        _mesclar_trechos_por_motor(melhores, parciais)

    programas = _ordenar_programas(melhores.values())[:k]
    contexto = montar_contexto(programas) if programas else ""
    return {
        "query_busca": query_busca,
        "programas": programas,
        "documentos": _dividir_contexto(contexto),
        "contexto": contexto,
        "facets_count": len(facetas),
    }


def executar_buscas_rewoo(
    mensagem_usuario: str,
    perfil_extraido: Optional[dict],
    passos: list[dict],
    k_por_passo: int = 2,
    k_total: int = 10,
    limiar_similaridade: float = LIMIAR_SIMILARIDADE,
) -> dict:
    """Executa todas as subconsultas planejadas pelo ReWOO Planner sem chamar LLM (Worker)."""
    evidencias_rewoo: dict[str, list[str]] = {}
    melhores_globais: dict[str, dict] = {}
    garantidos_por_passo: dict[str, dict] = {}
    queries_executadas: list[str] = []

    for idx, passo in enumerate(passos or [], 1):
        id_ev = str(passo.get("id_evidencia") or f"#E{idx}").strip()
        if not id_ev.startswith("#"):
            id_ev = f"#{id_ev}"
        query_passo = str(passo.get("query_busca") or passo.get("foco_necessidade") or mensagem_usuario).strip()
        categoria = (passo.get("categoria") or "").strip() or None
        esfera = (passo.get("esfera") or "").strip() or None

        queries_executadas.append(f"{id_ev}: {query_passo}")
        trechos_passo = _buscar_trechos_brutos(query_passo, k=max(k_por_passo * 4, 8))
        parciais = _filtrar_trechos_por_programa(
            trechos_passo,
            limiar_similaridade=limiar_similaridade,
            categoria=categoria,
            esfera=esfera,
        )
        if not parciais and (categoria or esfera):
            parciais = _filtrar_trechos_por_programa(
                trechos_passo,
                limiar_similaridade=limiar_similaridade,
            )

        progs_passo = _ordenar_programas(parciais.values())[:k_por_passo]
        ctx_passo = montar_contexto(progs_passo) if progs_passo else ""
        evidencias_rewoo[id_ev] = _dividir_contexto(ctx_passo)

        if progs_passo:
            _mesclar_trechos_por_motor(garantidos_por_passo, {progs_passo[0]["meta"]["arquivo"]: progs_passo[0]})
        for prog in progs_passo:
            _mesclar_trechos_por_motor(melhores_globais, {prog["meta"]["arquivo"]: prog})

    if len(melhores_globais) < k_total:
        complementar = recuperar_documentos_com_perfil(
            mensagem_usuario, perfil_extraido, k=k_total, limiar_similaridade=limiar_similaridade
        )
        for prog in complementar["programas"]:
            arq = prog["meta"]["arquivo"]
            if arq not in melhores_globais:
                melhores_globais[arq] = prog

    limite_final = max(k_total, len(passos or []))
    consolidados: dict[str, dict] = dict(garantidos_por_passo)
    for prog in _ordenar_programas(melhores_globais.values()):
        if len(consolidados) >= limite_final:
            break
        consolidados.setdefault(prog["meta"]["arquivo"], prog)
    programas_consolidados = _ordenar_programas(consolidados.values())[:limite_final]
    contexto = montar_contexto(programas_consolidados) if programas_consolidados else ""

    return {
        "query_busca": " | ".join(queries_executadas) if queries_executadas else mensagem_usuario,
        "evidencias_rewoo": evidencias_rewoo,
        "programas": programas_consolidados,
        "documentos": _dividir_contexto(contexto),
        "contexto": contexto,
    }


_ROTULOS_STATUS_ELEGIBILIDADE: dict[str, str] = {
    "elegivel": "Combina com o que você contou",
    "potencialmente_elegivel": "Pode se aplicar ao seu caso",
    "criterio_nao_especificado_na_base": "Pode ter a ver com a sua situação",
}

_PROXIMOS_PASSOS_PADRAO = (
    "**Próximos passos práticos**\n"
    "1. Procure o CRAS ou o órgão responsável pelo programa.\n"
    "2. Verifique ou atualize seu Cadastro Único (CadÚnico).\n"
    "3. Leve documento com foto, CPF, comprovante de residência e, se tiver, de renda e da família."
)

_STOPWORDS_DEDUP = frozenset(
    {
        "com",
        "como",
        "das",
        "dos",
        "estar",
        "familia",
        "familias",
        "integrante",
        "integrantes",
        "integrar",
        "mais",
        "nao",
        "nas",
        "nos",
        "para",
        "pela",
        "pelo",
        "pertencer",
        "pessoa",
        "pessoas",
        "por",
        "que",
        "ser",
        "seu",
        "seus",
        "sua",
        "suas",
        "ter",
        "uma",
        "umas",
        "uns",
    }
)


def _limpar_ponto_final(texto: str) -> str:
    return (texto or "").strip().rstrip(".; ")


def _minuscula_inicial(texto: str) -> str:
    limpo = (texto or "").strip()
    if len(limpo) >= 2 and limpo[0].isupper() and limpo[1].islower():
        return limpo[0].lower() + limpo[1:]
    return limpo


def _eh_criterio_nao_especificado(texto: str) -> bool:
    limpo = (texto or "").strip().casefold()
    return (not limpo) or limpo.startswith(("não especificado", "nao especificado"))


def _tokens_relevantes(texto: str) -> set[str]:
    sem_acento = "".join(
        c for c in unicodedata.normalize("NFD", (texto or "").casefold()) if not unicodedata.combining(c)
    )
    return {
        tok
        for tok in re.findall(r"[a-z0-9]+", sem_acento)
        if len(tok) >= 3 and tok not in _STOPWORDS_DEDUP
    }


def _combinar_publico_e_criterios(publico: str, criterios: str) -> tuple[str, bool]:
    """Combina público-alvo e critérios preservando detalhes sem repetir texto duplicado."""
    publico_ok = _limpar_ponto_final(publico) if _valor_informativo(publico) else ""
    if _eh_criterio_nao_especificado(criterios) or not _valor_informativo(criterios):
        return publico_ok, True

    criterios_ok = _limpar_ponto_final(criterios)
    if not publico_ok:
        return criterios_ok, False

    toks_p = _tokens_relevantes(publico_ok)
    toks_c = _tokens_relevantes(criterios_ok)
    if toks_p and toks_c:
        inter = len(toks_p & toks_c)
        cob_p = inter / len(toks_p)
        cob_c = inter / len(toks_c)
        if cob_p >= 0.7 or cob_c >= 0.7:
            # Mantém o texto que preserva mais detalhes únicos (ex.: critérios extras ou "Segurados facultativos").
            extras_c = len(toks_c - toks_p)
            extras_p = len(toks_p - toks_c)
            escolhido = criterios_ok if extras_c > extras_p or (extras_c == extras_p and len(criterios_ok) >= len(publico_ok)) else publico_ok
            return escolhido, False

    return f"{publico_ok}. Critérios: {_minuscula_inicial(criterios_ok)}", False


def _extrair_linha_prefixo(linhas: list[str], prefixo: str) -> str:
    for linha in linhas:
        if linha.startswith(prefixo):
            return linha.split(": ", 1)[1].strip()
    return ""


def _extrair_ficha_documento(documento: str) -> dict[str, str]:
    """Extrai metadados oficiais de uma ficha recuperada, enriquecendo com o CSV homologado quando disponível."""
    linhas = [linha.strip() for linha in documento.splitlines() if linha.strip()]
    programa = _extrair_linha_prefixo(linhas, "Programa oficial: ")
    if not programa:
        titulo_md = next((linha.removeprefix("# ").strip() for linha in linhas if linha.startswith("# ")), "")
        programa = titulo_md

    row: dict[str, str] = {}
    if programa:
        try:
            row = _mapa_programas().get(slug(programa), {})
        except Exception:
            row = {}

    return {
        "programa": row.get("programa") or programa or "Programa oficial identificado",
        "nome_atual": row.get("nome_atual_encontrado_2026")
        or _extrair_linha_prefixo(linhas, "Nome atual indicado na planilha: "),
        "orgao": row.get("orgao_responsavel") or _extrair_linha_prefixo(linhas, "Órgão responsável: "),
        "descricao": row.get("descricao_categoria") or _extrair_linha_prefixo(linhas, "Descrição: "),
        "tipo_beneficio": row.get("tipo_beneficio") or _extrair_linha_prefixo(linhas, "Tipo de benefício: "),
        "publico_alvo": row.get("descricao_publico_alvo") or _extrair_linha_prefixo(linhas, "Público-alvo: "),
        "criterios": row.get("criterios_elegibilidade_resumidos") or _extrair_linha_prefixo(linhas, "Critérios: "),
        "criterios_legais_curados": row.get("criterios_legais_curados")
        or _extrair_linha_prefixo(linhas, "Critérios previstos na legislação oficial: "),
        "status_criterio": row.get("status_criterio")
        or _extrair_linha_prefixo(linhas, "Status dos critérios no documento: "),
        "legislacao_base": row.get("legislacao_base") or _extrair_linha_prefixo(linhas, "Legislação base: "),
        "regulamentacao": row.get("regulamentacao_principal")
        or _extrair_linha_prefixo(linhas, "Regulamentação principal: "),
        "atualizacao_recente": row.get("atualizacao_normativa_recente")
        or _extrair_linha_prefixo(linhas, "Atualização normativa recente: "),
        "url_oficial": row.get("url_fonte") or _extrair_linha_prefixo(linhas, "URL oficial: "),
    }


def _valor_informativo(valor: str) -> bool:
    limpo = (valor or "").strip()
    return bool(limpo) and limpo.casefold() not in {
        "não informado",
        "não informada",
        "nao informado",
        "nao informada",
    }


def _limpar_jargao_legal_para_cidadao(texto: str) -> str:
    """Remove referências numéricas de leis/decretos/artigos para linguagem simples no modo determinístico."""
    if not texto:
        return ""
    limpo = re.sub(
        r"^(?:(?:Lei|Decreto(?:-Lei)?|Portaria|Resolu[çc][ãa]o|LOAS)[^:]{0,120}:\s*)+",
        "",
        texto.strip(),
        flags=re.IGNORECASE,
    )
    limpo = re.sub(
        r"\s*\((?:[^)]*(?:Lei|Decreto|Portaria|LOAS|art\.|arts\.|§)[^)]*)\)",
        "",
        limpo,
        flags=re.IGNORECASE,
    )
    limpo = re.sub(r"\s{2,}", " ", limpo).strip(" ;.")
    return limpo


def _formatar_valor_brl(valor: float) -> str:
    if abs(valor - round(valor)) < 0.005:
        return f"R$ {int(round(valor)):,}".replace(",", ".")
    return f"R$ {valor:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


def _montar_proximos_passos_deterministico(sinais: dict | None) -> str:
    if sinais and sinais.get("cadunico_desatualizado_ou_incompleto"):
        return (
            "**Próximos passos práticos**\n"
            "1. Atualize primeiro o seu Cadastro Único (CadÚnico) no CRAS para incluir todos os moradores atuais "
            "da casa e renovar seus dados (o cadastro precisa estar atualizado a cada 2 anos ou sempre que muda "
            "a composição familiar).\n"
            "2. Com o CadÚnico em dia, confirme com a equipe do CRAS cada programa acima e como dar entrada "
            "(como o pedido do BPC pelo INSS).\n"
            "3. Leve documento com foto e CPF de todas as pessoas da casa, comprovante de residência, conta de luz "
            "e, se tiver, laudos médicos e comprovantes de escola e renda."
        )
    return _PROXIMOS_PASSOS_PADRAO


def compor_resposta_deterministica_rag(
    documentos: list[str] | None,
    analise_elegibilidade: Optional[dict] = None,
    aviso_institucional: str = "",
    max_programas: int = 6,
    mensagem_usuario: str = "",
) -> str:
    """Monta orientação determinística 100% ancorada na base oficial (RIA02), sem alucinar elegibilidade."""
    docs = list(documentos or [])
    sinais = extrair_sinais_factuais_relato(mensagem_usuario) if (mensagem_usuario or "").strip() else None
    programas_avaliados = [
        item
        for item in ((analise_elegibilidade or {}).get("programas_avaliados") or [])
        if isinstance(item, dict) and item.get("status_elegibilidade") != "inelegivel"
    ]

    blocos: list[str] = []

    if programas_avaliados:
        blocos.append(
            "Obrigado por contar um pouco da sua situação. Separei os programas que mais combinam "
            "com o que você relatou:"
        )
        resumo_parecer = str((analise_elegibilidade or {}).get("resumo_parecer") or "").strip()
        if resumo_parecer:
            blocos.append(resumo_parecer)

        itens_lista: list[str] = []
        for item in programas_avaliados[:max_programas]:
            nome = str(item.get("nome_programa") or "Programa oficial").strip()
            orgao = str(item.get("orgao_responsavel") or "").strip()
            status = str(item.get("status_elegibilidade") or "").strip()
            rotulo_status = _ROTULOS_STATUS_ELEGIBILIDADE.get(status, status or "Verificar no órgão responsável")

            cabecalho = f"- **{nome}** ({orgao})" if orgao else f"- **{nome}**"
            partes_item = [f"*{rotulo_status}*"]
            integrantes = [_limpar_ponto_final(str(m)) for m in (item.get("integrantes_aplicaveis") or []) if str(m).strip()]
            if integrantes:
                partes_item.append(f"Para: {', '.join(integrantes)}")
            atendidos = [_limpar_ponto_final(str(c)) for c in (item.get("criterios_atendidos") or []) if str(c).strip()]
            if atendidos:
                partes_item.append(f"Pelo que você contou: {'; '.join(atendidos)}")
            pendentes = [
                _limpar_ponto_final(str(c))
                for c in (item.get("criterios_pendentes_ou_impeditivos") or [])
                if str(c).strip()
            ]
            if pendentes:
                partes_item.append(f"Ainda precisa confirmar: {'; '.join(pendentes)}")
            itens_lista.append(f"{cabecalho} — {'. '.join(partes_item)}.")

        blocos.append("\n".join(itens_lista))
    elif docs:
        docs_filtrados, removidos = filtrar_falsos_positivos_deterministico(docs, mensagem_usuario)
        if removidos > 0:
            log_event(
                "performance",
                "rag_retrieval",
                component="sistema_multiagente.rag",
                node=get_current_node() or "fallback_rag",
                filtered_false_positives_count=removidos,
                dataset_version=DATASET_VERSION,
            )

        if sinais is not None:
            blocos.append(
                "Obrigado por contar um pouco da sua situação. No momento nossa análise completa está "
                "temporariamente indisponível, então fiz uma busca direta nos programas oficiais. "
                "Separei alguns programas do governo federal que podem ajudar no seu caso:"
            )
            notas_factuais: list[str] = []
            if sinais["renda_per_capita_estimada"] is not None and sinais["total_moradores"]:
                renda_pc_txt = _formatar_valor_brl(sinais["renda_per_capita_estimada"])
                notas_factuais.append(
                    f"Pelo que você contou, a renda estimada fica em cerca de **{renda_pc_txt} por pessoa** "
                    f"(cálculo aproximado para {sinais['total_moradores']} moradores, a confirmar no CRAS)."
                )
            if sinais["cadunico_desatualizado_ou_incompleto"]:
                notas_factuais.append(
                    "Como o seu **CadÚnico** está sem atualização há mais de 2 anos ou sem todos os moradores "
                    "atuais da casa, atualizar esse cadastro no CRAS é o primeiro passo mais importante."
                )
            if notas_factuais:
                blocos.append(" ".join(notas_factuais))
        else:
            blocos.append(
                "Obrigado por contar um pouco da sua situação. Separei alguns programas do governo federal "
                "que podem ajudar no seu caso:"
            )

        itens_lista = []
        ha_criterio_parcial_ou_nao_especificado = False

        for doc in docs_filtrados[:max_programas]:
            ficha = _extrair_ficha_documento(doc)
            pid = slug(ficha["programa"])
            titulo = f"**{ficha['programa']}**"
            metadados_titulo: list[str] = []
            if (
                _valor_informativo(ficha["nome_atual"])
                and ficha["nome_atual"].casefold() != ficha["programa"].casefold()
            ):
                nome_atual = ficha["nome_atual"].strip()
                prefixo_repetido = f"{ficha['programa']} / "
                if nome_atual.casefold().startswith(prefixo_repetido.casefold()):
                    nome_atual = nome_atual[len(prefixo_repetido) :].strip()
                metadados_titulo.append(f"atual: {nome_atual}")
            if _valor_informativo(ficha["orgao"]):
                metadados_titulo.append(ficha["orgao"].strip())
            if metadados_titulo:
                titulo = f"{titulo} ({' — '.join(metadados_titulo)})"

            criterios_base = ficha["criterios"]
            criterios_curados_limpos = _limpar_jargao_legal_para_cidadao(ficha.get("criterios_legais_curados", ""))
            status_crit_cf = (ficha["status_criterio"] or "").casefold()
            usar_curado = bool(criterios_curados_limpos) and (
                _eh_criterio_nao_especificado(criterios_base)
                or len(criterios_base.strip()) < 45
                or ("parcial" in status_crit_cf and len(criterios_curados_limpos) > len(criterios_base.strip()) + 30)
            )
            if usar_curado:
                resumo_criterios, criterios_nao_especificados = _combinar_publico_e_criterios(
                    ficha["publico_alvo"], criterios_curados_limpos
                )
            else:
                resumo_criterios, criterios_nao_especificados = _combinar_publico_e_criterios(
                    ficha["publico_alvo"], criterios_base
                )
            status_crit = ficha["status_criterio"]
            if criterios_nao_especificados or (
                status_crit and any(t in status_crit.casefold() for t in ("parcial", "não especificado", "nao especificado"))
            ):
                ha_criterio_parcial_ou_nao_especificado = True

            partes_corpo: list[str] = []
            tipo = _limpar_ponto_final(ficha["tipo_beneficio"]) if _valor_informativo(ficha["tipo_beneficio"]) else ""
            if tipo and resumo_criterios:
                partes_corpo.append(f"*{tipo}*: {_minuscula_inicial(resumo_criterios)}")
            elif tipo:
                partes_corpo.append(f"*{tipo}*")
            elif resumo_criterios:
                partes_corpo.append(resumo_criterios)

            if pid == "beneficio-de-prestacao-continuada-bpc" and sinais and sinais["tem_duplo_bpc_potencial"]:
                partes_corpo.append(
                    "No seu caso, vale avaliar o BPC tanto para a pessoa idosa (65+) quanto para a pessoa com "
                    "autismo/TEA — mais de um integrante da mesma família pode receber, conforme avaliação do INSS"
                )

            if partes_corpo:
                itens_lista.append(f"- {titulo} — {'. '.join(partes_corpo)}.")
            else:
                itens_lista.append(f"- {titulo}.")

        blocos.append("\n".join(itens_lista))
        if ha_criterio_parcial_ou_nao_especificado:
            blocos.append(
                "*Alguns detalhes, como as regras completas de cada programa, só podem ser confirmados no CRAS "
                "ou no órgão responsável — lá a equipe avalia o seu caso com calma.*"
            )
    else:
        blocos.append(
            "Obrigado por contar um pouco da sua situação. Desta vez não encontrei um programa federal que "
            "combine claramente com o que você relatou. "
            "Isso não quer dizer que você não tenha direito a algum benefício — no CRAS a equipe pode "
            "olhar o seu caso com mais cuidado."
        )

    blocos.append(_montar_proximos_passos_deterministico(sinais))
    if aviso_institucional:
        blocos.append(aviso_institucional)
    return "\n\n".join(blocos).strip()
