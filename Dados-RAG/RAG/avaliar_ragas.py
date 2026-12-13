"""Avalia o RAG determinístico com métricas RAGAS e um juiz local do Ollama."""

import argparse
import asyncio
import csv
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import json
import math
import os
from pathlib import Path
import sys
from typing import Any
from urllib.parse import urlsplit


PROJECT_ROOT = Path(__file__).resolve().parents[2]
EVALUATION_DIR = Path(__file__).resolve().parent / "avaliacao"
sys.path.insert(0, str(PROJECT_ROOT / "Dados-RAG"))

from RAG import rag  # noqa: E402
from RAG.rag import KnowledgeBase, ModelUnavailableError, compose_answer  # noqa: E402


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    try:
        rows = [
            json.loads(line)
            for line in path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"Não foi possível ler {path}: {exc}") from exc
    ids = set()
    for row in rows:
        if not isinstance(row, dict) or not {"id", "user_input", "escopo"} <= row.keys():
            raise ValueError(f"Caso inválido em {path}; esperados id, user_input e escopo.")
        if not isinstance(row["id"], str) or not row["id"].strip() or row["id"] in ids:
            raise ValueError(f"Identificador ausente ou repetido em {path}: {row['id']!r}")
        if not isinstance(row["user_input"], str) or not row["user_input"].strip():
            raise ValueError(f"Pergunta inválida no caso {row['id']}.")
        if not isinstance(row["escopo"], bool):
            raise ValueError(f"Pergunta ou campo escopo inválido no caso {row['id']}.")
        if "response" in row or "retrieved_contexts" in row:
            if not isinstance(row.get("response"), str) or not row["response"].strip():
                raise ValueError(f"Resposta inválida no caso {row['id']}.")
            if not isinstance(row.get("retrieved_contexts"), list) or any(
                not isinstance(context, str) for context in row["retrieved_contexts"]
            ):
                raise ValueError(f"Contextos recuperados inválidos no caso {row['id']}.")
        if "faithfulness_contexts" in row and (
            not isinstance(row["faithfulness_contexts"], list)
            or any(not isinstance(context, str) for context in row["faithfulness_contexts"])
        ):
            raise ValueError(f"Evidências da resposta inválidas no caso {row['id']}.")
        ids.add(row["id"])
    if not rows:
        raise ValueError(f"Nenhum caso encontrado em {path}.")
    return rows


def format_contexts(context: list[dict[str, Any]]) -> list[str]:
    return [
        "\n".join(
            f"{label}: {item.get(field) or 'não informado'}"
            for label, field in (
                ("Programa", "program_name"),
                ("Nome atual", "current_name"),
                ("Órgão responsável", "agency_id"),
                ("Resumo", "summary"),
                ("Tipo de benefício", "benefit_type"),
                ("Público-alvo", "audience"),
                ("Critérios", "criteria"),
                ("Status dos critérios", "criteria_status"),
                ("Legislação base", "legislation_base"),
                ("Regulamentação", "regulation"),
                ("Atualização normativa", "recent_update"),
                ("Fonte", "title"),
                ("URL", "url"),
                ("Trecho recuperado", "text"),
            )
        )
        for item in context
    ]


def metric_inputs(
    name: str,
    user_input: str,
    response: str,
    retrieved_contexts: list[str],
    reference: str | None = None,
    *,
    faithfulness_contexts: list[str] | None = None,
) -> dict[str, Any]:
    if name == "faithfulness" and faithfulness_contexts is not None:
        retrieved_contexts = faithfulness_contexts
    inputs: dict[str, Any] = {
        "user_input": user_input,
        "retrieved_contexts": retrieved_contexts,
    }
    if name in {"faithfulness", "context_utilization"}:
        inputs["response"] = response
    if name in {"context_precision", "context_recall"} and reference is not None:
        inputs["reference"] = reference
    return inputs


def expected_program_rank(expected_program: str, program_names: list[str]) -> int | None:
    if not expected_program:
        return None
    return next(
        (
            index
            for index, name in enumerate(program_names, start=1)
            if expected_program.casefold() in name.casefold()
        ),
        None,
    )


def scope_retrieval_metrics(in_scope: bool, has_context: bool) -> dict[str, bool | None]:
    retrieval_abstained = not has_context
    return {
        "abstencao_correta": retrieval_abstained if not in_scope else None,
        "resposta_com_contexto_em_escopo": has_context if in_scope else None,
        "decisao_escopo_correta": retrieval_abstained == (not in_scope),
    }


