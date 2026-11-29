#!/bin/sh
set -e
mkdir -p /data
chown app:app /data
exec runuser -u app -- python -m uvicorn app.main:app --host 0.0.0.0 --port 8080 --workers 1
