"""Testes unitários e de integração offline do subsistema de observabilidade (LGPD / RNF05)."""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient
import httpx

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT / "Back-end") not in sys.path:
    sys.path.insert(0, str(ROOT / "Back-end"))
if str(ROOT / "Dados-RAG") not in sys.path:
    sys.path.insert(0, str(ROOT / "Dados-RAG"))

import main as backend_main
import multiagent_service as service
from observabilidade import (
    anonimizar_ip,
    configure_logging,
    extrair_campos_validacao_seguros,
    filtrar_registro_por_allowlist,
    log_event,
    reset_logging,
    sanitizar_mensagem_erro,
    sanitizar_texto,
    sanitizar_url_host,
    validar_request_id,
)
from observabilidade.metrics_aggregator import aggregate_logs, percentile
from observabilidade.report import generate_report
from RAG import rag as dados_rag
from sistema_multiagente import agents, config, graph, llm_providers, rag as ma_rag
from sistema_multiagente.schemas import (
    AnaliseElegibilidade,
    AvaliacaoCriticaReflexion,
    AvaliacaoPrograma,
    PassoPlanoReWOO,
    PerfilSocioeconomico,
    PlanoReWOO,
    ValidacaoEscopo,
)


def _read_jsonl(path: Path) -> list[dict]:
    if not path.is_file():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


class PrivacyAndLgpdTests(unittest.TestCase):
    def test_sanitizacao_remove_segredos_cpf_email_e_credenciais_url(self) -> None:
        bruto = (
            "Erro POST https://admin:supersegredo@api.exemplo.com/v1?api_key=AIzaSyABCDEF1234567890123456 "
            "Authorization: Bearer sk-secret-token-1234567890123456 x-goog-api-key: chave123456 "
            "CPF 123.456.789-00 email maria.silva@exemplo.com.br"
        )
        limpo = sanitizar_texto(bruto, limite=600)
        for sensivel in (
            "supersegredo",
            "AIzaSyABCDEF",
            "sk-secret-token",
            "chave123456",
            "123.456.789-00",
            "maria.silva@exemplo.com.br",
        ):
            self.assertNotIn(sensivel, limpo)
        self.assertIn("[REDACTED_CPF]", limpo)
        self.assertIn("[REDACTED_EMAIL]", limpo)
        self.assertIn("[REDACTED", limpo)
        self.assertEqual(sanitizar_url_host("https://user:pass@ollama.local:11434/api/chat?k=1"), "ollama.local:11434")

    def test_allowlist_descarta_campos_proibidos_com_pii(self) -> None:
        registro = {
            "timestamp": "2026-12-02T12:00:00.000Z",
            "level": "INFO",
            "channel": "audit",
            "event": "guardrail_decision",
            "service": "guia-backend",
            "source": "http",
            "request_id": "req12345678",
            "component": "sistema_multiagente.agents",
            "in_scope": True,
            "support_category": "autoexterminio",
            # Campos proibidos que devem ser descartados
            "mensagem_usuario": "Texto sensível do cidadão",
            "question": "Meu CPF é 123.456.789-00",
            "perfil_extraido": {"renda": "sem renda"},
            "motivo_rejeicao": "Texto livre do LLM",
            "resposta_final": "Resposta completa",
        }
        filtrado = filtrar_registro_por_allowlist("audit", registro)
        self.assertTrue(filtrado["in_scope"])
        self.assertEqual(filtrado["support_category"], "autoexterminio")
        for proibido in ("mensagem_usuario", "question", "perfil_extraido", "motivo_rejeicao", "resposta_final"):
            self.assertNotIn(proibido, filtrado)

    def test_validacao_request_id_ip_e_pydantic_sem_input(self) -> None:
        self.assertEqual(validar_request_id("req_abc-123456"), "req_abc-123456")
        self.assertIsNone(validar_request_id("curto"))
        self.assertIsNone(validar_request_id("invalido com espaco e CPF 123.456.789-00"))

        self.assertIsNone(anonimizar_ip("192.168.0.10", mode="omit"))
        hashed = anonimizar_ip("192.168.0.10", mode="hash_daily")
        self.assertIsNotNone(hashed)
        self.assertNotIn("192.168.0.10", hashed)
        self.assertEqual(len(hashed), 16)

        erros_pydantic = [
            {"loc": ("body", "question"), "type": "string_too_long", "input": "relato secreto CPF 123.456.789-00"}
        ]
        campos = extrair_campos_validacao_seguros(erros_pydantic)
        self.assertEqual(campos, [{"loc": "body.question", "type": "string_too_long"}])
        self.assertNotIn("relato secreto", json.dumps(campos))


class HttpAndPipelineObservabilityTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.log_dir = Path(self.tmp.name)
        config.resetar_circuit_breaker()
        configure_logging(
            service="guia-backend",
            log_dir=self.log_dir,
            file_enabled=True,
            stdout_enabled=False,
            level="INFO",
            force=True,
        )
        self.client = TestClient(backend_main.app)
        self.docs = [
            "=== DOCUMENTO 1 (similaridade: 0.86) ===\n"
            "Programa oficial: Bolsa Família\n"
            "Órgão responsável: MDS\n"
            "Documento oficial de teste."
        ]
        self.profile = PerfilSocioeconomico(resumo_situacao="Família com baixa renda.")
        self.analysis = AnaliseElegibilidade(
            resumo_parecer="Confirmar no CRAS.",
            programas_avaliados=[
                AvaliacaoPrograma(
                    nome_programa="Bolsa Família",
                    orgao_responsavel="MDS",
                    status_elegibilidade="potencialmente_elegivel",
                    base_legal="Lei nº 14.601/2023",
                    observacoes_documentais="Verificar no CRAS.",
                )
            ],
        )

    def tearDown(self) -> None:
        self.client.close()
        reset_logging()
        config.resetar_circuit_breaker()
        self.tmp.cleanup()

    def _all_logs_text(self) -> str:
        return "\n".join(
            p.read_text(encoding="utf-8")
            for p in sorted(self.log_dir.glob("*.jsonl"))
            if p.is_file()
        )

    def test_http_access_healthcheck_skip_and_validation_error_zero_pii(self) -> None:
        # 1. Healthcheck 200 omitido por padrão
        resp_health = self.client.get("/api/health")
        self.assertEqual(resp_health.status_code, 200)
        self.assertIn("x-request-id", resp_health.headers)
        self.assertEqual(_read_jsonl(self.log_dir / "access.jsonl"), [])

        # 2. Query values não entram no access log (apenas nomes em query_keys)
        resp_ben = self.client.get(
            "/api/benefits?agency_id=MDS",
            headers={"X-Request-ID": "trace-custom-0001"},
        )
        self.assertEqual(resp_ben.status_code, 200)
        self.assertEqual(resp_ben.headers["x-request-id"], "trace-custom-0001")
        access = _read_jsonl(self.log_dir / "access.jsonl")
        self.assertEqual(len(access), 1)
        self.assertEqual(access[0]["request_id"], "trace-custom-0001")
        self.assertEqual(access[0]["route_template"], "/api/benefits")
        self.assertEqual(access[0]["query_keys"], ["agency_id"])
        self.assertIsNone(access[0]["client_hash"])
        self.assertNotIn("MDS", json.dumps(access[0]))

        # 3. ValidationError (422) não vaza texto/CPF do cidadão em nenhum arquivo de log
        relato_proibido = "CPF 123.456.789-00 relato-ultra-confidencial-cidadao " + ("x" * 2050)
        resp_422 = self.client.post("/api/orientar", json={"question": relato_proibido})
        self.assertEqual(resp_422.status_code, 422)
        erros = _read_jsonl(self.log_dir / "error.jsonl")
        self.assertTrue(any(e["event"] == "validation_error" for e in erros))
        tudo = self._all_logs_text()
        self.assertNotIn("relato-ultra-confidencial-cidadao", tudo)
        self.assertNotIn("123.456.789-00", tudo)

    def test_correlacao_ponta_a_ponta_nos_tres_padroes_sem_vazar_relato(self) -> None:
        relato_sensivel = "Sou Maria da Silva, CPF 123.456.789-00, desempregada com 3 filhos pequenos"
        for padrao in ("padrao", "rewoo", "reflexion"):
            validacao = ValidacaoEscopo(
                eh_valido=True,
                motivo=f"Motivo citando {relato_sensivel}",
                padrao_execucao=padrao,
                justificativa_padrao=f"Justificativa citando {relato_sensivel}",
            )

            def _structured(agent, schema, *args):
                mapping = {
                    "guardrail": validacao,
                    "extrator_perfil": self.profile,
                    "analista_elegibilidade": self.analysis,
                    "rewoo_planner": PlanoReWOO(
                        perfil=self.profile,
                        passos=[
                            PassoPlanoReWOO(
                                id_evidencia="#E1",
                                foco_necessidade="Renda",
                                query_busca="Bolsa Família",
                            ),
                            PassoPlanoReWOO(
                                id_evidencia="#E2",
                                foco_necessidade="Energia",
                                query_busca="Tarifa Social",
                            ),
                        ],
                    ),
                    "rewoo_solver": self.analysis,
                    "reflexion_critico": AvaliacaoCriticaReflexion(aprovado=True),
                }
                return mapping[agent], "modelo-simulado"

            def _text(agent, *args):
                return (
                    "**Bolsa Família**\n\n**Próximos passos práticos**\n1. Procure o CRAS.",
                    "modelo-simulado",
                )

            req_id = f"trace-{padrao}-0001"
            with (
                patch.object(agents, "invocar_estruturado", side_effect=_structured),
                patch.object(agents, "invocar_texto", side_effect=_text),
                patch.object(
                    agents,
                    "recuperar_documentos_com_perfil",
                    return_value={"query_busca": "Renda", "documentos": self.docs},
                ),
                patch.object(
                    agents,
                    "executar_buscas_rewoo",
                    return_value={
                        "query_busca": "Renda",
                        "documentos": self.docs,
                        "evidencias_rewoo": {"#E1": self.docs, "#E2": self.docs},
                    },
                ),
                patch.object(backend_main, "execute_pipeline", side_effect=graph.executar_fluxo),
            ):
                resp = self.client.post(
                    "/api/orientar",
                    json={"question": relato_sensivel},
                    headers={"X-Request-ID": req_id},
                )
            self.assertEqual(resp.status_code, 200)
            self.assertEqual(resp.headers["x-request-id"], req_id)

        perf = _read_jsonl(self.log_dir / "performance.jsonl")
        execs = [p for p in perf if p["event"] == "pipeline_execution"]
        self.assertEqual(len(execs), 3)
        by_req = {e["request_id"]: e for e in execs}

        self.assertEqual(by_req["trace-padrao-0001"]["execution_pattern"], "padrao")
        self.assertEqual(by_req["trace-rewoo-0001"]["rewoo_steps_count"], 2)
        self.assertEqual(by_req["trace-reflexion-0001"]["execution_pattern"], "reflexion")
        self.assertTrue(
            any(n["node"] == "reflexion_critico" for n in by_req["trace-reflexion-0001"]["nodes"])
        )

        audit = _read_jsonl(self.log_dir / "audit.jsonl")
        guardrail_reqs = {a["request_id"] for a in audit if a["event"] == "guardrail_decision"}
        self.assertTrue({"trace-padrao-0001", "trace-rewoo-0001", "trace-reflexion-0001"}.issubset(guardrail_reqs))

        # Verificação estrita LGPD: nenhum dado sensível presente nos JSONL
        tudo = self._all_logs_text()
        self.assertNotIn("Maria da Silva", tudo)
        self.assertNotIn("123.456.789-00", tudo)
        self.assertNotIn("desempregada com 3 filhos", tudo)

    def test_falha_de_disco_no_handler_nao_derruba_api(self) -> None:
        access_logger = logging.getLogger("guia_social.access")
        file_handlers = [h for h in access_logger.handlers if hasattr(h, "baseFilename")]
        self.assertTrue(file_handlers)
        with patch.object(
            logging.handlers.RotatingFileHandler,
            "emit",
            side_effect=OSError("No space left on device"),
        ):
            resp = self.client.get("/api/benefits")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(len(resp.json()), 42)

    def test_outbound_tokens_retry_e_circuit_breaker_sao_registrados(self) -> None:
        tentativas = []
        esperas = []

        def _fake_ollama_post(self_client, url, json=None, **kwargs):
            tentativas.append(url)
            resp = MagicMock()
            resp.status_code = 200
            resp.raise_for_status.return_value = None
            resp.json.return_value = {
                "message": {"content": "Resposta via Ollama local."},
                "prompt_eval_count": 320,
                "eval_count": 95,
            }
            return resp

        class _FailOnceGemini:
            def __init__(self) -> None:
                self.count = 0

            def invoke(self, _msgs):
                self.count += 1
                if self.count == 1:
                    raise RuntimeError("503 UNAVAILABLE high demand")
                return MagicMock(
                    text="Recuperado Gemini.",
                    content="Recuperado Gemini.",
                    usage_metadata={"input_tokens": 150, "output_tokens": 45, "total_tokens": 195},
                )

        stub = _FailOnceGemini()
        with (
            patch.dict(os.environ, {"GOOGLE_API_KEY": "chave-teste", "LLM_MAX_TENTATIVAS": "2", "LLM_FALLBACK_ORDER": ""}),
            patch.object(config, "_dormir", side_effect=esperas.append),
            patch.object(config, "obter_llm", return_value=stub),
        ):
            texto, modelo = config.invocar_texto("comunicador", "sys", "usr")

        self.assertEqual(texto, "Recuperado Gemini.")
        self.assertEqual(modelo, "gemini-3.5-flash-lite")

        # Também testa Ollama outbound com prompt_eval_count / eval_count
        config.resetar_circuit_breaker()
        with (
            patch.dict(os.environ, {"GOOGLE_API_KEY": "", "LLM_FALLBACK_ORDER": "ollama", "OLLAMA_LLM_MODEL": "qwen2.5:7b"}),
            patch.object(httpx.Client, "post", new=_fake_ollama_post),
        ):
            texto_ol, modelo_ol = config.invocar_texto("comunicador", "sys", "usr")
        self.assertEqual(texto_ol, "Resposta via Ollama local.")
        self.assertEqual(modelo_ol, "ollama/qwen2.5:7b")

        access_out = [r for r in _read_jsonl(self.log_dir / "access.jsonl") if r.get("direction") == "outbound"]
        self.assertEqual(len(access_out), 3)  # 1 falha Gemini + 1 sucesso Gemini + 1 sucesso Ollama
        self.assertFalse(access_out[0]["success"])
        self.assertEqual(access_out[0]["error_category"], "transitorio")
        self.assertTrue(access_out[1]["success"])
        self.assertEqual(access_out[1]["total_tokens"], 195)
        self.assertEqual(access_out[1]["token_source"], "gemini_usage_metadata")
        self.assertEqual(access_out[2]["provider"], "ollama")
        self.assertEqual(access_out[2]["input_tokens"], 320)
        self.assertEqual(access_out[2]["output_tokens"], 95)
        self.assertEqual(access_out[2]["token_source"], "ollama_eval_count")

        app_events = _read_jsonl(self.log_dir / "application.jsonl")
        self.assertTrue(any(e["event"] == "llm_retry_scheduled" for e in app_events))

        # Circuit breaker transitions: open_cooldown -> half_open -> closed
        relogio = [100.0]
        with patch.object(config, "_relogio", side_effect=lambda: relogio[0]):
            config._CIRCUIT_BREAKER.registrar_falha("gemini-3.1-flash-lite", config.ERRO_TRANSITORIO, provedor="gemini", cooldown_base=10.0)
            relogio[0] = 115.0
            self.assertTrue(config._CIRCUIT_BREAKER.esta_disponivel("gemini-3.1-flash-lite", provedor="gemini"))
            config._CIRCUIT_BREAKER.registrar_sucesso("gemini-3.1-flash-lite", provedor="gemini")

        cb_states = [
            e["to_state"]
            for e in _read_jsonl(self.log_dir / "application.jsonl")
            if e["event"] == "circuit_breaker_transition"
        ]
        self.assertIn("open_cooldown", cb_states)
        self.assertIn("half_open", cb_states)
        self.assertIn("closed", cb_states)

    def test_rag_fallback_e_ollama_embed_emitem_metricas_sem_pii(self) -> None:
        # 1. Falha no Ollama /api/embed emite outbound access + error
        with patch.object(dados_rag, "urlopen", side_effect=OSError("Connection refused")):
            with self.assertRaises(dados_rag.ModelUnavailableError):
                dados_rag.embed_texts(["consulta privada CPF 123.456.789-00"])

        access_out = [r for r in _read_jsonl(self.log_dir / "access.jsonl") if r.get("api_kind") == "embedding"]
        self.assertEqual(len(access_out), 1)
        self.assertEqual(access_out[0]["provider"], "ollama_embed")
        self.assertFalse(access_out[0]["success"])
        self.assertEqual(access_out[0]["batch_size"], 1)

        # 2. Fallback em sistema_multiagente/rag.py registra motor chromadb_local_fallback + razão
        fake_col = MagicMock()
        fake_col.count.return_value = 2
        fake_col.query.return_value = {
            "documents": [["Ficha Bolsa Família"]],
            "metadatas": [[{"program_id": "bolsa-familia", "program_name": "Bolsa Família"}]],
            "distances": [[0.22]],
        }
        with (
            patch.object(ma_rag, "VECTOR_DB_PATH", Path(self.tmp.name) / "inexistente"),
            patch.object(ma_rag, "_abrir_colecao_local", return_value=fake_col),
        ):
            resultados = ma_rag._buscar_trechos_brutos("preciso de ajuda com baixa renda")

        self.assertEqual(len(resultados), 1)
        perf_rag = [r for r in _read_jsonl(self.log_dir / "performance.jsonl") if r["event"] == "rag_retrieval"]
        self.assertEqual(len(perf_rag), 1)
        self.assertEqual(perf_rag[0]["engine"], "chromadb_local_fallback")
        self.assertTrue(perf_rag[0]["fallback_triggered"])
        self.assertEqual(perf_rag[0]["fallback_reason"], "index_missing")
        self.assertAlmostEqual(perf_rag[0]["similarity_max"], 0.78, places=2)
        self.assertFalse(perf_rag[0]["zero_hit"])
        self.assertIn("primary_attempt_ms", perf_rag[0])
        self.assertIn("fallback_init_ms", perf_rag[0])

        # 3. Quando o motor primário retorna vazio e cai em fallback, preserva embedding_ms real
        fake_kb = MagicMock()
        fake_kb.search.return_value = []
        fake_kb._last_search_metrics = {
            "query_expanded": False,
            "similarity_threshold": 0.45,
            "embedding_ms": 142.5,
            "chromadb_query_ms": 18.0,
            "raw_chunks_count": 0,
            "filtered_chunks_count": 0,
        }
        with (
            patch.object(ma_rag, "VECTOR_DB_PATH", Path(self.tmp.name)),
            patch.object(ma_rag, "_obter_knowledge_base", return_value=fake_kb),
            patch.object(ma_rag, "_abrir_colecao_local", return_value=fake_col),
        ):
            ma_rag._buscar_trechos_brutos("pergunta curta")

        perf_rag_all = [r for r in _read_jsonl(self.log_dir / "performance.jsonl") if r["event"] == "rag_retrieval"]
        self.assertEqual(len(perf_rag_all), 2)
        self.assertEqual(perf_rag_all[1]["fallback_reason"], "empty_primary_result")
        self.assertAlmostEqual(perf_rag_all[1]["embedding_ms"], 142.5, places=1)
        self.assertGreaterEqual(perf_rag_all[1]["primary_attempt_ms"], 0.0)
        self.assertGreaterEqual(perf_rag_all[1]["fallback_init_ms"], 0.0)

        self.assertNotIn("123.456.789-00", self._all_logs_text())

    def test_lock_busy_e_unexpected_error_registrados_no_multiagent_service(self) -> None:
        # Exercise the busy branch without changing the application's concurrency limit.
        with (
            patch.object(service, "configured", return_value=True),
            patch.object(service.lock, "acquire", return_value=False),
        ):
            with self.assertRaises(service.PipelineBusy):
                service.execute_pipeline("Pergunta teste")

        with (
            patch.object(service, "configured", return_value=True),
            patch.object(graph, "executar_fluxo", side_effect=RuntimeError("Falha com chave AIzaSy1234567890123456789012")),
        ):
            with self.assertRaises(service.PipelineUnavailable):
                service.execute_pipeline("Pergunta teste")

        erros = _read_jsonl(self.log_dir / "error.jsonl")
        self.assertTrue(any(e["event"] == "pipeline_unexpected_error" for e in erros))
        self.assertNotIn("AIzaSy1234567890", self._all_logs_text())

    def test_openai_compat_usage_fallback_e_segredo_nao_vaza(self) -> None:
        req = httpx.Request("POST", "https://api.exemplo.com/v1/chat/completions")
        resp_400 = httpx.Response(400, request=req, json={"error": "json_schema unsupported"})
        resp_200 = MagicMock()
        resp_200.status_code = 200
        resp_200.raise_for_status.return_value = None
        resp_200.json.return_value = {
            "choices": [
                {
                    "message": {
                        "content": json.dumps(
                            {
                                "eh_valido": True,
                                "motivo": "Dúvida válida.",
                                "padrao_execucao": "padrao",
                                "justificativa_padrao": "Direta.",
                            }
                        )
                    }
                }
            ],
            "usage": {"prompt_tokens": 210, "completion_tokens": 60, "total_tokens": 270},
        }
        chamadas = []

        def _fake_post(self_client, url, headers=None, json=None):
            chamadas.append(json)
            if len(chamadas) == 1:
                raise httpx.HTTPStatusError("400 Bad Request", request=req, response=resp_400)
            return resp_200

        segredo = "sk-segredo-openai-9999999999999999"
        with (
            patch.dict(
                os.environ,
                {
                    "GOOGLE_API_KEY": "",
                    "LLM_FALLBACK_ORDER": "openai_compat",
                    "LLM_FALLBACK_BASE_URL": "https://api.exemplo.com/v1",
                    "LLM_FALLBACK_API_KEY": segredo,
                    "LLM_FALLBACK_MODEL": "llama-3.3-70b",
                },
            ),
            patch.object(httpx.Client, "post", new=_fake_post),
        ):
            resultado, modelo = config.invocar_estruturado("guardrail", ValidacaoEscopo, "sys", "usr")

        self.assertIsInstance(resultado, ValidacaoEscopo)
        self.assertEqual(modelo, "openai_compat/llama-3.3-70b")
        out_events = [r for r in _read_jsonl(self.log_dir / "access.jsonl") if r.get("provider") == "openai_compat"]
        self.assertEqual(len(out_events), 1)
        self.assertTrue(out_events[0]["response_format_fallback"])
        self.assertEqual(out_events[0]["total_tokens"], 270)
        self.assertEqual(out_events[0]["token_source"], "openai_usage")
        self.assertEqual(out_events[0]["target_host"], "api.exemplo.com")
        self.assertNotIn(segredo, self._all_logs_text())

    def test_lifespan_e_lock_pos_timeout_e_rotacao_diaria(self) -> None:
        from observabilidade import correlation_scope, set_request_meta

        # Lifespan emite app_startup e app_shutdown sem expor chaves
        with TestClient(backend_main.app) as client_life:
            self.assertEqual(client_life.get("/api/health").status_code, 200)
        app_events = [e["event"] for e in _read_jsonl(self.log_dir / "application.jsonl")]
        self.assertIn("app_startup", app_events)
        self.assertIn("app_shutdown", app_events)

        # Liberação de lock pós-timeout preserva request_id
        def _exec_com_timeout(_q: str):
            set_request_meta(timed_out=True)
            return {"status_api": "sucesso", "resposta_final": "ok"}

        with correlation_scope(request_id="req-timeout-5040", source="http"):
            with (
                patch.object(service, "configured", return_value=True),
                patch.object(graph, "executar_fluxo", side_effect=_exec_com_timeout),
            ):
                service.execute_pipeline("Pergunta demorada")

        bg_releases = [
            e for e in _read_jsonl(self.log_dir / "application.jsonl")
            if e["event"] == "background_lock_released"
        ]
        self.assertEqual(len(bg_releases), 1)
        self.assertEqual(bg_releases[0]["request_id"], "req-timeout-5040")
        self.assertTrue(bg_releases[0]["post_timeout"])

        # Modo rotação diária e LOG_ENABLED=false
        with tempfile.TemporaryDirectory() as tmp_daily:
            cfg = configure_logging(
                log_dir=tmp_daily,
                file_enabled=True,
                stdout_enabled=False,
                rotation_mode="daily",
                retention_days=7,
                force=True,
            )
            self.assertEqual(cfg["rotation_mode"], "daily")
            log_event("application", "daily_test", component="test", status="ok")
            self.assertEqual(len(_read_jsonl(Path(tmp_daily) / "application.jsonl")), 1)
            with patch.dict(os.environ, {"LOG_ENABLED": "false"}):
                self.assertIsNone(log_event("application", "disabled_test", component="test"))


