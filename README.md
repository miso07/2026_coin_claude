0. 환경설정
pip install --upgrade pip  
python -m venv venv
./venv/Scripts/activate
pip install -r requirements.txt
python main.py

# Upbit Golden Hour Scalper v1

PyQt5 기반 **업비트(Upbit) 다중코인 골든아워 스캘핑 모니터 / 자동매매** 프로그램입니다.
키움 OpenAPI 주식 자동매매(골든아워 모니터)와 같은 구성을, `xrp_scalper_v3.py` / `xrp_scalper_v300.py`
의 전략 로직(가중 스코어 · ATR 동적손절 · 연쇄손실 방지 · 트레일링 스탑)을 그대로 가져와
**24시간 / 다중코인 / 09시 경마장** 환경에 맞게 재구성했습니다.

> ⚠️ 기본값은 **모의투자(paper)** 입니다. 실계좌 적용 전 반드시 모의로 충분히 검증하세요.
> 코인은 상한가·VI 같은 안전벨트가 없으므로 손절선을 -0.5%~-1%로 타이트하게 두고 기계적으로 대응합니다.

---

## 흐름

```
스캐너(전 마켓 티커 배치)
   → 등락률·24h거래대금·단기모멘텀으로 '대장 후보' 점수 랭킹
        ↓
상위 후보 1분봉 정밀 확인 (RSI·BB·Stoch·MACD·Volume·AI확률·호가불균형 가중 스코어)
        ↓
리스크 통과(동시보유·일일손실·쿨다운·급락) → 시장가 매수 → 포지션 등록
        ↓
보유 포지션 실시간 감시 → 동적 ATR 손절 / 트레일링 / 익절 / 타임아웃 → 시장가 매도
        ↓
SQLite 저장 + 텔레그램 알림 + GUI 실시간 갱신
```

---

## 파일 구조

```
upbit_golden_hour/
├── main.py             # PyQt5 메인 윈도우 (요약·스캐너·포지션·로그 탭, 시작/정지/청산)
├── config.py           # .env + config.yaml 통합 로더
├── config.yaml         # 전략 파라미터(유니버스/골든아워/스코어/청산/리스크)
├── upbit_api.py        # 업비트 클라이언트 (공개 REST 시세 + pyupbit 주문)
├── indicators.py       # 지표 계산(FeatureProcessor) + AI엔진(OpenVINO/시뮬레이터)
├── score_engine.py     # 가중 점수 평가기(SignalScorer)
├── risk_manager.py     # 일일손실/연쇄손실/급락/쿨다운 + 동적손절폭
├── scalping_worker.py  # 매매 엔진 QThread (스캔→진입→청산 루프)
├── sqlite_manager.py   # 거래/로그 SQLite 저장
├── chart_popup.py      # 종목 1분봉 종가/볼린저밴드 차트 팝업
├── alert_manager.py    # 텔레그램 알림(비동기 큐)
├── requirements.txt
├── .env.sample
├── install.bat / run.bat / check_env.bat
└── logs/               # SQLite DB 저장 위치
```

---

## 빠른 시작

```bat
REM 1) 패키지 설치
install.bat

REM 2) 환경변수 설정 (실거래/텔레그램 사용 시)
copy .env.sample .env
REM 메모장으로 .env 열어 UPBIT_ACCESS_KEY / UPBIT_SECRET_KEY / TELEGRAM_* 입력

REM 3) 환경 점검
check_env.bat

REM 4) 실행 (기본 모의투자)
run.bat
```

> 모의투자·시세 조회는 `pyupbit` 없이도 동작합니다(공개 REST 사용).
> 실거래(주문)에만 `pyupbit` 와 업비트 API 키가 필요합니다.

---

## 주요 설정 (config.yaml)

| 섹션 | 키 | 설명 |
|---|---|---|
| `mode` | `paper_trading` | true=모의 / false=실거래 |
| `universe` | `watch_markets` / `auto_top_n` | 감시 종목 수동 지정 또는 거래대금 상위 자동 |
| `golden_hour` | `windows` | 09:00–10:00(업비트 초기화), 22:30–24:00(미국장) 등 공격성 ↑ 구간 |
| `golden_hour` | `only_golden_hour` | true면 골든아워 외 신규 진입 금지 |
| `scanner` | `min_change_rate` / `min_trade_price_24h` | 후보 최소 등락률 / 최소 유동성 |
| `scoring` | `entry_threshold` / `min_ai_prob` | 진입 점수 임계값 / AI 최소확률 |
| `exit` | `stop_loss_min/max` | 동적 손절폭 범위(-0.5%~-1.0%) |
| `exit` | `trailing_stop_pct` / `max_hold_minutes` | 트레일링 폭 / 최대 보유시간 |
| `risk` | `per_trade_krw` / `max_concurrent` | 1회 진입금 / 동시 보유 종목 수 |
| `risk` | `max_daily_loss` / `target_daily_profit` | 일일 손실한도 / 목표달성 보존 중단 |

---

## GUI 구성

- **상단바**: 시계 · 모드(모의/실거래) · 골든아워 ON/OFF · 시작/정지
- **요약 패널**: 평가자산 · 누적수익률 · 당일손익 · 보유종목 · 거래수 · 승률 · 평가손익 · 현금
- **🔎 스캐너 탭**: 대장 후보 실시간 랭킹(현재가/전일대비/단기모멘텀/거래대금/스캔점수), 더블클릭 시 차트
- **💼 포지션 탭**: 보유 종목 수익률 실시간, 더블클릭 차트, 선택 종목 즉시 청산 버튼
- **📜 로그 탭**: 매수/매도/리스크/에러 이벤트 컬러 로그

---

## 텔레그램 알림

| 이벤트 | 아이콘 |
|---|---|
| 시작/종료 | 🚀 / 🛑 |
| 매수 | 🟢 |
| 익절 매도 | 💰 |
| 손절 매도 | 🛑 |
| 진입제한 | ⏸ |
| 급락 | 🚨 |
| 에러 | ❗ |

---

## 주식 vs 코인 차이 반영

| 항목 | 본 프로그램 반영 |
|---|---|
| 24시간 무장 | 골든아워 윈도우(09시 초기화·미국장)로 공격성 동적 조정, 새벽 저유동성 임계값 ↑ |
| 상하한가·VI 없음 | 손절 -0.5%~-1% 타이트, 5분 -5% 급락 감지 시 긴급청산·진입중단 |
| 거래세 없음 | 수수료 0.05%만 반영(`fee_rate`) |
| 고래 호가장난 | 호가 불균형(OBI) 가점/감점, 거래대금 유동성 필터 |

---

## 주의

- 반드시 **모의투자**로 충분히 검증 후 실계좌(`paper_trading: false`) 적용
- 업비트 API Rate Limit(초당 요청 제한)을 고려해 `auto_top_n`·`refresh_sec` 조정
- 투자 손실 책임은 사용자 본인에게 있습니다. (MIT License, 학습/연구 목적)
