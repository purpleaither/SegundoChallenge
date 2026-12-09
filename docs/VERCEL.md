# Preparação da publicação na Vercel

Base: main 30748c7d. O frontend de produção ainda não foi substituído; a validação
dos serviços está sendo feita em prévias separadas na Vercel.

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

## Diagnóstico do site existente (09/12/2026)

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
Container Runtime: API, Piper, Whisper e Ollama privado por binding. O site principal
não foi promovido durante esses testes. A proteção das prévias foi mantida.

Validação já observada:

- Piper na prévia `segundochallenge-services-2xrfhj9k5-tcc-3.vercel.app`: health
  respondeu `status: ok`, motor `piper`, voz `pt_BR-faber-medium`.
- POST real de síntese retornou WAV de 107.564 bytes, 22.050 Hz e 2,44 segundos.
- Cache oficial de 1.204 trechos conferido contra todos os textos da base atual e
  pesos bge-m3 fixados; restauração local e busca real com Ollama aprovadas.
- O build da API na Vercel também confirmou a restauração dos 1.204 trechos, sem
  recalcular os embeddings. O cache tem aproximadamente 5 MB e não contém dados
  de usuários. Mudanças no corpus/código RAG exigem regeneração validada.

Ainda pendente: conclusão/teste de Whisper e Ollama na prévia completa, credencial
Gemini, chamada real aos agentes, produção dos serviços e ligação com o frontend.
A chave deve ser criada apenas no projeto de serviços e aplicada por novo deploy.
Não considerar o chat funcionando com base apenas na rota de saúde.

Limitação de produção: a cota SQLite e os logs locais não são duráveis entre
instâncias da Vercel. Garantia global de cota/retenção requer armazenamento externo
ou o servidor com volumes da alternativa Compose. Nenhuma alteração na interface
foi feita para esconder falhas ou simular respostas.
