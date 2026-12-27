@echo off
setlocal EnableExtensions

for %%I in ("%~dp0..") do set "PROJECT_DIR=%%~fI"

if exist "%PROJECT_DIR%\.env" (
    for /f "usebackq tokens=1,* delims==" %%A in ("%PROJECT_DIR%\.env") do (
        if /i "%%A"=="PROJECT_DIR" set "PROJECT_DIR=%%~B"
        if /i "%%A"=="PYTHON_EXE" set "PYTHON_EXE=%%~B"
    )
)
if not defined PYTHON_EXE set "PYTHON_EXE=%PROJECT_DIR%\.venv\Scripts\python.exe"

cd /d "%PROJECT_DIR%"
if not exist logs mkdir logs
set PYTHONUTF8=1

echo ==== [%date% %time%] Start RentFinderDaily (2-room: config.yaml) ==== >> logs\task_scheduler.log
"%PYTHON_EXE%" -m src.main --config config.yaml >> logs\task_scheduler.log 2>&1
set EXIT_MAIN=%errorlevel%
echo ==== [%date% %time%] End 2-room (exit=%EXIT_MAIN%) ==== >> logs\task_scheduler.log

echo ==== [%date% %time%] Start RentFinderDaily (1-room suite: config.suite.yaml) ==== >> logs\task_scheduler.log
"%PYTHON_EXE%" -m src.main --config config.suite.yaml >> logs\task_scheduler.log 2>&1
set EXIT_SUITE=%errorlevel%
echo ==== [%date% %time%] End 1-room suite (exit=%EXIT_SUITE%) ==== >> logs\task_scheduler.log

if not "%EXIT_MAIN%"=="0" exit /b %EXIT_MAIN%
exit /b %EXIT_SUITE%
