# Observabilidade, Logging Estruturado e Gráficos de Performance — GuIA Social

Camada centralizada de observabilidade, logging estruturado em **JSON Lines (`JSONL`)**, auditoria de segurança/resiliência e geração de gráficos de performance (**Multiagente LangGraph + RAG**) do sistema **GuIA Social**, projetada com **zero novas dependências externas** (100% biblioteca padrão Python) e conformidade estrita com a **LGPD / RNF05**.

> [!IMPORTANT]
> **Privacidade por construção (LGPD / RNF05):** nenhum relato de cidadão, CPF, e-mail, perfil socioeconômico, consulta de busca, prompt, resposta gerada, áudio ou chave de API é persistido em disco ou exibido nos gráficos. Todos os eventos passam por **allowlist estrita por canal** e sanitização automática antes da serialização.

---

## Sumário

1. [Visão Geral e Arquitetura](#visão-geral-e-arquitetura)
2. [Estrutura do Pacote `observabilidade/`](#estrutura-do-pacote-observabilidade)
3. [Conformidade LGPD / RNF05 e Sanitização](#conformidade-lgpd--rnf05-e-sanitização)
4. [Correlação de Ponta a Ponta (`request_id` / `X-Request-ID`)](#correlação-de-ponta-a-ponta-request_id--x-request-id)
5. [Canais de Log e Schemas JSONL](#canais-de-log-e-schemas-jsonl)
6. [Gráficos de Performance e Dashboard Offline](#gráficos-de-performance-e-dashboard-offline)
7. [Uso Local e com Docker Compose](#uso-local-e-com-docker-compose)
8. [Variáveis de Ambiente e Rotação de Arquivos](#variáveis-de-ambiente-e-rotação-de-arquivos)
9. [Isolamento de Falhas e Testes Automatizados](#isolamento-de-falhas-e-testes-automatizados)
10. [Evolução Futura](#evolução-futura)

---

## Visão Geral e Arquitetura

O pacote `observabilidade/` fica na raiz do repositório como camada compartilhada sem dependências externas, consumida pelo **Back-end HTTP (`Back-end/`)**, pelo **Pipeline Multiagente (`sistema_multiagente/`)** e, de forma opcional e *fail-safe*, pela **Camada RAG (`Dados-RAG/RAG/`)**.

```mermaid
flowchart TB
    HTTP["Back-end FastAPI (main.py, multiagent_service.py, bootstrap.py)"] --> OBS["observabilidade/ (Python stdlib)"]
    LG["Pipeline LangGraph (graph.py, agents.py, config.py, llm_providers.py, rag.py)"] --> OBS
    RAG["Dados-RAG/RAG/rag.py (bge-m3 / ChromaDB)"] -. "import opcional fail-safe" .-> OBS

    OBS --> PRIV["privacy.py (Allowlist por canal + redação PII/segredos)"]
    PRIV --> STDOUT["stdout JSONL (docker compose logs)"]
    PRIV --> FILES["logs/*.jsonl (Rotação automática por tamanho ou diária)"]

    FILES --> AGG["metrics_aggregator.py (p50/p95/p99, nós, RAG, tokens)"]
    AGG --> HTML["report.py -> logs/reports/performance.html + summary.json"]
    AGG -. "opcional --serve" .-> LOCAL["Servidor local 127.0.0.1:8050 (somente leitura)"]
```

### Principais decisões arquiteturais
- **Zero dependências novas:** usa apenas `logging`, `logging.handlers`, `contextvars`, `time.perf_counter`, `json`, `re`, `hmac`, `http.server` e SVG gerado em Python puro.
- **`--no-access-log` mantido no Uvicorn:** o log de acesso nativo do Uvicorn é desativado intencionalmente por privacidade (ele grava IP e query strings cruas em texto puro). O `AccessLogMiddleware` substitui essa camada com controle estrito LGPD.
- **Dashboard 100% offline (Opção A):** o painel de gráficos não expõe métricas operacionais internas na interface pública do cidadão (`Frontend/`), não exige CDN externa e não adiciona containers pesados (Prometheus/Grafana) ao `docker-compose.yml`.

---

## Estrutura do Pacote `observabilidade/`

| Arquivo | Responsabilidade |
| --- | --- |
| [`__init__.py`](__init__.py) | Fachada pública (`configure_logging`, `log_event`, `correlation_scope`, `node_scope`, `sanitizar_mensagem_erro`, etc.). |
| [`privacy.py`](privacy.py) | Allowlist estrita por canal, redação de segredos/CPF/e-mail/credenciais em URL, sanitização de tracebacks, remoção de `input` em `RequestValidationError` e anonimização opcional de IP. |
| [`context.py`](context.py) | Propagação de `request_id`, `source`, `current_node` via `contextvars` e acumulador em RAM (`ExecutionMetricsCollector`) por execução do pipeline. |
| [`logger.py`](logger.py) | Configuração dos 5 canais JSONL, formatador UTF-8 compacto, handlers *fail-safe* (`_SafeRotatingFileHandler` / `_SafeTimedRotatingFileHandler`) e leitura das variáveis de ambiente. |
| [`middleware.py`](middleware.py) | Middleware ASGI `AccessLogMiddleware` (header `X-Request-ID`, template de rota, filtro de healthcheck) e handlers globais de erro FastAPI (`HTTPException`, `RequestValidationError`, `Exception`). |
| [`metrics_aggregator.py`](metrics_aggregator.py) | Leitura resiliente dos JSONL (incluindo arquivos rotacionados), cálculo de percentis (`p50`/`p95`/`p99`) e agregações de Multiagente, RAG, APIs outbound, tokens, erros e Guardrail. |
| [`report.py`](report.py) | CLI gerador do dashboard HTML/SVG offline (`performance.html` + `summary.json`) e servidor local somente leitura (`--serve`). |
| [`test_observabilidade.py`](test_observabilidade.py) | Suíte automatizada 100% offline (privacidade/LGPD, correlação, resiliência, RAG, falha de disco e geração de relatórios). |

---

## Conformidade LGPD / RNF05 e Sanitização

### O que NUNCA é logado (bloqueado por código e allowlist)
- Texto livre do cidadão (`question`, `mensagem_usuario`), histórico de conversa ou transcrições STT;
- Resposta gerada (`answer`, `resposta_final`, `speech_text`, `support_message`);
- Perfil socioeconômico extraído (`perfil_extraido`), `query_busca` e subconsultas do `plano_rewoo`;
- Justificativas livres produzidas pelo LLM (`motivo_rejeicao`, `justificativa_padrao`, `problemas_encontrados`, `instrucoes_correcao`), que podem parafrasear dados do relato;
- Prompts completos (system/user), áudio (WAV/WebM/MP4) ou trechos de documentos;
- Valores de query string (`?conversation_id=...`, `?agency_id=...`) — registra-se apenas o **nome** dos parâmetros em `query_keys`;
- Campo `input` de erros `RequestValidationError` / Pydantic `422` — registra-se apenas `loc` e `type`;
- Chaves de API (`GOOGLE_API_KEY`, `GEMINI_API_KEY`, `LLM_FALLBACK_API_KEY`), tokens `Bearer`, headers `Authorization`/`Cookie`/`x-goog-api-key`, credenciais em URL (`user:pass@`), CPF e e-mails;
- Endereço IP do cliente no modo padrão (`LOG_CLIENT_IP_MODE=omit`).

### O que É logado (telemetria técnica)
- Identificador de correlação (`request_id`), timestamp UTC, canal, evento, componente e origem (`http`/`cli`/`bootstrap`);
- Latências (ms), tamanhos em bytes, status HTTP e `status_api` (enums fechados);
- Padrão de execução (`padrao`/`rewoo`/`reflexion`), nomes de nós LangGraph, iterações `Reflexion` e contagem de passos `ReWOO`;
- Motor RAG utilizado (`ollama_bge_m3` vs `chromadb_local_fallback`), razão de fallback, tempos de embedding/ChromaDB, contagem de chunks/programas, estatísticas de similaridade (`min`/`avg`/`max`) e `zero_hit`;
- Provedor, modelo, tier, tentativa/retry, categoria de erro sanitizada e contadores de tokens (`input_tokens`, `output_tokens`, `total_tokens`);
- Contadores categóricos de Guardrail (no escopo vs fora, tipo de bloqueio P02/fora de escopo, categoria de apoio/proteção e resposta dupla).

---

## Correlação de Ponta a Ponta (`request_id` / `X-Request-ID`)

1. **Entrada HTTP:** o `AccessLogMiddleware` lê o cabeçalho `X-Request-ID` (se válido em `^[A-Za-z0-9._-]{8,64}$`) ou gera um ID aleatório de 16 caracteres hexadecimais, devolvendo-o no cabeçalho `X-Request-ID` da resposta.
2. **Async → Threadpool → LangGraph:** `starlette.concurrency.run_in_threadpool` propaga automaticamente o `contextvars.Context`, fazendo com que o mesmo `request_id` acompanhe `execute_pipeline`, todos os 12 nós do grafo em `sistema_multiagente/graph.py`, chamadas LLM (`config.py` / `llm_providers.py`) e buscas RAG (`sistema_multiagente/rag.py` / `Dados-RAG/RAG/rag.py`).
3. **Timeout `504` em `/api/orientar`:** se `asyncio.wait_for(..., timeout=110)` estourar, o `request_id` permanece ligado tanto ao erro HTTP `504` quanto ao evento `background_lock_released` emitido quando a execução síncrona termina em segundo plano e libera o lock.
4. **Execução via CLI ou Bootstrap:** `sistema_multiagente/main.py` (`source="cli"`, sem poluir `stdout`) e `Back-end/bootstrap.py` (`source="bootstrap"`) abrem automaticamente um `correlation_scope` próprio.

---

## Canais de Log e Schemas JSONL

Todos os arquivos ficam em `LOG_DIR` (padrão local: `logs/`; no Docker: `/app/logs`) no formato **1 objeto JSON UTF-8 por linha**.

### Envelope comum a todos os canais
```json
{
  "timestamp": "2026-12-02T12:34:56.789Z",
  "level": "INFO",
  "channel": "access|application|error|performance|audit",
  "event": "nome_do_evento",
  "service": "guia-backend",
  "source": "http|cli|bootstrap",
  "request_id": "a1b2c3d4e5f60718",
  "component": "Back-end.http"
}
```

### 1. Access Log — `access.jsonl` (Inbound HTTP + Outbound APIs)

**Inbound (`direction: "inbound"`, `event: "http_request"`):**
```json
{
  "timestamp": "2026-12-02T12:34:56.789Z",
  "level": "INFO",
  "channel": "access",
  "event": "http_request",
  "service": "guia-backend",
  "source": "http",
  "request_id": "a1b2c3d4e5f60718",
  "component": "Back-end.http",
  "direction": "inbound",
  "method": "POST",
  "route_template": "/api/orientar",
  "query_keys": [],
  "status_code": 200,
  "latency_ms": 4821.4,
  "request_bytes": 148,
  "response_bytes": 2310,
  "client_hash": null,
  "outcome": "ok",
  "status_api": "sucesso",
  "execution_pattern": "reflexion"
}
```
*(Chamadas `200` em `/api/health` são omitidas por padrão via `LOG_SKIP_HEALTHCHECK=true` para evitar ruído dos healthchecks de 10s do Docker.)*

**Outbound (`direction: "outbound"`, `event: "outbound_api_call"` — Gemini, Ollama LLM, Ollama Embeddings, OpenAI-compatible):**
```json
{
  "timestamp": "2026-12-02T12:34:53.110Z",
  "level": "INFO",
  "channel": "access",
  "event": "outbound_api_call",
  "service": "guia-backend",
  "source": "http",
  "request_id": "a1b2c3d4e5f60718",
  "component": "sistema_multiagente.config",
  "direction": "outbound",
  "api_kind": "llm",
  "provider": "gemini",
  "endpoint_logical": "gemini/generate",
  "target_host": "generativelanguage.googleapis.com",
  "model": "gemini-4-hydrogen",
  "tier": "analitico",
  "agent": "analista_elegibilidade",
  "node": "analista_elegibilidade",
  "call_mode": "structured",
  "schema_name": "AnaliseElegibilidade",
  "attempt": 1,
  "max_attempts": 2,
  "latency_ms": 1940.2,
  "http_status": 200,
  "success": true,
  "error_category": null,
  "error_message": null,
  "input_tokens": 1820,
  "output_tokens": 310,
  "total_tokens": 2130,
  "token_source": "gemini_usage_metadata"
}
```

### 2. Application Log — `application.jsonl`
Registra ciclo de vida e resiliência operacional:
- `app_startup` / `app_shutdown`: status de provedores configurados, existência do índice vetorial e política de logs/IP ativa;
- `rag_bootstrap`: fingerprint SHA-256 (prefixo 12 chars), `already_ready` vs `reindexed`, `chunks_count` e `duration_ms`;
- `circuit_breaker_transition`: transições (`closed`, `open_cooldown`, `half_open`, `quarantined_permanent`, `provider_blocked`), `cooldown_seconds` e `consecutive_failures`;
- `llm_retry_scheduled`: retries do `tenacity` com `attempt`, `error_category` e `wait_seconds`;
- `pipeline_degradation`: downgrades (`rewoo_downgrade_padrao`, `ollama_simplify_padrao`, `reflexion_skip_preserve_draft`, `fallback_rag_deterministic`, `safety_neutralized_retry`);
- `rag_engine_fallback`: acionamento do fallback local `chromadb_local_fallback` com `fallback_reason` (`index_missing`, `ollama_unavailable`, `empty_primary_result`);
- `pipeline_lock_busy` e `background_lock_released` (`post_timeout: true`, `lock_hold_ms`).

### 3. Error Log — `error.jsonl`
Centraliza exceções e erros relevantes sanitizados:
- `http_error` (`429`, `503`, `504`, `5xx`, `4xx`), `validation_error` (`422` somente com `validation_fields`), `unhandled_exception` (`500` com `traceback_sanitized`), `pipeline_unexpected_error`, `pipeline_node_error`, `outbound_api_error`, `dataset_load_error` e `rag_bootstrap_error`.

### 4. Performance Log — `performance.jsonl` (Multiagente + RAG)
Emite dois tipos de eventos complementares:
- **`rag_retrieval`:** por busca vetorial (`engine`, `fallback_triggered`, `fallback_reason`, `query_expanded`, `top_k`, `similarity_threshold`, `total_ms`, `embedding_ms`, `chromadb_query_ms`, `raw_chunks_count`, `filtered_chunks_count`, `programs_returned_count`, `similarity_min`/`avg`/`max`, `zero_hit`).
- **`pipeline_execution`:** consolidado ao fim de `executar_fluxo()` (`total_ms`, `lock_wait_ms`, `lock_hold_ms`, `initial_pattern`, `execution_pattern`, `status_api`, `degraded_mode`, `fallback_events_count`, `reflexion_iterations`, `rewoo_steps_count`, lista `nodes` com duração/modelo/status de cada nó LangGraph executado, `rag_summary` e `llm_summary`).

### 5. Audit Log — `audit.jsonl` (Guardrail, Proteção & Degradação)
Registra decisões categóricas de segurança **sem PII**:
- **`guardrail_decision`:** `in_scope`, `decision_source` (`deterministic`/`llm`/`fallback_safety`/`fallback_degraded`/`error_fail_closed`), `block_type`, `support_category` (`autoexterminio`/`codigo_penal`/`autoexterminio_e_codigo_penal`), `dual_response`, `p02_cpf_detected`, `selected_pattern`, `simplified_from_pattern`, `status_api`, `model`.
- **`pipeline_degradation`:** registro de auditoria das contingências acionadas (incluindo `safety_retry_used`).

---

## Gráficos de Performance e Dashboard Offline

O módulo [`report.py`](report.py) lê os arquivos `*.jsonl` e gera um **dashboard HTML único com gráficos SVG vetoriais** (sem CDNs externas, com filtros interativos por seção e tooltips) além de um `summary.json` para auditoria.

### Painéis e gráficos incluídos
1. **KPIs Principais:** total de execuções, latência p50/p95/p99 vs SLA de 110 s, taxa de degradação, buscas RAG (fallback local e zero-hit), chamadas outbound/erros/retries, tokens totais e contenção HTTP (`429`/`503`/`504`).
2. **Latência End-to-End por Padrão (`padrao`, `rewoo`, `reflexion`, `bloqueado_ou_ajuda`):** barras agrupadas `p50`/`p95`/`p99` com marcador de SLA `110s`.
3. **Latência por Nó LangGraph (Média vs p95):** compara os 12 nós do grafo para localizar gargalos.
4. **Composição Empilhada Média por Padrão:** contribuição relativa de cada nó + estatísticas de `Reflexion`, `ReWOO` e downgrades.
5. **Série Temporal Operacional:** volume por hora/minuto segmentado por status e erros HTTP `429`/`503`/`504`.
6. **RAG — Embedding vs ChromaDB e Motor Utilizado:** decomposição de tempo (`bge-m3` vs busca vetorial) e proporção `ollama_bge_m3` vs `chromadb_local_fallback`.
7. **RAG — Distribuição de Similaridade:** histograma com faixas alinhadas aos limiares `0.25` e `0.532`.
8. **Saúde e Latência Outbound por Provedor / Modelo / Tier:** tabela com chamadas, taxa de erro, `p50`, `p95` e tokens.
9. **Consumo de Tokens por Agente:** tabela consolidada de `input`, `output` e `total`.
10. **Auditoria Guardrail, Circuit Breaker e Categorias de Erro:** gráficos horizontais agregados sem PII.

### Como gerar os gráficos (modo arquivo estático offline)

Na **raiz do repositório**, com o `.venv` ativo:

```bash
# macOS / Linux (gera logs/reports/performance.html e logs/reports/summary.json)
./.venv/bin/python3 -m observabilidade.report

# Filtrando apenas as últimas 24 horas
./.venv/bin/python3 -m observabilidade.report --hours 24

# Especificando diretório de logs e saída personalizada
./.venv/bin/python3 -m observabilidade.report --log-dir logs --out logs/reports/performance.html
```

**Windows (PowerShell):**
```powershell
.\.venv\Scripts\python.exe -m observabilidade.report
```

Em seguida, abra `logs/reports/performance.html` diretamente no navegador (funciona 100% offline).

### Como visualizar ao vivo em servidor local (`--serve`)

Para atualizar os gráficos automaticamente a cada reload da página durante testes ou demonstrações (escutando **somente em `127.0.0.1`**, sem expor externamente):

```bash
# macOS / Linux
./.venv/bin/python3 -m observabilidade.report --serve --port 8050

# Abra http://127.0.0.1:8050 (ou http://127.0.0.1:8050/summary.json)
```

---

## Uso Local e com Docker Compose

### Modo local (sem Docker)
Nenhuma configuração extra é obrigatória:
1. Ao subir o Back-end (`uvicorn main:app --app-dir Back-end --host 127.0.0.1 --port 8000 --no-access-log`), o `lifespan` ativa automaticamente os 5 canais em `logs/*.jsonl` (diretório ignorado pelo `.gitignore`) e também emite JSONL em `stdout`.
2. Ao rodar o CLI (`python3 -m sistema_multiagente.main "..."`), os eventos são gravados em `logs/*.jsonl` com `stdout_enabled=False` para não misturar JSON na resposta do terminal.

### Modo Docker Compose
O [`docker-compose.yml`](../docker-compose.yml) monta o volume persistente `backend-logs:/app/logs` no container `backend` (rodando sob usuário não-root `app`, `uid 1000`).

```bash
# Acompanhar logs JSONL estruturados em tempo real pelo stdout do container
docker compose logs -f backend

# Gerar o dashboard HTML/SVG dentro do container a partir do volume /app/logs
docker compose exec backend python -m observabilidade.report --log-dir /app/logs --out /app/logs/reports/performance.html

# Copiar o relatório gerado para abrir no navegador da máquina host
docker compose cp backend:/app/logs/reports/performance.html ./logs/reports/performance.html
```

---

## Variáveis de Ambiente e Rotação de Arquivos

Todas as variáveis são opcionais e possuem padrões seguros para LGPD:

| Variável | Padrão | Descrição |
| --- | --- | --- |
| `LOG_ENABLED` | `true` | Habilita ou desabilita toda a emissão de logs estruturados. |
| `LOG_LEVEL` | `INFO` | Nível mínimo (`DEBUG`, `INFO`, `WARNING`, `ERROR`). |
| `LOG_DIR` | `logs/` *(Docker: `/app/logs`)* | Diretório dos arquivos JSONL rotacionados por canal. |
| `LOG_FILE_ENABLED` | `true` | Grava arquivos `*.jsonl` quando `configure_logging()` é acionado. |
| `LOG_STDOUT_ENABLED` | `true` *(CLI: `false`)* | Emite JSONL também no `stdout` (compatível com `docker compose logs`). |
| `LOG_ROTATION_MODE` | `size` | Estratégia de rotação: `size` (`RotatingFileHandler`) ou `daily` (`TimedRotatingFileHandler`, rotação à meia-noite UTC). |
| `LOG_MAX_BYTES` | `10485760` (10 MB) | Tamanho máximo por arquivo antes da rotação (modo `size`). |
| `LOG_BACKUP_COUNT` | `5` | Quantidade de backups mantidos por canal no modo `size` (teto total ~300 MB somando os 5 canais). |
| `LOG_RETENTION_DAYS` | `14` | Dias de retenção por canal quando `LOG_ROTATION_MODE=daily`. |
| `LOG_SKIP_HEALTHCHECK` | `true` | Omite acessos `200 OK` em `/api/health` do `access.jsonl` (falhas `!= 200` continuam sendo registradas). |
| `LOG_CLIENT_IP_MODE` | `omit` | Política LGPD de IP no Access Log: `omit` (não registra) ou `hash_daily` (HMAC-SHA256 irreversível com salt efêmero em RAM). |
| `LOG_INCLUDE_STACKTRACE` | `true` | Inclui `traceback_sanitized` em exceções não tratadas/5xx no `error.jsonl`. |

---

## Isolamento de Falhas e Testes Automatizados

- **Fail-safe:** todos os handlers encapsulam `emit()` protegendo a aplicação contra disco cheio, volume somente-leitura ou permissão negada (emitindo no máximo 1 aviso por minuto em `stderr`, sem jamais interromper `/api/orientar`).
- **Isolamento em testes:** importar módulos diretamente nos testes unitários não cria diretórios/arquivos `logs/` no repositório.

### Executar a suíte de testes de observabilidade (100% offline)

```bash
# macOS / Linux (a partir da raiz do repositório)
./.venv/bin/python3 -m unittest discover -s observabilidade -p "test_*.py" -v

# Windows (PowerShell)
.\.venv\Scripts\python.exe -m unittest discover -s observabilidade -p "test_*.py" -v
```

### Executar validação completa do Back-end, RAG e Multiagente

```bash
./.venv/bin/python3 Dados-RAG/RAG/testes-automatizados/executar_testes.py
./.venv/bin/python3 -m unittest discover -s sistema_multiagente -p "test_*.py" -v
./.venv/bin/python3 -m unittest discover -s observabilidade -p "test_*.py" -v
```

---

## Evolução Futura

- **Fase 5 (Opcional — Serviços de Voz TTS/STT):** instrumentação independente de [`rag/tts_service.py`](../rag/tts_service.py) e [`rag/stt_service.py`](../rag/stt_service.py) seguindo o mesmo contrato JSONL (registrando apenas `audio_bytes`, `audio_duration_s`, `text_length_chars`, `preview`, latência e status HTTP, sem conteúdo).
- **Exportação futura / painel protegido:** a separação entre coleta (`observabilidade/logger.py`) e agregação pura (`observabilidade/metrics_aggregator.py`) permite expor futuramente um endpoint protegido por token ou exportador Prometheus caso o sistema escale para múltiplos processos/nós.
