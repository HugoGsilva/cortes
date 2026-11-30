# Cortes

Dois jeitos de alimentar a fila, na VPS, um vídeo por vez.

**Canais (automático).** Você vincula canais da Twitch pelo nome. A cada hora (`POLL_MINUTES`) o sistema lista os clipes mais vistos das últimas 24h de cada canal, pega até o limite diário do canal (clipes por dia e mínimo de views, editáveis no painel; só clipes de 10 a 60 s), baixa, legenda e deixa vertical. Os prontos entram na grade e sobem no YouTube como públicos, sem notificar inscritos, com crédito ao streamer e link do clipe original na descrição. Um post a cada `POST_INTERVAL_MINUTES` (75), das `POST_START_HOUR` (8h) às `POST_END_HOUR` (23h) no fuso `POST_TIMEZONE`: 12 por dia. Mais vistos primeiro, sem repetir canal seguido. Clipe que passa `STALE_DAYS` (3) sem postar sai da grade.

**VOD ou arquivo (manual).** O ffmpeg abre janelas de cerca de 50 segundos nas pausas, o faster-whisper `small` em CPU int8 legenda em português, e o clipe sai em 720×1280. Os clipes ficam na Fila para baixar ou postar à mão (não listado).

Limites de propósito: 2 threads, um vídeo manual por vez (passa na frente dos clipes automáticos), no máximo 80 clipes por VOD, upload até 1500 MB. O arquivo original é apagado quando os clipes ficam prontos. Clipes somem 48 horas depois, menos os que ainda esperam postagem na grade.

O repositório é público para o Dokploy clonar sem chave. O token de acesso fica só na variável `TOKEN` do servidor.
