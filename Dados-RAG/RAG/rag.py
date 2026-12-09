from __future__ import annotations

import json
import os
import re
import sys
import time
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.error import URLError
from urllib.parse import urlparse
from urllib.request import Request, urlopen


RAG_ROOT = Path(__file__).resolve().parent
_PROJECT_ROOT = RAG_ROOT.parents[1]
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.append(str(_PROJECT_ROOT))

try:
    from observabilidade import (
        get_current_node as _obs_get_current_node,
        get_metrics_collector as _obs_get_metrics_collector,
        log_event as _obs_log_event,
        sanitizar_mensagem_erro as _obs_sanitizar_erro,
        sanitizar_url_host as _obs_sanitizar_host,
    )
except ImportError:  # pragma: no cover - fallback caso Dados-RAG rode isolado fora do monorepo
    def _obs_get_current_node() -> str | None:
        return None

    def _obs_get_metrics_collector() -> Any:
        return None

    def _obs_log_event(*_args: Any, **_kwargs: Any) -> None:
        return None

    def _obs_sanitizar_erro(exc: BaseException, limite: int = 200) -> str:
        return f"{type(exc).__name__}: {exc}"[:limite]

    def _obs_sanitizar_host(url: str | None) -> str | None:
        return None
LOCAL_APP_DATA = os.environ.get("LOCALAPPDATA")
DEFAULT_VECTOR_DB_PATH = (
    Path(LOCAL_APP_DATA) / "AssistenteVirtualDF" / "vetor-v3"
    if os.name == "nt" and LOCAL_APP_DATA
    else RAG_ROOT.parent / "vetor-v3"
)
VECTOR_DB_PATH = Path(os.environ.get("VECTOR_DB_PATH") or DEFAULT_VECTOR_DB_PATH)
OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://127.0.0.1:11434").rstrip("/")
OLLAMA_EMBEDDING_MODEL = os.environ.get("OLLAMA_EMBEDDING_MODEL", "bge-m3")
RAG_MIN_SIMILARITY = float(os.environ.get("RAG_MIN_SIMILARITY", "0.532"))
DEFAULT_OLLAMA_EMBED_TIMEOUT = 15.0
OLLAMA_EMBED_TIMEOUT = float(
    os.environ.get("OLLAMA_EMBED_TIMEOUT", str(DEFAULT_OLLAMA_EMBED_TIMEOUT))
)
OLLAMA_EVALUATION_MODEL = os.environ.get("OLLAMA_EVALUATION_MODEL", "qwen2.5:3b")
COLLECTION_NAME = "fontes_oficiais_df"
DATASET_VERSION = "programas-sociais-legislacao-v4"
CHUNK_SIZE = 1200
CHUNK_OVERLAP = 180
NO_CONTEXT_RESPONSE = (
    "Não encontrei informação suficientemente relacionada na base para responder. "
    "Isso não significa que você não tenha direito a um benefício. "
    "Tente reformular a pergunta ou consulte um órgão oficial."
)

QUERY_EXPANSIONS = {
    "absorv": "dignidade menstrual absorventes",
    "agua": "cisternas tarifa social agua saneamento",
    "aluguel": "moradia habitacao",
    "aposentadoria": "pessoa idosa BPC beneficio prestacao continuada",
    "autis": "pessoa com deficiencia TEA BPC beneficio prestacao continuada",
    "baixa renda": "CadÚnico pobreza transferência de renda Bolsa Família",
    "bebe": "primeira infancia criancas",
    "bico": "trabalho informal baixa renda Bolsa Familia transferencia de renda CadUnico",
    "botij": "auxilio gas GLP Gas do Povo",
    "casa": "moradia habitacao",
    "cesta": "alimentos distribuicao seguranca alimentar",
    "comida": "alimentos seguranca alimentar cesta",
    "conta propria": "trabalho informal baixa renda Bolsa Familia transferencia de renda CadUnico",
    "deficien": "pessoa com deficiencia BPC auxilio inclusao",
    "desempreg": "baixa renda transferencia de renda Bolsa Familia",
    "dona de casa": "INSS facultativo baixa renda contribuicao previdenciaria trabalho domestico",
    "ensino medio": "Pe-de-Meia ensino medio incentivo financeiro educacional",
    "escola publica": "Pe-de-Meia educacao basica rede publica Internet Brasil",
    "faculdade": "ensino superior FIES PNAES Sisu",
    "faxina": "trabalho informal baixa renda Bolsa Familia transferencia de renda CadUnico",
    "fome": "inseguranca alimentar distribuicao de alimentos",
    "gas": "auxilio gas GLP Gas do Povo",
    "gestant": "primeira infancia acompanhamento",
    "idos": "pessoa idosa BPC beneficio prestacao continuada",
    "informal": "trabalho informal baixa renda Bolsa Familia transferencia de renda CadUnico",
    "inss": "facultativo baixa renda contribuicao previdenciaria trabalho domestico",
    "laudo": "pessoa com deficiencia BPC beneficio prestacao continuada",
    "luz": "energia eletrica tarifa social Luz do Povo",
    "mae solo": "Bolsa Familia transferencia de renda familia pobreza CadUnico",
    "mae solteira": "Bolsa Familia transferencia de renda familia pobreza CadUnico",
    "onib": "passe livre transporte interestadual",
    "pai solo": "Bolsa Familia transferencia de renda familia pobreza CadUnico",
    "pcd": "pessoa com deficiencia BPC auxilio inclusao",
    "remedio": "medicamentos farmacia popular",
    "roca": "rural agricultura familiar",
    "seca": "cisternas agua zona rural",
    "sem carteira": "trabalho informal baixa renda Bolsa Familia transferencia de renda CadUnico",
    "tea": "pessoa com deficiencia autismo BPC beneficio prestacao continuada",
}

