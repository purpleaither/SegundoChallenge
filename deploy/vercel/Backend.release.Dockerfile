# Imagem já construída e enviada pelo projeto; inclui código e modelos.
FROM vcr.vercel.com/tcc-3/segundochallenge-services/backend@sha256:6f604969bc097602d9d76b3373fffa961ec71578decb7045fab9c618c89cec36
COPY Back-end/multiagent_service.py /app/Back-end/multiagent_service.py
COPY sistema_multiagente/rag.py /app/sistema_multiagente/rag.py
