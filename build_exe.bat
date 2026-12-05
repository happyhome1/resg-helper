@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo 正在使用 PyInstaller 打包独立单文件 EXE...
pyinstaller --clean --noconfirm resg_helper.spec
if errorlevel 1 (
    echo 打包失败，请检查上方错误信息！
    pause
    exit /b 1
)
echo.
echo 打包成功！独立 EXE 位于: %~dp0dist\RESG海克斯大乱斗助手.exe
pause
