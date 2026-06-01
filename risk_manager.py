#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
risk_manager.py — 일일손실/연쇄손실/급락/쿨다운 통제
xrp_scalper_v3 RiskManager + 동적 손절폭 계산 통합.
"""
import time
from collections import deque
from datetime import datetime, timedelta

import numpy as np


class RiskManager:
    def __init__(self, cfg: dict, logger=None):
        self.log = logger or (lambda *a, **k: None)
        r = cfg.get("risk", {})
        e = cfg.get("exit", {})

        self.per_trade_krw = r.get("per_trade_krw", 200000)
        self.position_size_pct = r.get("position_size_pct", 1.0)
        self.max_concurrent = r.get("max_concurrent", 3)
        self.max_daily_loss = r.get("max_daily_loss", -0.03)
        self.target_daily_profit = r.get("target_daily_profit", 0.02)
        self.max_daily_trades = r.get("max_daily_trades", 60)
        self.max_consecutive_losses = r.get("max_consecutive_losses", 5)
        self.cooldown_minutes = r.get("cooldown_minutes", 30)
        self.stoploss_cooldown_base = r.get("stoploss_cooldown_minutes", 3)
        self.crash_detection_pct = r.get("crash_detection_pct", -0.05)
        self.crash_pause_minutes = r.get("crash_pause_minutes", 30)

        # 동적 손절폭
        self.use_dynamic_sl = e.get("dynamic_stoploss", True)
        self.sl_atr_mult = e.get("stoploss_atr_multiplier", 1.2)
        self.sl_min = e.get("stop_loss_min", -0.005)
        self.sl_max = e.get("stop_loss_max", -0.010)
        self.sl_fixed = e.get("stop_loss", -0.007)

        self.daily_pnl = 0.0
        self.daily_trades = 0
        self.consecutive_losses = 0
        self.cooldown_until = None
        self.crash_pause_until = None
        self.stoploss_cooldown_until = None
        self.last_reset = datetime.now().date()
        # 마켓별 급락 감시
        self._price_hist = {}

    def reset_daily(self):
        today = datetime.now().date()
        if today != self.last_reset:
            self.log(f"📅 일일 리셋 (이전 PnL {self.daily_pnl:+.2%})")
            self.daily_pnl = 0.0
            self.daily_trades = 0
            self.last_reset = today

    def dynamic_stoploss(self, atr_ratio: float) -> float:
        if not self.use_dynamic_sl:
            return self.sl_fixed
        sl = -self.sl_atr_mult * atr_ratio
        return float(np.clip(sl, self.sl_max, self.sl_min))

    def record_trade(self, profit_pct: float):
        self.daily_pnl += profit_pct
        self.daily_trades += 1
        if profit_pct < 0:
            self.consecutive_losses += 1
            wait = min(self.stoploss_cooldown_base * self.consecutive_losses, 30)
            self.stoploss_cooldown_until = datetime.now() + timedelta(minutes=wait)
            self.log(f"⏳ 손절 쿨다운 {wait}분 (연속 {self.consecutive_losses}회)")
            if self.consecutive_losses >= self.max_consecutive_losses:
                self.cooldown_until = datetime.now() + timedelta(minutes=self.cooldown_minutes)
                self.log(f"⚠️ 연속 {self.consecutive_losses}회 손실 → {self.cooldown_minutes}분 셧다운")
        else:
            self.consecutive_losses = 0
            self.stoploss_cooldown_until = None

    def check_crash(self, market: str, price: float) -> bool:
        hist = self._price_hist.setdefault(market, deque(maxlen=120))
        hist.append((time.time(), price))
        if len(hist) < 10:
            return False
        t0, p0 = hist[0]
        if time.time() - t0 > 300 and p0 > 0:
            change = (price - p0) / p0
            if change <= self.crash_detection_pct:
                self.crash_pause_until = datetime.now() + timedelta(minutes=self.crash_pause_minutes)
                self.log(f"🚨 {market} 급락 감지 {change:+.2%} → {self.crash_pause_minutes}분 진입중단")
                return True
        return False

    def can_open(self) -> tuple:
        """신규 진입 허용 여부. (bool, reason)"""
        self.reset_daily()
        now = datetime.now()
        if self.daily_pnl <= self.max_daily_loss:
            return False, f"일일 손실한도 도달 ({self.daily_pnl:+.2%})"
        if self.daily_pnl >= self.target_daily_profit:
            return False, f"일일 목표 달성·보존 ({self.daily_pnl:+.2%})"
        if self.daily_trades >= self.max_daily_trades:
            return False, f"일일 거래한도 ({self.daily_trades}회)"
        if self.cooldown_until and now < self.cooldown_until:
            return False, f"연속손실 쿨다운 ({int((self.cooldown_until-now).total_seconds()//60)+1}분)"
        if self.crash_pause_until and now < self.crash_pause_until:
            return False, f"급락 안전대기 ({int((self.crash_pause_until-now).total_seconds()//60)+1}분)"
        if self.stoploss_cooldown_until and now < self.stoploss_cooldown_until:
            return False, f"손절 쿨다운 ({int((self.stoploss_cooldown_until-now).total_seconds()//60)+1}분)"
        return True, "OK"
