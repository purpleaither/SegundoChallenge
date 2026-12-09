# Backend do GuIA Social para o frontend na Vercel

Esta configuração publica a API atual, o Piper e o Whisper em um único servidor
Docker com HTTPS. O Ollama é usado internamente para embeddings bge-m3. O frontend
permanece em `https://segundochallenge.vercel.app`. O código dos agentes e os modelos
de voz não foram substituídos.

## Preparar o servidor

É necessário um servidor Linux com Docker Engine e Compose, armazenamento
persistente e acesso administrativo. O provedor e a máquina ainda precisam ser
definidos; estes arquivos não criam uma máquina nem contratam hospedagem.
Dimensione memória/CPU/disco considerando o Whisper large-v3-turbo, o modelo small,
o bge-m3 e os demais processos simultâneos. Verifique consumo e latência com a carga
real antes da apresentação. Não há garantia de execução em instâncias gratuitas.

1. Clone o repositório e selecione a branch `deploy/vercel`.
2. Aponte um domínio/subdomínio para o IP público da máquina. Libere as portas TCP
   80 e 443 e o acesso administrativo necessário. As portas 8000, 8001, 8002 e 11434
   não são publicadas por esta configuração.
3. Na raiz do repositório, execute:

   ```sh
   cp deploy/production.env.example .env.production.local
   ```

4. Edite o arquivo local com o domínio, email e chave do Gemini. Chaves ficam no
   servidor e fora do Git. Sem provedor LLM configurado, não considere o agente
   multiagente disponível só porque `/api/health` responde.
5. Confira a configuração sem imprimir as variáveis e inicie:

   ```sh
   docker compose --env-file .env.production.local -f compose.production.yml config --quiet
   docker compose --env-file .env.production.local -f compose.production.yml up -d --build
   docker compose --env-file .env.production.local -f compose.production.yml ps
   ```

O primeiro build baixa os modelos de voz; a primeira inicialização baixa o bge-m3
e indexa o corpus. O gateway pode responder 502 durante essa preparação. Aguarde
os serviços ficarem prontos. O Caddy obtém e renova o certificado HTTPS quando o
DNS e as portas estão configurados corretamente.

## Conectar a Vercel

Após validar os serviços, configure na Vercel, para Preview e Production:

```dotenv
BACKEND_URL=https://api.seu-dominio.com.br
STT_URL=https://api.seu-dominio.com.br
TTS_URL=https://api.seu-dominio.com.br
```

São URLs de base: não acrescente `/api/health`, `/docs` ou outros caminhos.
Use o domínio real, sem os exemplos acima. Faça um novo deploy da branch preparada
porque as URLs são consumidas no build do Next.js. O navegador continua acessando
somente `/api/*` no domínio do frontend.

## Validar a publicação

- GET `/api/health`: `status: ok`.
- GET `/api/assistant/status`: confira configuração real do agente, RAG e provedor.
- GET `/api/tts/health`: Piper pronto.
- GET `/api/stt/health`: os dois modelos faster-whisper prontos.
- No frontend publicado, envie uma dúvida e confira resposta e fontes; grave uma
  dúvida, revise e envie a transcrição; reproduza e repita uma resposta em áudio.
- Repita a verificação após reiniciar o servidor. Os volumes preservam o índice,
  as cotas e os modelos do Ollama. Faça backup dos volumes e do arquivo de ambiente.

Esses passos de produção ainda dependem de uma máquina e DNS reais. Validação de
configuração não substitui testes dos serviços em execução. Não use `down -v`
para atualizar, pois remove os volumes persistentes. Atualize com `git pull`,
`up -d --build` e valide novamente antes de promover o frontend para produção.

Referências: [Docker Compose em produção](https://docs.docker.com/compose/how-tos/production/),
[HTTPS automático do Caddy](https://caddyserver.com/docs/automatic-https).