class MetricsAggregatorAndReportTests(unittest.TestCase):
    def test_percentil_e_relatorio_em_diretorio_vazio(self) -> None:
        self.assertIsNone(percentile([], 50))
        self.assertEqual(percentile([10.0, 20.0, 30.0, 40.0], 50), 25.0)
        self.assertEqual(percentile([10.0, 20.0, 30.0, 40.0], 95), 38.5)

        with tempfile.TemporaryDirectory() as tmp:
            res = generate_report(log_dir=tmp)
            html_path = Path(res["html_path"])
            json_path = Path(res["json_path"])
            self.assertTrue(html_path.is_file())
            self.assertTrue(json_path.is_file())
            html = html_path.read_text(encoding="utf-8")
            self.assertIn("GuIA Social — Observabilidade e Performance", html)
            self.assertIn("Sem execuções de pipeline registradas", html)
            self.assertNotIn("https://cdn", html)

    def test_agregacao_e_geracao_html_svg_com_dados_sinteticos_e_linha_corrompida(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            log_dir = Path(tmp)
            (log_dir / "performance.jsonl").write_text(
                "\n".join(
                    [
                        json.dumps(
                            {
                                "timestamp": "2026-12-02T10:00:00.000Z",
                                "channel": "performance",
                                "event": "pipeline_execution",
                                "total_ms": 2400.0,
                                "initial_pattern": "padrao",
                                "execution_pattern": "padrao",
                                "status_api": "sucesso",
                                "degraded_mode": False,
                                "reflexion_iterations": 0,
                                "rewoo_steps_count": 0,
                                "nodes": [
                                    {"node": "guardrail", "duration_ms": 350.0, "status": "ok"},
                                    {"node": "retriever", "duration_ms": 180.0, "status": "ok"},
                                    {"node": "analista_elegibilidade", "duration_ms": 1100.0, "status": "ok"},
                                    {"node": "comunicador", "duration_ms": 770.0, "status": "ok"},
                                ],
                            }
                        ),
                        json.dumps(
                            {
                                "timestamp": "2026-12-02T10:15:00.000Z",
                                "channel": "performance",
                                "event": "pipeline_execution",
                                "total_ms": 5800.0,
                                "initial_pattern": "rewoo",
                                "execution_pattern": "padrao",
                                "status_api": "sucesso_degradado",
                                "degraded_mode": True,
                                "reflexion_iterations": 0,
                                "rewoo_steps_count": 0,
                                "nodes": [
                                    {"node": "guardrail", "duration_ms": 400.0, "status": "ok"},
                                    {"node": "rewoo_planner", "duration_ms": 1200.0, "status": "degraded"},
                                    {"node": "fallback_rag", "duration_ms": 35.0, "status": "degraded"},
                                ],
                            }
                        ),
                        json.dumps(
                            {
                                "timestamp": "2026-12-02T10:00:01.000Z",
                                "channel": "performance",
                                "event": "rag_retrieval",
                                "engine": "ollama_bge_m3",
                                "fallback_triggered": False,
                                "query_expanded": True,
                                "total_ms": 180.0,
                                "embedding_ms": 130.0,
                                "chromadb_query_ms": 45.0,
                                "programs_returned_count": 3,
                                "similarity_min": 0.62,
                                "similarity_avg": 0.78,
                                "similarity_max": 0.89,
                                "zero_hit": False,
                            }
                        ),
                        "{linha corrompida sem fechamento",
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            (log_dir / "access.jsonl").write_text(
                "\n".join(
                    [
                        json.dumps(
                            {
                                "timestamp": "2026-12-02T10:00:02.000Z",
                                "channel": "access",
                                "event": "http_request",
                                "direction": "inbound",
                                "route_template": "/api/orientar",
                                "status_code": 200,
                                "latency_ms": 2450.0,
                            }
                        ),
                        json.dumps(
                            {
                                "timestamp": "2026-12-02T10:05:00.000Z",
                                "channel": "access",
                                "event": "http_request",
                                "direction": "inbound",
                                "route_template": "/api/orientar",
                                "status_code": 429,
                                "latency_ms": 1.2,
                            }
                        ),
                        json.dumps(
                            {
                                "timestamp": "2026-12-02T10:00:01.500Z",
                                "channel": "access",
                                "event": "outbound_api_call",
                                "direction": "outbound",
                                "provider": "gemini",
                                "model": "gemini-4-hydrogen",
                                "tier": "analitico",
                                "agent": "analista_elegibilidade",
                                "latency_ms": 1090.0,
                                "success": True,
                                "input_tokens": 1200,
                                "output_tokens": 300,
                                "total_tokens": 1500,
                            }
                        ),
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            (log_dir / "audit.jsonl").write_text(
                json.dumps(
                    {
                        "timestamp": "2026-12-02T10:00:00.200Z",
                        "channel": "audit",
                        "event": "guardrail_decision",
                        "in_scope": True,
                        "support_category": "autoexterminio",
                        "dual_response": True,
                        "p02_cpf_detected": False,
                    }
                )
                + "\n",
                encoding="utf-8",
            )

            summary = aggregate_logs(log_dir)
            self.assertEqual(summary["records_loaded"]["malformed_skipped"], 1)
            self.assertEqual(summary["kpis"]["pipeline_executions"], 2)
            self.assertEqual(summary["kpis"]["degraded_count"], 1)
            self.assertEqual(summary["kpis"]["http_429_busy"], 1)
            self.assertEqual(summary["kpis"]["total_tokens"], 1500)
            self.assertEqual(summary["pipeline"]["rewoo_downgrades"], 1)
            self.assertEqual(summary["rag"]["similarity_histogram"]["0.70 - 0.85"], 1)
            self.assertEqual(summary["governance"]["dual_response"], 1)

            out = generate_report(log_dir=log_dir)
            html = Path(out["html_path"]).read_text(encoding="utf-8")
            self.assertIn("<svg", html)
            self.assertIn("gemini-4-hydrogen", html)
            self.assertIn("analista_elegibilidade", html)
            self.assertIn("0.70 - 0.85", html)
            self.assertNotIn("<script src=", html)

    def test_allowlist_performance_permite_novas_metricas_rag_sem_pii(self) -> None:
        filtrado = filtrar_registro_por_allowlist(
            "performance",
            {
                "timestamp": "2026-12-09T15:00:00.000Z",
                "level": "INFO",
                "channel": "performance",
                "event": "rag_retrieval",
                "service": "guia-backend",
                "source": "http",
                "request_id": "req12345678",
                "component": "sistema_multiagente.rag",
                "engine": "chromadb_local_fallback",
                "dataset_version": "programas-sociais-legislacao-v4",
                "facets_count": 6,
                "query_truncated_local": True,
                "filtered_false_positives_count": 1,
                "mensagem_usuario": "Meu nome é Maria, ganho R$ 700 e minha filha Sofia tem TEA",
            },
        )
        self.assertEqual(filtrado["facets_count"], 6)
        self.assertTrue(filtrado["query_truncated_local"])
        self.assertEqual(filtrado["filtered_false_positives_count"], 1)
        self.assertEqual(filtrado["dataset_version"], "programas-sociais-legislacao-v4")
        self.assertNotIn("mensagem_usuario", filtrado)


if __name__ == "__main__":
    unittest.main()
