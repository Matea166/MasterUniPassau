@echo off
setlocal
rem One-button reproduction for Windows (works from CMD and PowerShell).
rem macOS/Linux: use ./reproduce_all.sh
rem
rem   reproduce_all.bat                          full Table 6.2 grid
rem   PowerShell: $env:QUICK=1; .\reproduce_all.bat    headline configs only
rem   PowerShell: $env:FRESH=0; .\reproduce_all.bat    keep the DB volume
rem
rem The experiment sequence itself runs inside the container
rem (scripts/run_all.sh); this wrapper only drives Docker, so the pipeline
rem is identical on every platform. Configure the external IBM key in .env first.

cd /d "%~dp0"

if "%QUICK%"=="" set QUICK=0
if "%FRESH%"=="" set FRESH=1
set "COMPOSE_COMMAND=docker compose -f docker-compose.yml -f docker-compose.hardware.yml"

docker info >nul 2>&1
if errorlevel 1 (
    echo Docker is not running - start Docker Desktop first.
    exit /b 1
)

rem Validate before removing any existing containers or database volume.
%COMPOSE_COMMAND% config --quiet
if errorlevel 1 (
    echo Configure IBM_API_KEY_FILE in .env using .env.example before running.
    exit /b 1
)
set "IBM_KEY_PATH="
for /f "tokens=1,* delims==" %%A in ('%COMPOSE_COMMAND% config --environment') do if "%%A"=="IBM_API_KEY_FILE" set "IBM_KEY_PATH=%%B"
if not defined IBM_KEY_PATH (
    echo Configure IBM_API_KEY_FILE in .env before running.
    exit /b 1
)
if not exist "%IBM_KEY_PATH%" (
    echo IBM_API_KEY_FILE must point to an existing key file outside the repository.
    exit /b 1
)
for %%F in ("%IBM_KEY_PATH%") do if %%~zF EQU 0 (
    echo The IBM key file must not be empty.
    exit /b 1
)
type "%IBM_KEY_PATH%" >nul 2>&1
if errorlevel 1 (
    echo The IBM key file must be readable.
    exit /b 1
)

if "%FRESH%"=="1" (
    echo === Removing previous containers and database volume ===
    %COMPOSE_COMMAND% down -v --remove-orphans
    if errorlevel 1 exit /b 1
)

echo === Building self-contained images and starting services ===
%COMPOSE_COMMAND% up -d --build
if errorlevel 1 exit /b 1

%COMPOSE_COMMAND% exec -T -e QUICK=%QUICK% app bash scripts/run_all.sh
if errorlevel 1 exit /b 1

echo.
echo Done. All outputs are in .\results\.
echo Open .\results\index.html for the experiment report.
