#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
config.py — .env + config.yaml 통합 설정 로더
"""
import os
from pathlib import Path

import yaml
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent


class Config:
    """config.yaml(전략) + .env(자격증명/오버라이드)를 통합한 전역 설정 객체."""

    def __init__(self, config_path: str = "config.yaml"):
        # .env 는 프로젝트 폴더 또는 상위 폴더(D:\2026_코인거래\.env) 모두 탐색
        for env_path in (BASE_DIR / ".env", BASE_DIR.parent / ".env"):
            if env_path.exists():
                load_dotenv(env_path)
                break
        else:
            load_dotenv()

        cfg_file = Path(config_path)
        if not cfg_file.is_absolute():
            cfg_file = BASE_DIR / cfg_file
        with open(cfg_file, "r", encoding="utf-8") as f:
            self.data = yaml.safe_load(f) or {}

        # ── .env 오버라이드 ──
        self.upbit_access = os.getenv("UPBIT_ACCESS_KEY", "")
        self.upbit_secret = os.getenv("UPBIT_SECRET_KEY", "")
        self.tg_token = os.getenv("TELEGRAM_BOT_TOKEN") or os.getenv("TEL_TOKEN") or ""
        self.tg_chat_id = os.getenv("TELEGRAM_CHAT_ID") or os.getenv("TEL_ID") or ""
        # 텔레그램 전송 on/off 토글(.env: TELEGRAM). 미설정 시 기본 켜짐(true).
        tg_flag = os.getenv("TELEGRAM")
        self.tg_enabled = True if tg_flag is None else tg_flag.strip().lower() in ("1", "true", "yes", "on")
        # LLM 자격(전략 플래너 옵션용)
        self.llm_key = os.getenv("LLM_API_KEY", "")
        self.llm_base = os.getenv("LLM_BASE_URL", "")
        self.llm_model = os.getenv("LLM_MODEL", "")

        env_paper = os.getenv("PAPER_TRADING")
        if env_paper is not None:
            self.data.setdefault("mode", {})["paper_trading"] = env_paper.lower() in ("1", "true", "yes")

        # ── 매매 예산(.env: TRADE_BUDGET_KRW, 기본 5만원) ──
        # 이 시스템이 신규 매수에 투입할 수 있는 총 한도. HTS 등 외부 보유분과
        # 무관하게, 여기서 매수한 포지션들의 누적 투자금을 이 금액으로 제한한다.
        self.trade_budget = self._read_budget(default=50000.0)
        mode = self.data.setdefault("mode", {})
        mode["max_total_investment"] = self.trade_budget   # 전체 투입 상한 = 예산
        mode["initial_balance"] = self.trade_budget        # 모의투자 시작 자본도 예산에 맞춤
        risk = self.data.setdefault("risk", {})
        per_trade = float(risk.get("per_trade_krw", 200000))
        # 1회 매수 = min(설정값, 예산÷동시보유수) 로 예산을 분산 → max_concurrent 종목까지 실제 분산 매수.
        # 단 최소주문금액 이상은 보장하고, 예산은 넘지 않게 한다.
        max_conc = max(1, int(risk.get("max_concurrent", 3)))
        min_order = float(self.data.get("exchange", {}).get("min_order_krw", 5000))
        per_trade = min(per_trade, self.trade_budget / max_conc)
        per_trade = max(per_trade, min_order)           # 최소주문 보장
        risk["per_trade_krw"] = min(per_trade, self.trade_budget)  # 예산 초과 금지

    @staticmethod
    def _read_budget(default: float) -> float:
        raw = os.getenv("TRADE_BUDGET_KRW")
        if raw is None or raw.strip() == "":
            return default
        try:
            val = float(raw.replace(",", "").strip())
        except ValueError:
            return default
        return val if val > 0 else default

    # ── 편의 접근자 ──
    def get(self, *keys, default=None):
        node = self.data
        for k in keys:
            if not isinstance(node, dict) or k not in node:
                return default
            node = node[k]
        return node

    @property
    def paper(self) -> bool:
        return bool(self.get("mode", "paper_trading", default=True))

    @property
    def db_path(self) -> str:
        p = self.get("logging", "db_path", default="logs/upbit_scalper.db")
        path = Path(p)
        if not path.is_absolute():
            path = BASE_DIR / path
        path.parent.mkdir(parents=True, exist_ok=True)
        return str(path)

    def has_telegram(self) -> bool:
        """텔레그램 전송 가능 여부 = 토큰·챗ID 존재 AND .env TELEGRAM 토글 켜짐."""
        return bool(self.tg_token and self.tg_chat_id and self.tg_enabled)

    def has_upbit_keys(self) -> bool:
        return bool(self.upbit_access and self.upbit_secret)