def collect(args: argparse.Namespace) -> None:
    cases = read_jsonl(args.casos)
    if args.fora_do_escopo:
        cases = [case for case in cases if not case["escopo"]]
    if args.limite:
        cases = cases[: args.limite]
    if not cases:
        raise ValueError("Não há casos para coletar com os filtros informados.")
    samples_path: Path = args.amostras
    samples_path.parent.mkdir(parents=True, exist_ok=True)
    knowledge_base = KnowledgeBase()
    try:
        with samples_path.open("w", encoding="utf-8") as output:
            for case in cases:
                print(f"Executando RAG: {case['id']}...", flush=True)
                context = knowledge_base.search(case["user_input"])
                response = compose_answer(context)
                expected_program = case.get("programa_esperado", "")
                program_names = [item.get("program_name", "") for item in context]
                rank = expected_program_rank(expected_program, program_names)
                sample = dict(
                    case,
                    response=response,
                    retrieved_contexts=format_contexts(context),
                    programas=program_names,
                    rank_programa_esperado=rank if case["escopo"] else None,
                    modelo_gerador="deterministico (sem LLM)",
                    coletado_em=datetime.now(timezone.utc).isoformat(),
                    acerto_top_1=(
                        rank == 1 if case["escopo"] and expected_program else None
                    ),
                    acerto_top_k=(
                        rank is not None if case["escopo"] and expected_program else None
                    ),
                    **scope_retrieval_metrics(case["escopo"], bool(context)),
                )
                output.write(json.dumps(sample, ensure_ascii=False, allow_nan=False) + "\n")
                output.flush()
    finally:
        knowledge_base.close()
    print(f"Amostras salvas em {samples_path}")


class JudgeRequestSchedule:
    """Respeita o intervalo e o cooldown do provedor entre chamadas do juiz."""

    def __init__(self, interval: float) -> None:
        self.interval = interval
        self.next_request_at = 0.0
        self.http_errors: dict[int, int] = {}

    async def before_request(self, _request) -> None:
        loop = asyncio.get_running_loop()
        now = loop.time()
        wait = max(0.0, self.next_request_at - now)
        self.next_request_at = now + wait + self.interval
        if wait:
            await asyncio.sleep(wait)

    async def after_response(self, response) -> None:
        if response.is_error:
            self.http_errors[response.status_code] = self.http_errors.get(response.status_code, 0) + 1
            print(f"  Juiz retornou HTTP {response.status_code}.", flush=True)
        if response.status_code != 429:
            return
        provided_delay = response.headers.get("Retry-After", "")
        try:
            delay = float(provided_delay)
        except ValueError:
            try:
                retry_at = parsedate_to_datetime(provided_delay)
                delay = (retry_at - datetime.now(timezone.utc)).total_seconds()
            except (TypeError, ValueError, OverflowError):
                delay = 60.0
        if not math.isfinite(delay):
            delay = 60.0
        cooldown = max(self.interval, delay)
        self.next_request_at = max(
            self.next_request_at, asyncio.get_running_loop().time() + cooldown,
        )


