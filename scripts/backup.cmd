@echo off
rem Backup do estado da fila, que agora roda no servidor (cortes.hugogsilva.dev).
rem Copia publicados.json, eventos e o log do servidor para .data. NAO posta nada.
rem Rodado pela tarefa "cortes-fila" do Windows; se o PC estiver desligado, nada acontece e a fila segue no servidor.
cd /d "%~dp0.."
set PYTHONIOENCODING=utf-8
echo ===== %date% %time% >> .data\backup.log
"C:\Users\Hugo\AppData\Local\Programs\Python\Python312\python.exe" -m app.vps baixar >> .data\backup.log 2>&1
