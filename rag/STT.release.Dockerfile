# Imagem já construída e enviada pelo projeto; inclui código e modelos.
FROM vcr.vercel.com/tcc-3/segundochallenge-services/stt@sha256:1a81e6e7b1e83e3476bf91d6e900a089bb28708866a150c40c6b4bf497c0850f

# Avoid reallocating two different models in a 2 GB production container.
ENV STT_SINGLE_MODEL=1 STT_MODEL=small STT_PREVIEW_MODEL=small STT_CPU_THREADS=2