async def evaluate(args: argparse.Namespace) -> None:
    try:
        import httpx
        from instructor import Mode
        from openai import AsyncOpenAI
        from pydantic import BaseModel
        from ragas import SingleTurnSample
        from ragas.cache import CacheInterface
        from ragas.llms import llm_factory
        from ragas.metrics.collections import (
            ContextPrecision,
            ContextRecall,
            ContextUtilization,
            Faithfulness,
        )
    except ImportError as exc:
        raise RuntimeError(
            "Dependências de avaliação ausentes ou incompatíveis. "
            "Instale Dados-RAG/RAG/requirements-avaliacao.txt."
        ) from exc

    samples = read_jsonl(args.amostras)
    args.saida.mkdir(parents=True, exist_ok=True)
    metric_names = [
        "faithfulness",
        "context_recall",
        "context_precision",
        "context_utilization",
    ]
    results: list[dict[str, Any]] = []
    base_url = os.getenv("RAGAS_BASE_URL") or f"{rag.OLLAMA_URL}/v1"
    gemini = urlsplit(base_url).hostname == "generativelanguage.googleapis.com"
    local = not os.getenv("RAGAS_BASE_URL") and not os.getenv("RAGAS_API_KEY")
    schedule = JudgeRequestSchedule(interval=7.0 if gemini else 0.0)
    progress_path = getattr(args, "progresso", None)

    class EvaluationCache(CacheInterface):
        """Mantém em memória apenas as respostas estruturadas desta avaliação."""

        def __init__(self):
            self.responses = {}

        def get(self, key):
            return self.responses[key]

        def set(self, key, value):
            self.responses[key] = value

        def has_key(self, key):
            return key in self.responses

    def checkpoint(status="running"):
        if not progress_path:
            return

        def scores(matched):
            aggregation = {}
            for name in metric_names:
                values = [row[name] for row in matched if row[name] is not None]
                aggregation[name] = {
                    "mean": sum(values) / len(values) if values else None,
                    "evaluated": len(values),
                    "errors": sum(name in row["erros"] for row in matched),
                }
            return aggregation

        snapshot = {
            "status": status, "judge": args.juiz, "samples_available": len(results),
            "samples_expected": len(samples), "metrics": scores(results),
            "http_errors": schedule.http_errors,
            "by_pattern": {
                pattern: scores([row for row in results if row["id"].endswith("-" + pattern)])
                for pattern in ("auto", "padrao", "rewoo", "reflexion")
            },
        }
        temporary = progress_path.with_suffix(".tmp")
        temporary.write_text(json.dumps(snapshot, ensure_ascii=False, indent=2), encoding="utf-8")
        temporary.replace(progress_path)

    checkpoint()
    async with AsyncOpenAI(
        api_key=os.getenv("RAGAS_API_KEY") or "ollama-local",
        base_url=base_url,
        http_client=httpx.AsyncClient(event_hooks={
            "request": [schedule.before_request],
            "response": [schedule.after_response],
        }),
        # O juiz local roda em CPU e pode demorar mais para gerar o JSON de fidelidade.
        timeout=httpx.Timeout(45, read=240 if local else 45),
        max_retries=1 if gemini else 0,
    ) as client:
        judge = llm_factory(
            args.juiz,
            client=client,
            temperature=0,
            max_tokens=args.max_tokens,
            mode=Mode.JSON_SCHEMA if local else None,
            cache=EvaluationCache() if progress_path else None,
        )

        class JudgeProbe(BaseModel):
            ready: bool

        try:
            async with asyncio.timeout(120):
                probe = await judge.agenerate("Responda com o campo ready igual a true.", JudgeProbe)
                if not probe.ready:
                    raise ValueError("Resposta inesperada do juiz.")
        except Exception as exc:
            checkpoint(status="judge_unavailable")
            raise RuntimeError(f"Juiz indisponível ou incompatível com saída estruturada ({type(exc).__name__}).") from None

        metrics = {
            "faithfulness": Faithfulness(llm=judge),
            "context_recall": ContextRecall(llm=judge),
            "context_precision": ContextPrecision(llm=judge),
            "context_utilization": ContextUtilization(llm=judge),
        }
        for sample in samples:
            row = dict(sample, modelo_juiz=args.juiz, erros={}, max_tokens_por_metrica={})
            row.update({name: None for name in metric_names})
            results.append(row)
        checkpoint()
        # Priorize fidelidade, recall e precisão antes da métrica complementar de uso.
        for name, metric in metrics.items():
            for sample, row in zip(samples, results, strict=True):
                if not sample["escopo"]:
                    continue
                if name in {"context_precision", "context_recall"} and not (
                    sample.get("reference") or ""
                ).strip():
                    continue
                print(f"Avaliando {sample['id']} ({name})...", flush=True)
                inputs = metric_inputs(
                    name,
                    sample["user_input"],
                    sample["response"],
                    sample.get("retrieved_contexts", []),
                    sample.get("reference"),
                    faithfulness_contexts=sample.get("faithfulness_contexts"),
                )
                try:
                    row["max_tokens_por_metrica"][name] = args.max_tokens
                    sample_obj = SingleTurnSample(
                        user_input=inputs.get("user_input", ""),
                        response=inputs.get("response", ""),
                        retrieved_contexts=inputs.get("retrieved_contexts", []),
                        reference=inputs.get("reference", ""),
                    )

                    # Precisão e uso podem fazer uma chamada por documento. O
                    # limite da métrica precisa acomodar essas chamadas em série.
                    metric_timeout = 150 if gemini else 75
                    if local:
                        metric_timeout = 360
                        if name in {"context_precision", "context_utilization"}:
                            metric_timeout = max(metric_timeout, 30 * len(sample_obj.retrieved_contexts))
                    async with asyncio.timeout(metric_timeout):
                        if hasattr(metric, "single_turn_ascore"):
                            result_metric = await metric.single_turn_ascore(sample_obj)
                        elif hasattr(metric, "ascore"):
                            result_metric = await metric.ascore(**inputs)
                        else:
                            raise AttributeError("Método de avaliação não encontrado.")
                    score = float(result_metric.value if hasattr(result_metric, "value") else result_metric)

                except Exception as exc:
                    detail = type(exc).__name__ if os.getenv("RAGAS_REDACT_ERRORS") == "1" else str(exc)
                    row["erros"][name] = detail
                    print(f"  {name}: FALHOU ({detail})", flush=True)
                else:
                    if not math.isfinite(score):
                        row["erros"][name] = "A métrica retornou uma nota não finita."
                        print(f"  {name}: FALHOU (nota não finita)", flush=True)
                    else:
                        row[name] = score
                        print(f"  {name}: {score:.4f}", flush=True)
                checkpoint()

    write_jsonl(args.saida / "resultados.jsonl", results)
    summary = {"modelo_juiz": args.juiz, "amostras": len(results), "metricas": {}}
    for name in metric_names:
        scores = [row[name] for row in results if row[name] is not None]
        summary["metricas"][name] = {
            "media": sum(scores) / len(scores) if scores else None,
            "avaliadas": len(scores),
            "falhas": sum(name in row["erros"] for row in results),
        }
    for field in (
        "acerto_top_1",
        "acerto_top_k",
        "resposta_com_contexto_em_escopo",
        "abstencao_correta",
        "decisao_escopo_correta",
    ):
        values = [row[field] for row in results if row.get(field) is not None]
        summary[field] = {
            "taxa": sum(values) / len(values) if values else None,
            "casos": len(values),
        }
    (args.saida / "resumo.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    fields = [
        "id",
        "user_input",
        "escopo",
        *metric_names,
        "rank_programa_esperado",
        "acerto_top_1",
        "acerto_top_k",
        "resposta_com_contexto_em_escopo",
        "abstencao_correta",
        "decisao_escopo_correta",
        "erros",
    ]
    with (args.saida / "metricas.csv").open("w", encoding="utf-8", newline="") as output:
        writer = csv.DictWriter(
            output,
            fieldnames=fields,
            extrasaction="ignore",
            lineterminator="\n",
        )
        writer.writeheader()
        writer.writerows(results)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    checkpoint(status="metrics_failed" if any(row["erros"] for row in results) else "finished")
    if any(row["erros"] for row in results):
        raise RuntimeError(f"Há métricas com falha. Consulte {args.saida / 'resultados.jsonl'}.")


