# Preparação da publicação na Vercel

Base: main 30748c7d; código publicado na branch `deploy/vercel`.

## Estado atual da IA em produção

O chat está conectado ao Gemini em https://segundochallenge.vercel.app/.
O frontend continua no projeto `segundochallenge`, Root Directory `Frontend`, com
`BACKEND_URL`, `STT_URL` e `TTS_URL` apontando para
`https://segundochallenge-services.vercel.app`. Os serviços Python estão no projeto
`segundochallenge-services`; a chave fica somente nesse projeto, como Secret.

Configuração operacional aplicada em Preview e Production dos serviços:

```dotenv
GEMINI_MODELO_RAPIDO=gemini-3.5-flash-lite
GEMINI_FALLBACKS_RAPIDO=gemini-4-hydrogen
GEMINI_MODELO_ANALITICO=gemini-3.5-flash-lite
GEMINI_FALLBACKS_EQUILIBRADO=gemini-4-hydrogen
GEMINI_FALLBACKS_ANALITICO=gemini-4-hydrogen
LLM_TIMEOUT_RAPIDO=45
LLM_TIMEOUT_EQUILIBRADO=60
LLM_TIMEOUT_ANALITICO=75
LLM_MAX_TENTATIVAS=1
```

O primeiro modelo rápido retornou 503 por alta demanda e as repetições consumiram
o prazo HTTP de 110 segundos. O alternativo respondeu em aproximadamente 1 segundo.
Com a configuração acima, a pergunta de teste sobre atualização do Cadastro Único
retornou HTTP 200 em 24,88 segundos, `status: sucesso`, padrão `padrao` e 4 fontes.
Também foi observada uma resposta real com fontes na interface do frontend ligado
ao backend de produção. Perguntas/dados pessoais dessa conversa não foram salvos
nesta documentação.

Frontend promovido: `dpl_9jtMqBdK2YYefttoqoynT29Pwfbo`. Backend de produção:
`dpl_5sWPHK3HVCTg7m3DWADCtW5Zqirk`. Após a promoção do domínio principal, o GET público
`/api/assistant/status` retornou HTTP 200 com `configured: true`, modo `multiagent`
e provedor `gemini`. O visual do app foi preservado.

Validação local: 41 testes de frontend, build do Next.js no modo Services e 7 testes
do STT aprovados. Isso não representa validação de produção de todas as modalidades;
os testes finais de áudio foram adiados para priorizar a IA do chat.

## Frontend com serviços HTTPS externos

A configuração executável do servidor está em `compose.production.yml`, com guia
em [deploy/README.md](../deploy/README.md). Ela conserva os motores atuais e utiliza
um único domínio HTTPS para os três destinos do frontend.

No projeto da Vercel:

- Framework: Next.js.
- Root Directory: `Frontend` (respeitar maiúsculas, sem hífen). `Front-end` é outra pasta histórica.
- Install: `npm ci`; Build: `npm run build`; Output: padrão do Next.js.
- Configurar `BACKEND_URL`, `STT_URL`, `TTS_URL` com os endereços HTTPS reais da API,
  Whisper e Piper. Se todos forem servidos por um gateway HTTPS, podem usar o mesmo
  domínio, desde que ele encaminhe `/api/orientar`, `/api/stt` e `/api/tts` corretamente.
- As variáveis são consumidas no build: alterar e fazer redeploy. Não usar NEXT_PUBLIC_.
- O build na Vercel agora falha com uma mensagem clara se faltar um serviço ou se a
  configuração ainda apontar para localhost. O comportamento local/Docker é preservado.

Na API, configurar os provedores LLM e as dependências de RAG. Chaves do Gemini ou
outro provedor ficam somente no backend. URLs não substituem credenciais do provedor.

## Hospedagem de todo o sistema na Vercel

A documentação atual oferece Services e Container Runtime em beta; não assumir que
Docker Compose roda diretamente na Vercel. É necessário configurar cada serviço,
rotas, portas, modelos, persistência do índice/cota e limites de memória/concurrency.
Ollama, os pesos do Whisper e o estado local do ChromaDB exigem verificação específica.
A implementação nativa está em [deploy/vercel/README.md](../deploy/vercel/README.md)
e no `vercel.json` da raiz. O projeto de serviços separado usa essa configuração;
o frontend conserva a pasta `Frontend`. Não houve contratação ou troca de plano.

