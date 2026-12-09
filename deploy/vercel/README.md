# Serviços nativos na Vercel

O `vercel.json` da raiz declara o frontend, a API, o Piper, o Whisper e um Ollama
privado. A publicação nativa usa a raiz do repositório. O projeto atual do site
principal continua com Root Directory `Frontend` até a promoção validada.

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
- Memória, inicialização e tempo de transcrição precisam ser medidos nos containers
  reais do plano disponível. Build concluído não comprova inferência funcional.
- Configurar a chave exige redeploy: a existência da variável não comprova que o
  Gemini aceitou a credencial ou que possui cota disponível.

Não promova uma prévia que falhou nos testes. Este arquivo descreve a arquitetura;
o resultado observado da publicação está em `docs/VERCEL.md`.
