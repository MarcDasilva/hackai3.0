@echo off
rem Starts only the graph server, in its own window.
cd /d "%~dp0"
start "viz server" python viz_server.py %*
