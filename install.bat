@echo off
chcp 65001 >nul
echo ============================================
echo  Upbit Golden Hour Scalper - 패키지 설치
echo ============================================
python --version
echo.
echo [*] 필수 패키지 설치 중...
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
echo.
echo [완료] 설치가 끝났습니다. run.bat 으로 실행하세요.
pause
