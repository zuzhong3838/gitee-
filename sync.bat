@echo off
REM ============================================================
REM  sync.bat — 双击这个文件就能自动同步到 Gitee
REM ============================================================
REM  适合：
REM    1. 手动双击
REM    2. Windows 任务计划程序定时调
REM  行为：
REM    - 有变更 → git add + commit + push
REM    - 无变更 → 直接退出
REM ============================================================

cd /d "%~dp0"
.venv\Scripts\python.exe sync.py
pause
