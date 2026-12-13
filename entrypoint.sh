#!/bin/sh
set -e
mkdir -p /data /data/fila
chown app:app /data /data/fila
# A fila das campanhas usa caminhos relativos (.data/...): aponta para o volume persistente.
ln -sfn /data/fila /app/.data
exec runuser -u app -- python -m uvicorn app.main:app --host 0.0.0.0 --port 8080 --workers 1