## Validação antes de considerar concluído

1. `/` deve exibir o frontend correto, inclusive fonte e ferramentas de acessibilidade.
2. `/api/health` e `/api/assistant/status` devem responder pela API de produção.
3. Pergunta real deve retornar resposta com fontes, sem simulação ou acesso a localhost.
4. `/api/tts/health` e `/api/stt/health` devem confirmar os motores de voz.
5. Microfone: permitir, transcrever, revisar e enviar; leitura: tocar, pausar e repetir.
6. Confirmar persistência necessária entre reinicializações e tratamento de falhas.

Referências oficiais consultadas:
- https://vercel.com/docs/services
- https://vercel.com/docs/functions/runtimes/container
- https://vercel.com/docs/functions/limitations

## Diagnóstico inicial do site (09/12/2026, antes da correção)

Em https://segundochallenge.vercel.app/ a interface respondeu HTTP 200. O POST em
`/api/orientar` respondeu HTTP 404 com `DNS_HOSTNAME_RESOLVED_PRIVATE`. As rotas de
saúde esperadas da API, STT e TTS também retornaram 404. Isso é compatível com os
rewrites atuais apontando para endereços privados/localhost em produção.

A preparação atual está na branch local `deploy/vercel`. Foram executados 40 testes
de frontend, typecheck e build com sucesso. Next.js foi atualizado de 16.4.3 para
16.4.6; a instalação reportou zero vulnerabilidades na árvore de dependências.
A conta foi autenticada e o worktree foi vinculado ao projeto existente, sem criar
outro projeto. Inspeção confirmada em 09/12/2026:

- Projeto: `tcc-3/segundochallenge`, plano Hobby.
- ID: `prj_cfkP2MDpyKW7MpEyZ19dM1311cK7`.
- Repositório: `purpleaither/SegundoChallenge`, produção na branch `main`.
- Root Directory: `Frontend`; framework Next.js; Node.js 26.x.
- Nenhuma variável de ambiente cadastrada no projeto.

Os endereços fornecidos posteriormente eram `127.0.0.1`, portanto não identificam
uma hospedagem acessível pela Vercel. Foi preparada a publicação via Compose com
gateway HTTPS e volumes persistentes. É necessário definir uma máquina pública e
um domínio, iniciar os serviços e validar suas rotas antes de configurar as variáveis
e criar o preview. Não substituir os serviços por respostas simuladas. Nenhum deploy
novo havia sido publicado nessa etapa inicial, nem serviço pago contratado.

O login da CLI e os metadados locais ficam fora do Git. Nunca versionar `.vercel/`
ou arquivos `.env*.local`.

## Verificações da configuração do servidor

- `docker compose -f compose.production.yml config --quiet`: aprovado com domínio
  e email de exemplo, sem iniciar os serviços.
- Caddy oficial: configuração adaptada e validada com sucesso.
- Gateway executado localmente com upstreams simulados: seis rotas de API/voz
  preservaram o caminho e selecionaram o serviço esperado; `/docs`, `/openapi.json`
  e `/` retornaram 404.
- Docker Engine não estava em execução neste ambiente. O conjunto completo, a
  inferência real e o certificado público ainda não foram validados em produção.

## Publicação nativa na Vercel (09/12/2026)

Foi criado o projeto `tcc-3/segundochallenge-services`, ID
`prj_zHSlKFUqdhm16rbIcoTGRLF2mDJn`, no plano Hobby existente. Ele usa Services e
Container Runtime: API, Piper, Whisper e Ollama privado por binding. A proteção das
prévias foi mantida. Depois da validação da IA, os serviços e o frontend principal
foram promovidos para produção, conforme os identificadores acima.

Validação já observada:

- Piper na prévia `segundochallenge-services-2xrfhj9k5-tcc-3.vercel.app`: health
  respondeu `status: ok`, motor `piper`, voz `pt_BR-faber-medium`.
- POST real de síntese retornou WAV de 107.564 bytes, 22.050 Hz e 2,44 segundos.
- Cache oficial de 1.204 trechos conferido contra todos os textos da base atual e
  pesos bge-m3 fixados; restauração local e busca real com Ollama aprovadas.
