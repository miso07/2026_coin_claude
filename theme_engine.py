#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
theme_engine.py — 코인 테마/섹터 분석 (순환매 감지)
티커 등락률을 섹터별로 평균내어 '주도 테마'를 찾는다. 장승 통합 대시보드의 Theme Engine 패널용.
섹터 분류는 하드코딩 기본맵 + config(theme.sector_map) 오버라이드.
"""

# 업비트 원화마켓 주요 코인 섹터 분류(대표값). 미분류는 '알트'로 처리.
DEFAULT_SECTOR_MAP = {
    "KRW-BTC": "대장",
    "KRW-ETH": "메이저", "KRW-SOL": "메이저", "KRW-XRP": "메이저",
    "KRW-ADA": "메이저", "KRW-BNB": "메이저", "KRW-TRX": "메이저",
    "KRW-DOGE": "밈", "KRW-SHIB": "밈", "KRW-PEPE": "밈",
    "KRW-BONK": "밈", "KRW-WIF": "밈", "KRW-FLOKI": "밈",
    "KRW-WLD": "AI", "KRW-FET": "AI", "KRW-AGIX": "AI",
    "KRW-RNDR": "AI", "KRW-RENDER": "AI", "KRW-TAO": "AI", "KRW-NEAR": "AI",
}


class ThemeEngine:
    def __init__(self, config=None):
        self.sector_map = dict(DEFAULT_SECTOR_MAP)
        # config 의 theme.sector_map 으로 보강/덮어쓰기
        try:
            override = (config.get("theme", "sector_map", default={}) if config else {}) or {}
            self.sector_map.update(override)
        except Exception:
            pass
        self.sector_weights = {"대장": 1.0, "메이저": 1.0, "밈": 1.0, "AI": 1.0, "알트": 1.0}

    def update_weights(self, weights: dict):
        for k, v in (weights or {}).items():
            if k in self.sector_weights:
                try:
                    self.sector_weights[k] = float(v)
                except (TypeError, ValueError):
                    pass

    def get_sector(self, market: str) -> str:
        return self.sector_map.get(market, "알트")

    def get_weight(self, market: str) -> float:
        return self.sector_weights.get(self.get_sector(market), 1.0)

    def analyze(self, change_by_market: dict) -> dict:
        """change_by_market: {market: signed_change_rate}. 섹터별 평균 등락률과 주도 테마 반환."""
        perf, cnt = {}, {}
        for market, rate in change_by_market.items():
            sec = self.get_sector(market)
            perf[sec] = perf.get(sec, 0.0) + float(rate or 0.0)
            cnt[sec] = cnt.get(sec, 0) + 1
        for s in perf:
            if cnt[s]:
                perf[s] /= cnt[s]
        best = max(perf.items(), key=lambda x: x[1], default=("-", 0.0))
        return {"sector_performance": perf, "best_sector": best[0], "best_sector_rate": best[1]}
