#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
strategy_planner.py — 리스크 모드 플래너 (장승 통합 대시보드의 LLM Planner 패널용)

· 규칙기반(기본): 현재 리스크 상태(급락/쿨다운/일일손익/골든아워)로 risk_mode 산출.
· LLM(옵션): config planner.use_llm=true 이고 .env LLM 키가 있으면 LLM에 시장요약을 보내
  동적 파라미터를 받는다. 실패 시 규칙기반으로 폴백.
플랜은 기본적으로 '표시(모니터링)'용이며, suspend_trading 만 안전 목적(진입 보류)으로 적용된다.
"""
import json
import time

import requests


class StrategyPlanner:
    def __init__(self, config):
        self.cfg = config
        p = config.get("planner", default={}) or {}
        self.use_llm = bool(p.get("use_llm", False))
        self.refresh_sec = float(p.get("refresh_sec", 60))
        # .env 의 LLM 자격(없으면 LLM 비활성)
        self.api_key = getattr(config, "llm_key", "") or ""
        self.base_url = getattr(config, "llm_base", "") or ""
        self.model = getattr(config, "llm_model", "") or ""
        self._last_llm = 0.0
        self._cached_plan = None

    # ── 규칙기반 플랜 ──
    def rule_plan(self, state: dict) -> dict:
        """state: {crash, cooldown, daily_loss_hit, golden_hour, daily_pnl,
                   max_concurrent, entry_threshold, best_sector}"""
        suspend = bool(state.get("crash") or state.get("cooldown") or state.get("daily_loss_hit"))
        if suspend:
            mode, comment = "conservative", "위험 신호(급락/쿨다운/손실한도) → 신규 진입 보류"
        elif state.get("golden_hour") and state.get("daily_pnl", 0) >= 0:
            mode, comment = "aggressive", "골든아워·당일 플러스 → 공격적"
        else:
            mode, comment = "neutral", "평시 운용"
        weights = {"대장": 1.0, "메이저": 1.0, "밈": 1.0, "AI": 1.0, "알트": 1.0}
        best = state.get("best_sector")
        if best in weights and mode != "conservative":
            weights[best] = 1.2  # 주도 테마 가중
        return {
            "risk_mode": mode,
            "max_concurrent": state.get("max_concurrent", 3),
            "buy_score_threshold": round(float(state.get("entry_threshold", 0.7)), 3),
            "sector_weights": weights,
            "suspend_trading": suspend,
            "comments": comment,
            "source": "rule",
        }

    # ── LLM 플랜(옵션) ──
    def _llm_plan(self, summary: dict):
        if not (self.api_key and self.base_url):
            return None
        sys_prompt = (
            "당신은 암호화폐 스캘핑 봇의 리스크 매니저입니다. 시장 상태가 주어지면 "
            "순수 JSON만 반환하세요(마크다운 금지). 형식: "
            '{"risk_mode":"aggressive|neutral|conservative","sector_weights":'
            '{"대장":1.0,"메이저":1.0,"밈":1.0,"AI":1.0,"알트":1.0},'
            '"suspend_trading":false,"comments":"이유"}. '
            "비트코인 급락 등 위험하면 conservative + suspend_trading=true 고려, "
            "핫한 테마 섹터 가중치는 1.2 이상으로."
        )
        payload = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": sys_prompt},
                {"role": "user", "content": f"현재 시장 상태: {json.dumps(summary, ensure_ascii=False)}"},
            ],
            "temperature": 0.2,
        }
        headers = {"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"}
        # 설정된 base_url(=/v1/gateway)을 그대로 호출. 혹시 404면 OpenAI 표준 경로로 폴백.
        base = self.base_url.rstrip("/")
        candidates = [base]
        if not base.endswith("/chat/completions"):
            candidates.append(base + "/chat/completions")
        resp = None
        for url in candidates:
            resp = requests.post(url, headers=headers, json=payload, timeout=10)
            if resp.status_code != 404:
                break
        resp.raise_for_status()
        content = resp.json()["choices"][0]["message"]["content"].strip()
        if content.startswith("```json"):
            content = content[7:-3]
        elif content.startswith("```"):
            content = content[3:-3]
        return json.loads(content)

    def get_plan(self, state: dict, summary: dict = None) -> dict:
        """규칙기반 플랜을 기본으로, use_llm 이면 주기적으로 LLM 결과를 병합."""
        base = self.rule_plan(state)
        if not self.use_llm:
            return base
        now = time.time()
        if self._cached_plan is None or now - self._last_llm >= self.refresh_sec:
            try:
                llm = self._llm_plan(summary or state)
                if isinstance(llm, dict):
                    base.update({k: v for k, v in llm.items() if v is not None})
                    base["source"] = "llm"
                self._cached_plan = base
                self._last_llm = now
            except Exception as e:
                base["comments"] = f"LLM 실패→규칙기반 ({e})"
                self._cached_plan = base
                self._last_llm = now
        return self._cached_plan or base