- O build da API na Vercel também confirmou a restauração dos 1.204 trechos, sem
  recalcular os embeddings. O cache tem aproximadamente 5 MB e não contém dados
  de usuários. Mudanças no corpus/código RAG exigem regeneração validada.

Ollama e RAG também foram consultados pela API real na Vercel, com retorno de
contexto e benefícios. A primeira transcrição em nuvem excedeu a memória disponível
(pico de 2.257 MB para 2.048 MB) e foi encerrada com SIGKILL. Foi publicada a opção
de manter apenas um modelo Whisper residente, com 2 threads: `small` nas prévias e
`large-v3-turbo` na revisão final. Os 7 testes do serviço passaram; a confirmação da
inferência em nuvem após esse ajuste continua pendente, por prioridade do chat.

As imagens validadas/construídas ficam fixadas nos Dockerfiles `*.release.Dockerfile`
e no perfil `deploy/vercel/release-services.json`. O helper `deploy_release.py`
publica esse perfil e restaura o `vercel.json` original. Esse caminho evitou reenviar
pesos grandes após uma falha de conexão no upload ao registro da Vercel. Para mudar
o código de backend/voz, reconstrua as imagens a partir do perfil padrão e atualize
os digests; o perfil de release não incorpora alterações de código automaticamente.

Limitação de produção: a cota SQLite e os logs locais não são duráveis entre
instâncias da Vercel. Garantia global de cota/retenção requer armazenamento externo
ou o servidor com volumes da alternativa Compose. Nenhuma alteração na interface
foi feita para esconder falhas ou simular respostas.

## Ajuste de latência do chat

Os logs de produção registraram uma resposta de 105,7 segundos: o comunicador
esperou 59,49 segundos pelo fallback gemini-3.1-flash-lite, após indisponibilidade
dos modelos anteriores. Esse modelo foi retirado da cadeia de fallback na
configuração operacional. A análise passa a preferir gemini-3.5-flash-lite;
gemini-4-hydrogen permanece como alternativa. Os prazos aceitos pelo SDK são mantidos em
45/60/75 segundos nas etapas rápida/equilibrada/analítica, com uma tentativa
por modelo. Prazos menores foram rejeitados pelo Google em uma publicação de
teste e não foram promovidos. Não há garantia de tempo total da resposta.

O grafo mantém guardrail, extração de perfil, RAG com fontes oficiais, análise
estruturada e comunicação. A troca do modelo analítico prioriza latência e pode
alterar a qualidade das respostas; não remove as condições de elegibilidade nem
a necessidade de confirmação humana. Respostas degradadas devem ser diferenciadas
das execuções completas ao comparar tempos.

Resultado dos testes de latência (09/12/2026): Cadastro Único, HTTP 200 em
22,40 s, status sucesso_degradado por 503 nos dois modelos da análise; Tarifa
Social de Energia, HTTP 200 em 38,43 s, status sucesso, 4 fontes. Os dois modos
não devem ser comparados como equivalentes. O registro anterior de 105,7 s era
um caso de indisponibilidade; essas amostras não estabelecem uma média ou SLA.
O ajuste foi publicado no backend dpl_Frdsxzjpy2zcNPMmVudjmQhD3Jsr.
A interface e seus endereços não mudaram.


Correção de concorrência (09/12/2026): o bloqueio global exclusivo foi
substituído por até quatro execuções por processo, com espera de até cinco
segundos por vaga. Somente o ciclo de acesso ao Chroma permanece serializado,
para evitar conflito entre criação, busca e fechamento do cliente compartilhado.
A saturação das quatro vagas ainda pode retornar HTTP 429.

O teste unitário `test_pipeline_concurrency.py` verifica duas execuções
simultâneas com resultados isolados. Na publicação
`dpl_AwyoEnPermP78FMep8k9J5ZYZfmQ`, duas perguntas simultâneas retornaram
HTTP 200 em 60,53 s e 94,55 s, ambos em `sucesso_degradado`, com quatro
fontes, sem erro de ocupação. Isso valida a remoção
do bloqueio exclusivo, mas não resolve a latência dos provedores.
