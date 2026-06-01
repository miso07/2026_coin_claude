#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
score_engine.py — 가중 점수 평가기 (1분봉 지표 + AI + 호가불균형)
xrp_scalper_v3 SignalScorer 기반.
"""


class SignalScorer:
    def __init__(self, cfg: dict):
        s = cfg.get("scoring", {})
        self.w_ai = s.get("weight_ai", 0.30)
        self.w_rsi = s.get("weight_rsi", 0.20)
        self.w_bb = s.get("weight_bb", 0.15)
        self.w_stoch = s.get("weight_stoch", 0.15)
        self.w_volume = s.get("weight_volume", 0.10)
        self.w_macd = s.get("weight_macd", 0.10)
        self.entry_threshold = s.get("entry_threshold", 0.68)
        self.min_ai_prob = s.get("min_ai_prob", 0.50)
        self.trend_penalty = s.get("trend_penalty", 0.15)
        self.obi_bonus = s.get("obi_bonus", 0.05)
        self.obi_threshold = s.get("obi_threshold", 0.35)
        self.require_uptrend = s.get("require_uptrend", True)
        self.uptrend_min_slope = s.get("uptrend_min_slope", -0.0005)
        self.ai_disabled = False
        # ── cis 순응매매(모멘텀/돌파) 옵션 ──
        self.mode = s.get("mode", "momentum")        # momentum(순응/돌파) | reversion(기존 눌림목)
        self.breakout_bonus = s.get("breakout_bonus", 0.05)   # 직전 N봉 고점 돌파 가점
        self.taker_bonus = s.get("taker_bonus", 0.05)         # 체결강도(공격적 매수) 가점
        self.taker_threshold = s.get("taker_threshold", 0.55) # 이 이상이면 매수세 우위
        self.taker_weak = s.get("taker_weak", 0.40)           # 이 이하이면 매도세 우위 → 감점

    def disable_ai(self):
        """OpenVINO 모델이 없을 때 호출. AI 가중치를 0으로 빼고 나머지 지표에
        비례 재분배하며, AI 최소확률 게이트도 해제한다. (난수 기반 시뮬레이션 AI가
        RSI/MACD를 재탕해 이중 계산되는 문제 방지)"""
        others = self.w_rsi + self.w_bb + self.w_stoch + self.w_volume + self.w_macd
        if others > 0 and self.w_ai > 0:
            scale = (others + self.w_ai) / others
            self.w_rsi *= scale
            self.w_bb *= scale
            self.w_stoch *= scale
            self.w_volume *= scale
            self.w_macd *= scale
        self.w_ai = 0.0
        self.min_ai_prob = 0.0
        self.ai_disabled = True

    # ── 개별 지표 0~1 정규화 ──
    @staticmethod
    def _ai(p):
        return 0.0 if p <= 0.40 else 1.0 if p >= 0.75 else (p - 0.40) / 0.35

    @staticmethod
    def _rsi(r):
        return 0.0 if r >= 55 else 1.0 if r <= 25 else (55 - r) / 30

    @staticmethod
    def _bb(b):
        return 0.0 if b >= 0.5 else 1.0 if b <= 0.0 else (0.5 - b) / 0.5

    @staticmethod
    def _stoch(k):
        return 0.0 if k >= 40 else 1.0 if k <= 15 else (40 - k) / 25

    @staticmethod
    def _volume(v, vsma):
        if vsma <= 0:
            return 0.5
        ratio = v / vsma
        return 0.0 if ratio < 0.5 else 1.0 if ratio >= 2.0 else (ratio - 0.5) / 1.5

    @staticmethod
    def _macd(m, sig, price):
        """가격 스케일 불변 MACD 점수. (m-sig)는 절대 가격단위라 코인마다 크기가
        달라지므로 가격으로 정규화한 비율로 평가한다."""
        if price <= 0:
            return 0.5
        diff_ratio = (m - sig) / price          # 가격 대비 MACD 히스토그램 비율
        return float(min(1.0, max(0.0, 0.5 + diff_ratio * 300)))

    # ── cis 순응매매(모멘텀/돌파)용 정규화: 강세를 선호, 과매도가 아니라 '오르는 것'을 산다 ──
    @staticmethod
    def _rsi_mom(r):
        """강세 추종: 52~68 강세구간 최강, 과매도(<45)·과매수(>80) 회피."""
        if r <= 45 or r >= 80:
            return 0.0
        if r < 58:
            return (r - 45) / 13.0          # 45→58 상승
        if r <= 68:
            return 1.0                      # 58~68 최강
        return max(0.0, (80 - r) / 12.0)    # 68→80 하강(과열 회피)

    @staticmethod
    def _bb_mom(b):
        """상단 돌파/상반부 선호(밴드워크)."""
        return float(min(1.0, max(0.0, (b - 0.4) / 0.5)))

    @staticmethod
    def _stoch_mom(k, d):
        """50 이상 + 골든크로스(k>d) 선호, 과열(90+) 감점."""
        base = min(1.0, (k - 50) / 30.0) if k >= 50 else 0.0   # 50→80
        if k >= 90:
            base *= 0.5
        cross = 0.2 if (d is not None and k > d) else 0.0
        return float(min(1.0, base + cross))

    def evaluate(self, prob, rsi, bb_position, stoch_k, volume, volume_sma,
                 macd, macd_signal, sma_slope=0.0, ob_imbalance=0.0,
                 threshold_override=None, price=0.0,
                 stoch_d=None, breakout=0.0, taker=None):
        """반환: (total_score, scores_dict, passed, detail).
        mode=momentum 이면 cis식 순응/돌파(강세 추종), reversion 이면 기존 눌림목."""
        # ── 추세 레짐 필터: 하락추세에서는 진입 차단(순응매매·낙하매수 방지) ──
        if self.require_uptrend and sma_slope < self.uptrend_min_slope:
            return 0.0, {}, False, f"하락추세 회피(기울기 {sma_slope*100:+.2f}%)"

        if self.mode == "momentum":
            scores = {
                "ai": self._ai(prob), "rsi": self._rsi_mom(rsi), "bb": self._bb_mom(bb_position),
                "stoch": self._stoch_mom(stoch_k, stoch_d), "volume": self._volume(volume, volume_sma),
                "macd": self._macd(macd, macd_signal, price),
            }
        else:
            scores = {
                "ai": self._ai(prob), "rsi": self._rsi(rsi), "bb": self._bb(bb_position),
                "stoch": self._stoch(stoch_k), "volume": self._volume(volume, volume_sma),
                "macd": self._macd(macd, macd_signal, price),
            }
        total = (scores["ai"] * self.w_ai + scores["rsi"] * self.w_rsi +
                 scores["bb"] * self.w_bb + scores["stoch"] * self.w_stoch +
                 scores["volume"] * self.w_volume + scores["macd"] * self.w_macd)

        if sma_slope < -0.001:
            total -= self.trend_penalty
            scores["trend"] = -self.trend_penalty
        else:
            scores["trend"] = 0.0

        # 호가 매수우위(板読み)
        scores["obi"] = 0.0
        if ob_imbalance >= self.obi_threshold:
            total += self.obi_bonus
            scores["obi"] = self.obi_bonus
        elif ob_imbalance <= -0.40:
            total -= 0.10
            scores["obi"] = -0.10

        # 직전 N봉 고점 돌파(모멘텀 모드 핵심: 신고가 매수)
        scores["brk"] = 0.0
        if self.mode == "momentum" and breakout:
            total += self.breakout_bonus
            scores["brk"] = self.breakout_bonus

        # 체결강도(공격적 매수/매도 비율) — 매수세 우위면 가점, 매도세 우위면 감점
        scores["taker"] = 0.0
        if taker is not None:
            if taker >= self.taker_threshold:
                total += self.taker_bonus
                scores["taker"] = self.taker_bonus
            elif taker <= self.taker_weak:
                total -= self.taker_bonus
                scores["taker"] = -self.taker_bonus

        thr = threshold_override if threshold_override is not None else self.entry_threshold

        if prob < self.min_ai_prob:
            return total, scores, False, f"AI최소미달({prob:.2f}<{self.min_ai_prob})"
        if total >= thr:
            tag = "순응" if self.mode == "momentum" else "역추세"
            detail = (f"[{tag}] 종합 {total:.2f}≥{thr:.2f} [AI{scores['ai']:.2f} RSI{scores['rsi']:.2f} "
                      f"BB{scores['bb']:.2f} K{scores['stoch']:.2f} "
                      f"V{scores['volume']:.2f} M{scores['macd']:.2f}"
                      f"{' 돌파+' if scores['brk'] > 0 else ''}"
                      f"{' 체결강+' if scores['taker'] > 0 else (' 체결약-' if scores['taker'] < 0 else '')}"
                      f"{' OBI+' if scores['obi'] > 0 else ''}{' 추세↓' if scores['trend'] < 0 else ''}]")
            return total, scores, True, detail
        return total, scores, False, f"점수부족({total:.2f}<{thr:.2f})"
