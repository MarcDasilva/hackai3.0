@echo off
rem Starts the graph server and the crawl, each in its own window, plus one window per worker.
cd /d "%~dp0"
start "viz server" python viz_server.py
start "crawl" python crawl.py --windows %*
ping -n 3 127.0.0.1 >nul
start "" http://localhost:8000
