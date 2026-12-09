# Serviços nativos na Vercel

O `vercel.json` da raiz declara o frontend, a API, o Piper, o Whisper e um Ollama
privado. A publicação nativa usa a raiz do repositório. O projeto atual do site
principal continua com Root Directory `Frontend` e encaminha a API para a produção
de `segundochallenge-services`, sem chave Gemini no frontend.

O índice bge-m3 completo é restaurado durante a construção da imagem da API a partir
de um cache de 1.204 trechos oficiais (incluindo legislação). O build verifica o
fingerprint do corpus/código RAG, todos os textos e metadados, as dimensões dos
vetores e o digest do modelo. O cache não contém perguntas ou dados de usuários.
Em execução, a API acessa
o serviço Ollama privado por binding `OLLAMA_URL`. Não há rota pública para ele.
Os pesos do Piper e do Whisper são incluídos nas imagens existentes de voz.

O comando `PORT` da hospedagem é respeitado pelas imagens. O runtime da API copia
o índice pronto para `/tmp`, onde o Chroma pode trabalhar sem escrever na imagem.
As ferramentas de desenvolvimento e o Compose mantêm suas portas anteriores.

Após mudar o corpus/código RAG, execute a ingestão original com bge-m3, pare a API
local e regenere o cache com `export_index.py`, passando o caminho do índice e do
manifesto local do bge-m3. O exportador recusa textos divergentes. Confira também
que o índice de origem foi gerado com esse modelo; o manifesto fixa os pesos usados
na geração. O build do Ollama recusa uma atualização silenciosa desses pesos.

## Configuração

- Projeto de prévia: `segundochallenge-services`, equipe `tcc-3`, raiz do repo.
- Cadastre `GOOGLE_API_KEY` ou `GEMINI_API_KEY` em Preview e Production nesse projeto.
  Não configure chaves no frontend e não utilize `NEXT_PUBLIC_` para elas.
- Publique uma prévia e valide a interface e os serviços no mesmo endereço. O build
  do frontend usa `GUIA_DEPLOYMENT_MODE=services` para deixar `/api/*` sob o roteador
  da plataforma. Esse modo não precisa de URLs externas e não aponta para localhost.
- Para a publicação nativa no projeto principal, use a raiz do repositório, a branch
  que contém o `vercel.json` completo e a credencial de backend no projeto correto.
  Valide uma prévia desse projeto antes de alterar o endereço de produção.
- A alternativa de manter o frontend isolado na pasta `Frontend` continua disponível:
  nesse caso, configure as três URLs HTTPS externas conforme `docs/VERCEL.md`.

## Validação real

Para republicar as imagens já construídas sem baixar/recalcular os modelos:

```sh
python3 deploy/vercel/deploy_release.py --project segundochallenge-services --scope tcc-3
```

O helper usa o perfil com digests imutáveis em `release-services.json` somente
durante o upload e restaura a configuração de build por código-fonte em `vercel.json`.
As imagens fixadas contêm o código usado nesta publicação (incluindo o modo de
memória reduzida do Whisper). **Não use esse perfil para publicar mudanças no
backend/voz sem reconstruir as imagens e atualizar os digests.** O frontend continua
sendo compilado a partir do código atual.

O chat de produção usa o modelo rápido `gemini-3.5-flash-lite` e
`LLM_MAX_TENTATIVAS=1`, mantendo o fallback entre modelos. A chave Gemini permanece
como Secret nos ambientes Preview e Production. Consulte `docs/VERCEL.md` para
resultados reais e variáveis de configuração.

```sh
node deploy/verify-services.mjs https://dominio-real-dos-servicos --chat
```

Esse comando verifica saúde, gera WAV no Piper, transcreve esse mesmo áudio no
Whisper e utiliza a transcrição como pergunta ao agente. A chamada ao agente é
opcional (`--chat`) e requer credencial válida do provedor. Proteção de prévia
continua ativada: use `vercel curl` para verificações autenticadas ou forneça o
segredo de automação em `VERCEL_AUTOMATION_BYPASS_SECRET`, sem versioná-lo.

## Limitações a resolver antes de considerar produção definitiva

- SQLite de cotas fica no armazenamento temporário da instância. As reservas não
  são compartilhadas entre réplicas nem preservadas após descarte. Para garantir
  o limite global de 10 áudios por 24 horas, é necessário banco transacional externo
  ou a opção de servidor com volumes em `compose.production.yml`.
- Logs de arquivo locais são temporários; utilize os logs da plataforma para
  diagnóstico. Retenção/auditoria durável requer destino externo.
- A transcrição inicial excedeu 2 GB na Vercel. As imagens agora usam
  `STT_SINGLE_MODEL=1` e `STT_CPU_THREADS=2`, alternando os modelos sob lock. A qualidade
  dos modelos foi preservada; a troca pode adicionar latência. A inferência em nuvem
  após essa correção ainda precisa ser validada. Build/testes unitários não a comprovam.
- Configurar a chave exige redeploy: a existência da variável não comprova que o
  Gemini aceitou a credencial ou que possui cota disponível.

Não promova uma prévia que falhou nos testes. Este arquivo descreve a arquitetura;
o resultado observado da publicação está em `docs/VERCEL.md`.
