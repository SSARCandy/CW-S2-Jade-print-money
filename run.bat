@echo off
rem 開啟設定介面（會跳出系統管理員權限的確認）。例：run.bat --target 500
start "" pythonw "%~dp0gui.py" %*
