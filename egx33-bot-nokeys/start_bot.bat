@echo off
REM ===================================================================
REM  محترف تداول EGX33 - الشريعة — مُشغّل سريع لويندوز
REM  بيشغّل الروبوت + الخادم، ويطبع العنوان اللي تكتبه في التطبيق.
REM ===================================================================
setlocal
cd /d "%~dp0"

where python >nul 2>nul
if %errorlevel%==0 (set PY=python) else (
  where py >nul 2>nul
  if %errorlevel%==0 (set PY=py) else (
    echo.
    echo [خطأ] Python مش موجود. نزّله من python.org (نسخة 3.10+) وثبّته مع خيار Add to PATH.
    pause
    exit /b 1
  )
)

echo.
echo  جاري تشغيل الروبوت...
echo.
%PY% -m egx33bot.cli serve

echo.
echo  لو الاتصال فشل على التليفون: تأكد ان الكمبيوتر والتليفون على نفس شبكة Wi-Fi، واسمح للمنفذ 8765 في الفايروول.
pause
