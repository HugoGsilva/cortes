@echo off
rem APOSENTADO em 12/12/2026: a fila roda no servidor (app/fila_vps.py). Rodar isto junto com o servidor POSTA EM DOBRO.
rem Use so em emergencia, com a fila do servidor desligada (python -m app.vps desativar) e depois de python -m app.vps baixar.
rem Sobe ate 4 clipes por rodada e no maximo 4 nas ultimas 24h POR CANAL (o "canal" de cada campanha), intercalando as campanhas do canal.
rem Cada canal tem login, teto e pausa proprios; eventos em .data\eventos.jsonl (ver `python -m app.yt painel campanhas\*.json`).
rem Rodado pelo Agendador de Tarefas do Windows (tarefa "cortes-fila", varias vezes ao dia;
rem quando um canal bate o limite diario, so ele pausa 24h em .data\fila_pausa_CANAL.json e as rodadas pulam esse canal).
rem Posts a cada 1,3h entre 10h e 23h (Nova York), intercalando campanhas.
cd /d "%~dp0.."
set PYTHONIOENCODING=utf-8
echo ===== %date% %time% >> .data\fila.log
"C:\Users\Hugo\AppData\Local\Programs\Python\Python312\python.exe" -m app.yt fila campanhas\allen.json campanhas\kameron.json campanhas\mumford.json campanhas\connor.json campanhas\colorblind.json campanhas\onestate.json --max 4 --max-24h 4 --a-cada 1.3 >> .data\fila.log 2>&1
