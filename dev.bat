@echo off
rem ============================================================
rem  dev.bat  -  wrapper for dev.ps1
rem
rem  Why this wrapper exists:
rem    Windows ships with ExecutionPolicy = Restricted, so running
rem    .\dev.ps1 is rejected outright (UnauthorizedAccess). This bat
rem    passes -ExecutionPolicy Bypass for THIS invocation only and
rem    never touches the system-wide setting.
rem
rem  This file is intentionally ASCII-only. cmd.exe parses batch
rem  files using the active code page (cp936 on zh-CN), and UTF-8
rem  multi-byte characters make its byte offset desync, which shreds
rem  the following lines. Chinese docs live in dev.ps1 (UTF-8 BOM),
rem  which PowerShell reads correctly.
rem
rem  Usage is identical to dev.ps1:
rem    dev.bat start
rem    dev.bat start -Port 8000 -WithEdge
rem    dev.bat stop
rem    dev.bat status
rem    dev.bat restart
rem    dev.bat logs
rem ============================================================

chcp 65001 >nul

powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0dev.ps1" %*
exit /b %ERRORLEVEL%
