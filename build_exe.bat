@echo off
cd /d "%~dp0"
py -3 -m PyInstaller --onefile --windowed --clean --noconfirm --icon "app.ico" --add-data "app.ico;." --name "MailOTPReader" "app.py"
rmdir /s /q build 2>nul
del /f /q MailOTPReader.spec 2>nul
echo.
echo Готово: %~dp0dist\MailOTPReader.exe
pause
