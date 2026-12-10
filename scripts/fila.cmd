@echo off
rem Sobe os clipes pendentes de todas as campanhas ate o limite diario do YouTube (~10/dia).
rem Rodado pelo Agendador de Tarefas do Windows (tarefa "cortes-fila", varias vezes ao dia;
rem quando o YouTube recusa por limite, o comando para sozinho e tenta de novo na proxima).
rem Posts a cada 1,3h entre 10h e 23h (Nova York), intercalando campanhas.
cd /d "%~dp0.."
set PYTHONIOENCODING=utf-8
echo ===== %date% %time% >> .data\fila.log
"C:\Users\Hugo\AppData\Local\Programs\Python\Python312\python.exe" -m app.yt fila campanhas\allen.json campanhas\kameron.json campanhas\mumford.json --max 10 --a-cada 1.3 >> .data\fila.log 2>&1