_PADRAO_INSS_NEGATIVO = re.compile(
    r"\b(?:nunca\s+pagou|nao\s+pagou|sem\s+contribuir|sem\s+contribuicao|nao\s+contribui\w*|sem)\s+(?:o\s+)?inss\b",
    re.IGNORECASE,
)
_PADRAO_FOCO_EXCLUSIVO_EDUCACAO_OU_GAS = re.compile(
    r"\b(?:pe[- ]de[- ]meia|ensino\s+medio|auxilio\s+gas|gas\s+do\s+povo|botij\w*|glp)\b",
    re.IGNORECASE,
)
_PADRAO_FOCO_RENDA_FAMILIA = re.compile(
    r"\b(?:bolsa\s+familia|transferencia\s+de\s+renda|mae\s+sol\w*|desempreg\w*|faxina|sem\s+carteira|pobreza)\b",
    re.IGNORECASE,
)


class ModelUnavailableError(RuntimeError):
    pass


if not 0 <= RAG_MIN_SIMILARITY <= 1:
    raise ValueError("RAG_MIN_SIMILARITY precisa estar entre 0 e 1.")
if OLLAMA_EMBED_TIMEOUT <= 0:
    raise ValueError("OLLAMA_EMBED_TIMEOUT precisa ser maior que zero.")


def _resolve_ollama_timeout(timeout: float | None = None) -> float:
    if timeout is not None:
        resolved = float(timeout)
        if resolved <= 0:
            raise ValueError("O timeout do Ollama precisa ser maior que zero.")
        return resolved
    raw_env = os.environ.get("OLLAMA_EMBED_TIMEOUT", "").strip()
    if raw_env:
        try:
            parsed = float(raw_env)
            if parsed > 0:
                return parsed
        except ValueError:
            pass
    return OLLAMA_EMBED_TIMEOUT


@dataclass(frozen=True)
class SourceChunk:
    id: str
    text: str
    metadata: dict[str, str]


def is_official_url(url: str) -> bool:
    parsed_url = urlparse(url)
    hostname = parsed_url.hostname or ""
    return parsed_url.scheme == "https" and any(
        hostname == domain or hostname.endswith(f".{domain}")
        for domain in ("gov.br", "leg.br")
    )


def expand_question(question: str) -> str:
    decomposed = unicodedata.normalize("NFKD", question.casefold())
    normalized = "".join(
        character for character in decomposed if not unicodedata.combining(character)
    )
    inss_negativo = bool(_PADRAO_INSS_NEGATIVO.search(normalized)) and not bool(
        re.search(r"\bdona de casa\b|\bfacultativo\b|\bpagar\s+(?:o\s+)?inss\b", normalized)
    )
    # Em subconsultas curtas focadas em educação (Pé-de-Meia) ou gás, evita que "baixa renda"
    # injete "Bolsa Família" e derrube o programa-alvo no ranking vetorial.
    subconsulta_tematica_especifica = (
        len(normalized) <= 180
        and bool(_PADRAO_FOCO_EXCLUSIVO_EDUCACAO_OU_GAS.search(normalized))
        and not bool(_PADRAO_FOCO_RENDA_FAMILIA.search(normalized))
    )
    expansions: list[str] = []
    for term, expansion in QUERY_EXPANSIONS.items():
        if not re.search(rf"\b{re.escape(term)}", normalized):
            continue
        if term == "casa" and re.search(r"\bdona de casa\b", normalized):
            continue
        if term == "inss" and inss_negativo:
            continue
        if term == "baixa renda" and subconsulta_tematica_especifica:
            continue
        expansions.append(expansion)
    # Idade explícita >= 65 anos indica potencial elegibilidade à pessoa idosa / BPC
    # mesmo quando o cidadão não escreve a palavra "idoso/idosa".
    if re.search(r"\b(?:6[5-9]|[7-9]\d)\s*anos\b", normalized):
        expansions.append("pessoa idosa 65 anos BPC beneficio prestacao continuada")
    return " ".join(dict.fromkeys((question, *expansions)))


