@echo off
chcp 65001 >nul
cd /d %~dp0
echo ============================================
echo  환경 점검
echo ============================================
python --version
echo.
for %%P in (PyQt5 pandas numpy yaml dotenv requests) do (
    python -c "import %%P; print('[OK] %%P')" 2>nul || echo [누락] %%P
)
python -c "import PyQt5.QtChart; print('[OK] PyQtChart')" 2>nul || echo [누락] PyQtChart
python -c "import pyupbit; print('[OK] pyupbit (실거래용)')" 2>nul || echo [선택] pyupbit 미설치 - 모의투자/시세는 동작
python -c "import sklearn; print('[OK] scikit-learn (AI입력)')" 2>nul || echo [선택] scikit-learn 미설치 - AI 시뮬레이터로 동작
echo.
if exist .env (echo [OK] .env 존재) else (echo [확인] .env 없음 - .env.sample 복사 필요)
if exist config.yaml (echo [OK] config.yaml 존재) else (echo [누락] config.yaml)
echo.
pause
