# Experimento Whisper Medium

Branch experimental, sem deploy ou alterações no projeto de produção. O Dockerfile usa Medium por padrão, com um único modelo INT8 residente para prévia e final, busca de 3 e 5 hipóteses respectivamente. Small reproduz a configuração publicada em 12/12/2026 (prévia com beam 1, sem timestamps e sem condicionamento de texto anterior).

O workflow compara os mesmos nove áudios sintéticos em português (Piper, eSpeak, uma amostra com ruído). Registra WER agregado por modo, latência mediana e P95, resposta inicial, silêncio, pico de memória do container e teste real de ditado no navegador. Limites de 2 GiB e dois núcleos aproximam a hospedagem, não reproduzem sua rede nem garantem compatibilidade na Vercel. O modelo Medium só é aprovado no experimento se melhorar WER sem regressão em nenhum modo, não sofrer OOM, mantiver prévia P95 até seis segundos, final até doze segundos e primeiro texto na caixa em até seis segundos. O envio deve habilitar imediatamente ao aparecer texto.

Não há uso de áudio pessoal, API externa de reconhecimento, token Vercel ou publicação automática. Os artefatos e o resumo do Actions registram resultados e falhas.