def write_jsonl(path: Path, rows: list[dict[str, Any]]) -> None:
    with path.open("w", encoding="utf-8") as output:
        for row in rows:
            output.write(json.dumps(row, ensure_ascii=False, allow_nan=False) + "\n")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("etapa", choices=["coletar", "avaliar", "todos"], nargs="?", default="todos")
    parser.add_argument("--casos", type=Path, default=EVALUATION_DIR / "casos.jsonl")
    parser.add_argument("--amostras", type=Path, default=EVALUATION_DIR / "amostras.jsonl")
    parser.add_argument("--saida", type=Path, default=EVALUATION_DIR / "resultados")
    parser.add_argument("--progresso", type=Path, help="JSON com contagens e notas parciais da avaliação")
    parser.add_argument(
        "--juiz",
        default=rag.OLLAMA_EVALUATION_MODEL,
        help="Modelo local do Ollama usado como juiz RAGAS",
    )
    parser.add_argument("--limite", type=int, help="Executa apenas os primeiros N casos")
    parser.add_argument(
        "--fora-do-escopo",
        action="store_true",
        help="Coleta somente os casos de teste fora do escopo",
    )
    parser.add_argument("--max-tokens", type=int, default=4096)
    args = parser.parse_args()
    if args.limite is not None and args.limite < 1:
        parser.error("--limite deve ser positivo.")
    if args.max_tokens < 1:
        parser.error("--max-tokens deve ser positivo.")
    try:
        if args.etapa in {"coletar", "todos"}:
            collect(args)
        if args.etapa in {"avaliar", "todos"}:
            asyncio.run(evaluate(args))
    except (OSError, ValueError, RuntimeError, ModelUnavailableError) as exc:
        parser.exit(1, f"Erro: {exc}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