def chunk_text(text: str, chunk_size: int = CHUNK_SIZE, overlap: int = CHUNK_OVERLAP) -> list[str]:
    if chunk_size <= 0 or overlap < 0 or overlap >= chunk_size:
        raise ValueError("O tamanho do trecho e a sobreposição são inválidos.")

    normalized_text = "\n".join(line.strip() for line in text.splitlines()).strip()
    if not normalized_text:
        return []

    chunks: list[str] = []
    start = 0
    while start < len(normalized_text):
        end = min(start + chunk_size, len(normalized_text))
        if end < len(normalized_text):
            boundary = normalized_text.rfind(" ", start + chunk_size // 2, end)
            if boundary > start:
                end = boundary
        chunk = normalized_text[start:end].strip()
        if chunk:
            chunks.append(chunk)
        if end == len(normalized_text):
            break
        start = max(start + 1, end - overlap)
    return chunks


def request_ollama(
    endpoint: str,
    payload: dict[str, Any],
    timeout: float | None = None,
) -> dict[str, Any]:
    request = Request(
        f"{OLLAMA_URL}{endpoint}",
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    resolved_timeout = _resolve_ollama_timeout(timeout)
    model_name = payload.get("model") if isinstance(payload.get("model"), str) else OLLAMA_EMBEDDING_MODEL
    batch_input = payload.get("input")
    batch_size = len(batch_input) if isinstance(batch_input, list) else (1 if isinstance(batch_input, str) else None)
    start = time.perf_counter()
    try:
        with urlopen(request, timeout=resolved_timeout) as response:
            http_status = getattr(response, "status", 200)
            result = json.loads(response.read().decode("utf-8"))
    except (OSError, URLError, TimeoutError, json.JSONDecodeError) as exc:
        latency_ms = round((time.perf_counter() - start) * 1000.0, 2)
        _obs_log_event(
            "access",
            "outbound_api_call",
            component="Dados-RAG.RAG.rag",
            level="WARNING",
            direction="outbound",
            api_kind="embedding",
            provider="ollama_embed",
            endpoint_logical=f"ollama:{endpoint}",
            target_host=_obs_sanitizar_host(OLLAMA_URL),
            model=model_name,
            tier="embedding",
            agent=_obs_get_current_node() or "rag_embed",
            node=_obs_get_current_node() or "rag_embed",
            call_mode="embed",
            attempt=1,
            max_attempts=1,
            latency_ms=latency_ms,
            http_status=None,
            success=False,
            error_category="rag_unavailable",
            error_message=_obs_sanitizar_erro(exc),
            batch_size=batch_size,
            token_source="unavailable",
        )
        _obs_log_event(
            "error",
            "outbound_api_error",
            component="Dados-RAG.RAG.rag",
            level="ERROR",
            provider="ollama_embed",
            model=model_name,
            node=_obs_get_current_node() or "rag_embed",
            error_type=type(exc).__name__,
            error_category="rag_unavailable",
            message_sanitized=_obs_sanitizar_erro(exc),
        )
        raise ModelUnavailableError(
            "Não foi possível acessar o Ollama para gerar embeddings. Inicie o serviço "
            "local e confira o modelo de embeddings configurado."
        ) from exc
    if not isinstance(result, dict):
        raise ModelUnavailableError("O Ollama retornou embeddings em formato inválido.")
    latency_ms = round((time.perf_counter() - start) * 1000.0, 2)
    prompt_tokens = result.get("prompt_eval_count")
    inp_tokens = prompt_tokens if isinstance(prompt_tokens, int) and not isinstance(prompt_tokens, bool) else None
    _obs_log_event(
        "access",
        "outbound_api_call",
        component="Dados-RAG.RAG.rag",
        level="INFO",
        direction="outbound",
        api_kind="embedding",
        provider="ollama_embed",
        endpoint_logical=f"ollama:{endpoint}",
        target_host=_obs_sanitizar_host(OLLAMA_URL),
        model=model_name,
        tier="embedding",
        agent=_obs_get_current_node() or "rag_embed",
        node=_obs_get_current_node() or "rag_embed",
        call_mode="embed",
        attempt=1,
        max_attempts=1,
        latency_ms=latency_ms,
        http_status=http_status if isinstance(http_status, int) else 200,
        success=True,
        input_tokens=inp_tokens,
        output_tokens=None,
        total_tokens=inp_tokens,
        token_source="ollama_eval_count" if inp_tokens is not None else "unavailable",
        batch_size=batch_size,
    )
    return result


def embed_texts(texts: list[str], timeout: float | None = None) -> list[list[float]]:
    payload = {"model": OLLAMA_EMBEDDING_MODEL, "input": texts}
    result = (
        request_ollama("/api/embed", payload, timeout=timeout)
        if timeout is not None
        else request_ollama("/api/embed", payload)
    )
    embeddings = result.get("embeddings")
    if (
        not isinstance(embeddings, list)
        or len(embeddings) != len(texts)
        or any(
            not isinstance(vector, list)
            or not vector
            or any(not isinstance(value, (int, float)) for value in vector)
            for vector in embeddings
        )
    ):
        raise ModelUnavailableError("O modelo de embeddings retornou vetores inválidos.")
    return embeddings


def compose_answer(context: list[dict[str, Any]]) -> str:
    if not context:
        return NO_CONTEXT_RESPONSE

    source = context[0]
    program_name = source.get("program_name") or "Programa encontrado"
    current_name = source.get("current_name", "").strip()
    agency = source.get("agency_id", "").strip()
    summary = source.get("summary", "").strip()
    benefit_type = source.get("benefit_type", "").strip()
    audience = source.get("audience", "").strip()
    criteria = source.get("criteria", "").strip()
    criteria_status = source.get("criteria_status", "").strip()
    legislation = source.get("legislation_base", "").strip()
    regulation = source.get("regulation", "").strip()
    citation = "[1]"

    answer = [f"{program_name} {citation}."]
    if current_name and current_name.casefold() != program_name.casefold():
        answer.append(f"Nome atual indicado na base: {current_name}.")
    if summary:
        answer.append(summary)
    if benefit_type:
        answer.append(f"Tipo de benefício informado: {benefit_type}.")
    if audience:
        answer.append(f"Público informado: {audience}")
    else:
        answer.append("A base não especifica o público-alvo.")
    if criteria:
        answer.append(f"Critérios descritos na base: {criteria}")
    else:
        answer.append("A base não especifica os critérios de elegibilidade.")
    if criteria_status and "parcial" in criteria_status.casefold():
        answer.append("A informação sobre os critérios é parcial; confirme os detalhes na fonte oficial.")
    if legislation:
        answer.append(f"Legislação base informada: {legislation}.")
    if regulation:
        answer.append(f"Regulamentação informada: {regulation}.")
    if source.get("recent_update", "").strip():
        answer.append(f"Atualização normativa registrada: {source['recent_update'].strip()}.")
    if agency:
        answer.append(f"Órgão responsável informado na base: {agency}.")
    answer.append(
        "Esta orientação é informativa e não confirma elegibilidade; consulte a fonte oficial."
    )
    if len(context) > 1:
        related = ", ".join(
            f"{item.get('program_name') or 'Programa'} [{index}]"
            for index, item in enumerate(context[1:], start=2)
        )
        answer.append(f"Outros resultados relacionados: {related}.")
    return " ".join(answer)


class KnowledgeBase:
    def __init__(self, path: Path = VECTOR_DB_PATH, client: Any | None = None) -> None:
        if client is None:
            try:
                import chromadb
            except ImportError as exc:
                raise ModelUnavailableError(
                    "O banco vetorial não está instalado. Instale as dependências do back-end."
                ) from exc
            client = chromadb.PersistentClient(path=str(path))
        self._client = client
        self._collection = self._client.get_or_create_collection(
            name=COLLECTION_NAME,
            metadata={"hnsw:space": "cosine"},
        )

    def close(self) -> None:
        self._client.close()

    def replace(self, chunks: list[SourceChunk], embeddings: list[list[float]]) -> None:
        if len(chunks) != len(embeddings):
            raise ValueError("Cada trecho precisa ter um vetor correspondente.")
        existing_ids = self._collection.get(include=["metadatas"])["ids"]
        if existing_ids:
            self._collection.delete(ids=existing_ids)
        if not chunks:
            return
        self._collection.upsert(
            ids=[chunk.id for chunk in chunks],
            documents=[chunk.text for chunk in chunks],
            metadatas=[chunk.metadata for chunk in chunks],
            embeddings=embeddings,
        )

    def search(
        self,
        question: str,
        limit: int = 4,
        min_similarity: float | None = None,
    ) -> list[dict[str, Any]]:
        total_start = time.perf_counter()
        threshold = RAG_MIN_SIMILARITY if min_similarity is None else float(min_similarity)
        if not 0 <= threshold <= 1:
            raise ValueError("min_similarity precisa estar entre 0 e 1.")
        collection_count = self._collection.count()
        if not collection_count or limit <= 0:
            self._last_search_metrics = None
            return []
        expanded_question = expand_question(question)
        query_expanded = expanded_question != question
        embed_start = time.perf_counter()
        query_embeddings = embed_texts([expanded_question])
        embedding_ms = round((time.perf_counter() - embed_start) * 1000.0, 2)

        chroma_start = time.perf_counter()
        result = self._collection.query(
            query_embeddings=query_embeddings,
            n_results=min(collection_count, limit * 8),
            where={
                "$and": [
                    {"dataset_version": {"$eq": DATASET_VERSION}},
                    {"region": {"$eq": "DF"}},
                ]
            },
            include=["documents", "metadatas", "distances"],
        )
        chromadb_query_ms = round((time.perf_counter() - chroma_start) * 1000.0, 2)

        documents = result.get("documents") or [[]]
        metadatas = result.get("metadatas") or [[]]
        distances = result.get("distances") or [[]]
        raw_chunks_count = len(documents[0]) if documents else 0
        filtered_chunks_count = 0
        matches_by_program: dict[str, dict[str, Any]] = {}
        for text, metadata, distance in zip(documents[0], metadatas[0], distances[0]):
            if not isinstance(text, str) or not isinstance(metadata, dict):
                continue
            similarity = 1 - float(distance)
            if similarity < threshold:
                continue
            filtered_chunks_count += 1
            program_id = metadata.get("program_id") or metadata.get("title", text)
            matches_by_program.setdefault(
                program_id,
                {
                    "text": text,
                    "agency_id": metadata.get("agency_id", ""),
                    "title": metadata.get("title", ""),
                    "url": metadata.get("url", ""),
                    "legislation_url": metadata.get("legislation_url", ""),
                    "source_page": metadata.get("source_page", ""),
                    "source_date": metadata.get("source_date", ""),
                    "researched_at": metadata.get("researched_at", ""),
                    "criteria_status": metadata.get("criteria_status", ""),
                    "program_id": metadata.get("program_id", ""),
                    "program_name": metadata.get("program_name", ""),
                    "current_name": metadata.get("current_name", ""),
                    "summary": metadata.get("summary", ""),
                    "benefit_type": metadata.get("benefit_type", ""),
                    "audience": metadata.get("audience", ""),
                    "criteria": metadata.get("criteria", ""),
                    "legislation_base": metadata.get("legislation_base", ""),
                    "regulation": metadata.get("regulation", ""),
                    "recent_update": metadata.get("recent_update", ""),
                    "legislation_notes": metadata.get("legislation_notes", ""),
                    "curated_legal_criteria": metadata.get("curated_legal_criteria", ""),
                    "section": metadata.get("section", ""),
                    "source_kind": metadata.get("source_kind", ""),
                    "distance": float(distance),
                    "similarity": similarity,
                },
            )
        results = list(matches_by_program.values())[:limit]
        total_ms = round((time.perf_counter() - total_start) * 1000.0, 2)
        sims = [float(item["similarity"]) for item in results]
        rag_metric = {
            "node": _obs_get_current_node() or "knowledge_base",
            "engine": "ollama_bge_m3",
            "fallback_triggered": False,
            "fallback_reason": None,
            "query_expanded": query_expanded,
            "top_k": limit,
            "similarity_threshold": threshold,
            "total_ms": total_ms,
            "embedding_ms": embedding_ms,
            "chromadb_query_ms": chromadb_query_ms,
            "raw_chunks_count": raw_chunks_count,
            "filtered_chunks_count": filtered_chunks_count,
            "programs_returned_count": len(results),
            "similarity_min": round(min(sims), 4) if sims else None,
            "similarity_avg": round(sum(sims) / len(sims), 4) if sims else None,
            "similarity_max": round(max(sims), 4) if sims else None,
            "zero_hit": len(results) == 0,
        }
        self._last_search_metrics = rag_metric
        # Quando chamado diretamente fora do multiagente (ex.: /api/assistant ou /api/chat), emite evento RAG.
        if _obs_get_metrics_collector() is None:
            _obs_log_event(
                "performance",
                "rag_retrieval",
                component="Dados-RAG.RAG.rag",
                **rag_metric,
            )
        return results
