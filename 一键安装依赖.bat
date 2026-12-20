@echo off
chcp 936 >nul
cd /d "%~dp0"
py -3.13 --version >nul 2>nul
if errorlevel 1 goto :missing_py313
py -3.13 -c "import sys; sys.exit(0 if sys.version_info[:2] == (3, 13) else 1)" >nul 2>nul
if errorlevel 1 goto :missing_py313

py -3.13 -m pip install -r requirements.txt
if errorlevel 1 (
    echo 依赖安装失败，请检查网络或 Python 环境。
    pause
    exit /b 1
)
echo 依赖安装完成。
pause
exit /b 0

:missing_py313
echo 未找到 Python 3.13。本项目要求使用 Python 3.13.x（当前构建环境为 Python 3.13.5）。
echo 请安装 Python 3.13，并确认命令行中可执行 "py -3.13" 后重试。
pause
exit /b 1
