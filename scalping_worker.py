#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
scalping_worker.py — 업비트 다중코인 골든아워 스캘핑 엔진 (QThread)

루프 1회:
  1) 스캐너  : 전 마켓 티커 배치 → 등락률/거래대금/단기모멘텀으로 '대장' 후보 랭킹
  2) 청산감시: 보유 포지션별 1분봉 → 동적손절/트레일링/익절/타임아웃 검사 → 매도
  3) 진입    : 리스크 통과 시 상위 후보의 1분봉 정밀점수 확인 → 매수
모든 UI 갱신은 pyqtSignal 로 전달(스레드 안전).
"""
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime

from PyQt5.QtCore import QThread, pyqtSignal

from indicators import FeatureProcessor, AIEngine
from score_engine import SignalScorer
from risk_manager import RiskManager
from theme_engine import ThemeEngine
from strategy_planner import StrategyPlanner


@dataclass
class Position:
    market: str
    buy_price: float
    units: float
    invested: float
    buy_time: datetime
    atr_ratio: float
    highest: float = 0.0
    reason: str = ""

    def profit_pct(self, price: float) -> float:
        return (price - self.buy_price) / self.buy_price if self.buy_price else 0.0


def _in_window(now_str: str, windows) -> bool:
    for w in windows or []:
        parts = w.replace("24:00", "23:59").split("-")
        if len(parts) == 2 and parts[0] <= now_str <= parts[1]:
            return True
    return False


class ScalpingWorker(QThread):
    sig_log = pyqtSignal(str, str)          # (level, message)
    sig_scanner = pyqtSignal(list)          # 스캐너 랭킹 rows
    sig_positions = pyqtSignal(list)        # 보유 포지션 rows
    sig_status = pyqtSignal(dict)           # 요약 통계
    sig_trade = pyqtSignal(dict)            # 체결 이벤트
    sig_dashboard = pyqtSignal(dict)        # 장승 통합 대시보드(테마/플래너/패턴/ATR)

    def __init__(self, cfg, client, alert, db, parent=None):
        super().__init__(parent)
        self.cfg = cfg
        self.client = client
        self.alert = alert
        self.db = db

        self.processor = FeatureProcessor()
        self.scorer = SignalScorer(cfg.data)
        self.ai = AIEngine(
            cfg.get("ai", "model_xml", default="model.xml"),
            cfg.get("ai", "use_openvino", default=False),
            logger=lambda m: self.log(m),
        )
        # 실제 모델이 없으면(시뮬레이터 폴백) AI 가중치를 빼고 지표로 재분배 → 난수 이중계산 제거
        self.ai_enabled = not self.ai.fallback
        if not self.ai_enabled:
            self.scorer.disable_ai()
        self.risk = RiskManager(cfg.data, logger=lambda m: self.log(m))

        # 장승 통합 대시보드 엔진
        self.theme = ThemeEngine(cfg)
        self.planner = StrategyPlanner(cfg)
        self.planner_apply_suspend = bool(cfg.get("planner", "apply_suspend", default=True))
        self._pattern_events: list[str] = []   # 최근 눌림목/급락/돌파 이벤트(대시보드용)
        self._last_plan = None

        # ── cis 순응/돌파 + 체결강도 옵션 ──
        scoring_cfg = cfg.get("scoring", default={})
        self.entry_mode = scoring_cfg.get("mode", "momentum")
        self.breakout_lookback = int(scoring_cfg.get("breakout_lookback", 20))
        self.taker_flow_enabled = scoring_cfg.get("taker_flow_enabled", True)
        self.taker_ticks = int(scoring_cfg.get("taker_ticks", 50))

        sc = cfg.get("scanner", default={})
        self.refresh_sec = sc.get("refresh_sec", 3)
        self.momentum_lookback = sc.get("momentum_lookback_sec", 60)
        self.min_change_rate = sc.get("min_change_rate", 0.005)
        self.min_trade_price = sc.get("min_trade_price_24h", 5.0e9)
        self.top_candidates = sc.get("top_candidates", 5)

        gh = cfg.get("golden_hour", default={})
        self.gh_enabled = gh.get("enabled", True)
        self.gh_windows = gh.get("windows", [])
        self.gh_relax = gh.get("threshold_relax", 0.05)
        self.gh_only = gh.get("only_golden_hour", False)
        self.low_liq_hours = cfg.get("schedule", "low_liquidity_hours", default=[])

        ex = cfg.get("exit", default={})
        # 왕복 비용(매수+매도 수수료 + 양방향 슬리피지) — 익절 임계에 더해 '실현 후 순익' 보장
        fee_rate = cfg.get("exchange", "fee_rate", default=0.0005)
        slip_rate = cfg.get("exchange", "slippage_rate", default=0.0005)
        self.round_trip_cost = 2 * (fee_rate + slip_rate)
        self.fee_aware = ex.get("fee_aware_exits", True)
        cost = self.round_trip_cost if self.fee_aware else 0.0
        self.take_profit = ex.get("take_profit", 0.005) + cost
        self.strong_tp = ex.get("strong_take_profit", 0.015) + cost
        self.trailing_on = ex.get("trailing_stop", True)
        self.trailing_pct = ex.get("trailing_stop_pct", 0.004)
        self.max_hold_min = ex.get("max_hold_minutes", 30)
        self.rsi_ob = ex.get("rsi_overbought", 70)
        self.mfi_ob = ex.get("mfi_overbought", 80)
        self.ai_weak = ex.get("ai_weakening", 0.50)
        self.def_ai = ex.get("defensive_ai_low", 0.40)
        self.def_rsi = ex.get("defensive_rsi_high", 75)
        self.ext_ai = ex.get("extreme_ai_low", 0.30)
        self.ext_rsi = ex.get("extreme_rsi_high", 85)
        self.lookback = cfg.get("ai", "lookback_window", default=60)

        self.per_trade_krw = self.risk.per_trade_krw
        self.max_concurrent = self.risk.max_concurrent

        # 자본/포지션 상태
        self.paper = cfg.paper
        self.balance = float(cfg.get("mode", "initial_balance", default=1000000))
        self.initial_balance = self.balance
        self.max_total = float(cfg.get("mode", "max_total_investment", default=1000000))
        self.positions: dict[str, Position] = {}

        # 통계
        self.total_trades = 0
        self.wins = 0
        self.losses = 0
        self.realized_pnl = 0.0

        # 스캐너 단기모멘텀용 가격 이력
        self._mom_hist: dict[str, list] = {}
        self._universe: list[str] = []
        self._running = False
        self._last_health = 0

        # 수동 청산 요청 큐(GUI 스레드 → 워커 스레드). 매도는 워커 스레드에서만 실행해
        # 자동청산과의 동시 호출(이중매도)을 원천 차단한다.
        self._close_requests: list[str] = []
        self._close_lock = threading.Lock()
        self._mode = "paper" if self.paper else "live"

    # ── 로그 helper ──
    def log(self, message: str, level: str = "INFO"):
        self.sig_log.emit(level, message)
        try:
            self.db.log_event(level, message)
        except Exception:
            pass

    def stop(self):
        self._running = False

    def request_close(self, market: str):
        """GUI 스레드에서 호출하는 수동 청산 요청. 실제 매도는 워커 루프가 처리한다."""
        with self._close_lock:
            if market not in self._close_requests:
                self._close_requests.append(market)

    def _drain_close_requests(self, price_map):
        """대기 중인 수동 청산 요청을 워커 스레드에서 처리."""
        with self._close_lock:
            pending = self._close_requests[:]
            self._close_requests.clear()
        for market in pending:
            pos = self.positions.get(market)
            if pos:
                price = price_map.get(market) or self.client.get_price(market) or pos.buy_price
                self._sell(pos, price, "수동 청산")

    # ─────────────── 일일 리스크 통계 영속화 ───────────────
    def _restore_daily_stats(self):
        """같은 날짜의 일일 통계(손실/거래수/연속손실)를 복원해, 재시작으로 손실한도가
        리셋되는 것을 막는다. 모드(paper/live)별로 분리."""
        today = datetime.now().date().isoformat()
        try:
            row = self.db.load_daily_stats(today, self._mode)
        except Exception:
            return
        if not row:
            return
        self.risk.daily_pnl = float(row["daily_pnl"] or 0)
        self.risk.daily_trades = int(row["daily_trades"] or 0)
        self.risk.consecutive_losses = int(row["consecutive_losses"] or 0)
        self.risk.last_reset = datetime.now().date()
        self.log(f"♻️ 당일 리스크 통계 복원 (손익 {self.risk.daily_pnl:+.2%}, "
                 f"거래 {self.risk.daily_trades}회, 연속손실 {self.risk.consecutive_losses})")

    def _persist_daily_stats(self):
        today = datetime.now().date().isoformat()
        try:
            self.db.save_daily_stats(today, self._mode, self.risk.daily_pnl,
                                     self.risk.daily_trades, self.risk.consecutive_losses)
        except Exception:
            pass

    # ─────────────── 유니버스 ───────────────
    def _resolve_universe(self):
        u = self.cfg.get("universe", default={})
        watch = u.get("watch_markets") or []
        exclude = set(u.get("exclude") or [])
        if watch:
            self._universe = [m for m in watch if m not in exclude]
            self.log(f"📋 감시 유니버스 {len(self._universe)}종목 (수동 지정)")
            return
        # 자동: 거래대금 상위 N
        markets = self.client.get_krw_markets()
        tickers = self.client.get_tickers(markets)
        ranked = sorted(tickers.values(),
                        key=lambda t: t.get("acc_trade_price_24h", 0), reverse=True)
        top_n = u.get("auto_top_n", 25)
        self._universe = [t["market"] for t in ranked
                          if t["market"] not in exclude][:top_n]
        self.log(f"📋 감시 유니버스 자동선정 {len(self._universe)}종목 (거래대금 상위)")

    # ─────────────── 골든아워 ───────────────
    def _golden_hour(self) -> bool:
        if not self.gh_enabled:
            return False
        return _in_window(datetime.now().strftime("%H:%M"), self.gh_windows)

    def _low_liquidity(self) -> bool:
        return _in_window(datetime.now().strftime("%H:%M"), self.low_liq_hours)

    def _effective_threshold(self) -> float:
        thr = self.scorer.entry_threshold
        if self._golden_hour():
            thr -= self.gh_relax
        if self._low_liquidity():
            thr += 0.10
        return thr

    # ─────────────── 스캐너 ───────────────
    def _scan(self):
        """티커 배치로 대장 후보 랭킹. 반환: 정렬된 후보 리스트."""
        tickers = self.client.get_tickers(self._universe)
        now = time.time()
        rows = []
        for mk, t in tickers.items():
            price = float(t.get("trade_price", 0) or 0)
            change = float(t.get("signed_change_rate", 0) or 0)
            trade_price_24h = float(t.get("acc_trade_price_24h", 0) or 0)

            # 단기 모멘텀(최근 momentum_lookback 초간 변화율)
            hist = self._mom_hist.setdefault(mk, [])
            hist.append((now, price))
            cutoff = now - self.momentum_lookback
            while hist and hist[0][0] < cutoff:
                hist.pop(0)
            mom = 0.0
            if len(hist) >= 2 and hist[0][1] > 0:
                mom = (price - hist[0][1]) / hist[0][1]

            # 대장 스코어: 단기모멘텀 + 일중등락 + 거래대금(로그 정규화)
            liq = min(1.0, trade_price_24h / max(self.min_trade_price, 1)) if self.min_trade_price else 0
            scan_score = mom * 100 * 0.6 + change * 100 * 0.25 + liq * 0.15
            rows.append({
                "market": mk, "price": price, "change": change,
                "momentum": mom, "trade_price_24h": trade_price_24h,
                "scan_score": scan_score, "held": mk in self.positions,
            })

        rows.sort(key=lambda r: r["scan_score"], reverse=True)
        self.sig_scanner.emit(rows[:30])
        return rows

    def _candidates(self, rows):
        out = []
        for r in rows:
            if r["held"]:
                continue
            if r["change"] < self.min_change_rate:
                continue
            if r["trade_price_24h"] < self.min_trade_price:
                continue
            out.append(r)
            if len(out) >= self.top_candidates:
                break
        return out

    # ─────────────── 진입 정밀확인 ───────────────
    def _confirm_and_buy(self, market):
        df = self.client.get_ohlcv(market, count=200)
        if df is None or len(df) < self.lookback + 31:
            return False
        df = self.processor.add_indicators(df)
        sig = df.iloc[-2]                      # 신호: 마지막으로 '닫힌' 봉(리페인팅 방지)
        price = float(df.iloc[-1]["close"])    # 체결 기준가는 현재(형성중) 가격
        atr = float(sig["atr"])
        atr_ratio = atr / price if price > 0 else 0.003
        if atr_ratio > 0.05:
            return False  # 극단 변동성 차단

        # 호가 불균형
        ob = self.client.get_orderbook(market)
        obi = 0.0
        if ob["bids"] and ob["asks"]:
            bid = sum(b[1] for b in ob["bids"][:5])
            ask = sum(a[1] for a in ob["asks"][:5])
            if bid + ask > 0:
                obi = (bid - ask) / (bid + ask)

        ai_input = self.processor.prepare_input(df.iloc[:-1], self.lookback)
        prob = self.ai.predict(ai_input, sig)

        # 직전 N봉 고점 돌파 여부(순응/돌파 모드 핵심: 신고가 매수)
        breakout = 0.0
        if self.entry_mode == "momentum" and len(df) > self.breakout_lookback + 2:
            prior_high = float(df["high"].iloc[-(self.breakout_lookback + 2):-2].max())
            if float(sig["close"]) >= prior_high:
                breakout = 1.0

        # 체결강도(공격적 매수/매도 비율) — 板読み 근사
        taker = None
        if self.taker_flow_enabled:
            try:
                taker = self.client.get_taker_ratio(market, self.taker_ticks)
            except Exception:
                taker = None

        total, scores, passed, detail = self.scorer.evaluate(
            prob, float(sig["rsi"]), float(sig.get("bb_position", 0.5)),
            float(sig["stoch_k"]), float(sig["volume"]), float(sig.get("volume_sma", 0)),
            float(sig["macd"]), float(sig["macd_signal"]),
            float(sig.get("sma_slope", 0)), obi,
            threshold_override=self._effective_threshold(), price=price,
            stoch_d=float(sig.get("stoch_d", 50.0)), breakout=breakout, taker=taker,
        )
        if not passed:
            return False

        # ── 매수 집행 ──
        invest = min(self.per_trade_krw, self.balance,
                     self.max_total - sum(p.invested for p in self.positions.values()))
        if invest < self.client.min_order_krw:
            self.log(f"⏸ {market} 투자금 부족 ({invest:,.0f}원)")
            return False
        try:
            res = self.client.buy_market(market, invest, price)
        except Exception as e:
            self.log(f"❌ {market} 매수 실패: {e}", "ERROR")
            self.alert.send(f"{market} 매수 주문 실패: {e}", "error")
            return False

        units = res.get("quantity", invest / price * (1 - self.client.fee_rate))
        pos = Position(market=market, buy_price=price, units=units, invested=invest,
                       buy_time=datetime.now(), atr_ratio=atr_ratio, highest=price,
                       reason=detail)
        self.positions[market] = pos
        if self.paper:
            self.balance -= invest
        pat = "돌파매수" if (breakout and self.entry_mode == "momentum") else ("순응매수" if self.entry_mode == "momentum" else "눌림목매수")
        self._push_pattern(f"🟢 {pat} {market} @{price:,.4g}")
        # 재시작 후에도 '내가 산 포지션'을 이어서 관리하기 위해 DB에 기록
        try:
            self.db.save_position(market, price, units, invest,
                                  pos.buy_time.isoformat(timespec="seconds"),
                                  atr_ratio, pos.highest, detail,
                                  "paper" if self.paper else "live")
        except Exception as e:
            self.log(f"⚠️ {market} 포지션 저장 실패: {e}", "WARN")

        sl = self.risk.dynamic_stoploss(atr_ratio)
        gh = " [골든아워]" if self._golden_hour() else ""
        self.log(f"🟢 C 매수 {market} @{price:,.4g} 수량{units:.4f} 투자{invest:,.0f}원 "
                 f"SL{sl:+.2%}{gh} | {detail}")
        self.db.log_trade(market, "BUY", price, units, invest,
                          invest * self.client.fee_rate, 0.0, detail,
                          "paper" if self.paper else "live")
        self.alert.send(f"[C 매수] {market}\n진입 {price:,.4g}원 | 손절 {sl:+.2%}\n사유 {detail}", "buy")
        self.sig_trade.emit({"side": "BUY", "market": market, "price": price})
        return True

    # ─────────────── 청산 검사 ───────────────
    def _check_exit(self, pos: Position):
        df = self.client.get_ohlcv(pos.market, count=120)
        if df is None or len(df) < 31:
            return
        df = self.processor.add_indicators(df)
        price = float(df.iloc[-1]["close"])   # 손익/트레일링/손절은 실시간 가격으로 반응
        sig = df.iloc[-2]                      # 지표 기반 청산은 '닫힌' 봉으로(리페인팅 방지)
        rsi = float(sig["rsi"])
        mfi = float(sig["mfi"])
        bb_upper = float(sig["bb_upper"])
        profit = pos.profit_pct(price)
        if price > pos.highest:
            pos.highest = price
            try:
                self.db.update_position_highest(pos.market, pos.highest)
            except Exception:
                pass

        ai_input = self.processor.prepare_input(df.iloc[:-1], self.lookback)
        prob = self.ai.predict(ai_input, sig)

        sl = self.risk.dynamic_stoploss(pos.atr_ratio)
        reason = None
        if profit <= sl:
            reason = f"손절 {profit:+.2%}(SL{sl:+.2%})"
        elif self.trailing_on and pos.highest > pos.buy_price:
            high_profit = (pos.highest - pos.buy_price) / pos.buy_price
            if high_profit >= self.take_profit:
                drop = (pos.highest - price) / pos.highest
                if drop >= self.trailing_pct:
                    reason = f"트레일링 고점{pos.highest:,.4g}→{price:,.4g}({profit:+.2%})"
        if reason is None and profit >= self.strong_tp:
            reason = f"강력익절 {profit:+.2%}"
        elif reason is None and profit >= self.take_profit:
            if rsi >= self.rsi_ob:
                reason = f"익절+RSI{rsi:.0f}({profit:+.2%})"
            elif mfi >= self.mfi_ob:
                reason = f"익절+MFI{mfi:.0f}({profit:+.2%})"
            elif price >= bb_upper:
                reason = f"익절+BB상단({profit:+.2%})"
            elif self.ai_enabled and prob < self.ai_weak:
                reason = f"익절+AI약화{prob:.2f}({profit:+.2%})"
        if reason is None:
            if self.ai_enabled and prob < self.def_ai and rsi >= self.def_rsi:
                reason = f"방어매도 AI{prob:.2f}/RSI{rsi:.0f}"
            elif self.ai_enabled and prob < self.ext_ai:
                reason = f"AI극단약세 {prob:.2f}"
            elif rsi >= self.ext_rsi:
                reason = f"RSI극단과열 {rsi:.0f}"
        if reason is None and self.max_hold_min > 0:
            elapsed = (datetime.now() - pos.buy_time).total_seconds() / 60
            if elapsed >= self.max_hold_min:
                reason = f"시간초과 {elapsed:.0f}분({profit:+.2%})"

        if reason:
            self._sell(pos, price, reason)

    def _sell(self, pos: Position, price: float, reason: str):
        # 이중매도 가드: 이미 청산된(또는 다른 경로에서 막 청산한) 포지션이면 중단.
        if pos.market not in self.positions:
            return
        try:
            # 이 시스템이 매수한 수량(pos.units)만 매도한다. HTS 등 외부에서 보유한
            # 물량은 self.positions 에 없으므로 애초에 청산 대상이 아니며, 같은 코인을
            # 외부에서도 들고 있어 지갑 잔고가 더 많아도 pos.units 이상은 팔지 않는다.
            qty = pos.units
            if not self.paper:
                wallet = self.client.get_coin_balance(pos.market)
                if 0 < wallet < qty:
                    qty = wallet  # 지갑이 더 적을 때만 축소(부분체결/수수료 오차 보정)
                # 소액 가드: Upbit 는 5,000원 미만 주문을 거부한다. 평가액이 최소주문 미만이면
                # 주문 실패가 반복되므로 보류하고(포지션 유지) 다음 기회에 재시도한다.
                if qty * price < self.client.min_order_krw:
                    self.log(f"⏸ {pos.market} 평가액 {qty*price:,.0f}원 < 최소주문 "
                             f"{self.client.min_order_krw:,.0f}원 → 매도 보류", "WARN")
                    return
            res = self.client.sell_market(pos.market, qty, price)
        except Exception as e:
            self.log(f"❌ {pos.market} 매도 실패: {e}", "ERROR")
            self.alert.send(f"{pos.market} 매도 실패: {e}", "error")
            return
        profit = pos.profit_pct(price)
        net = res.get("net_amount", qty * price * (1 - self.client.fee_rate))
        if self.paper:
            self.balance += net
        self.realized_pnl += (net - pos.invested) if self.paper else profit * pos.invested
        self.total_trades += 1
        if profit > 0:
            self.wins += 1
        else:
            self.losses += 1
        self.risk.record_trade(profit)
        self._persist_daily_stats()   # 손실한도 재시작 우회 방지
        self.positions.pop(pos.market, None)
        try:
            self.db.delete_position(pos.market)
        except Exception:
            pass

        kind = "sell_profit" if profit > 0 else "sell_loss"
        self.log(f"{'💰' if profit>0 else '🛑'} 매도 {pos.market} @{price:,.4g} "
                 f"수익{profit:+.2%} | {reason}")
        self.db.log_trade(pos.market, "SELL", price, qty, net,
                          net * self.client.fee_rate, profit, reason,
                          "paper" if self.paper else "live")
        self.alert.send(f"[C 매도] {pos.market}\n청산 {price:,.4g}원 | 수익 {profit:+.2%}\n사유 {reason}", kind)
        self.sig_trade.emit({"side": "SELL", "market": pos.market, "price": price, "profit": profit})

    # ─────────────── 포지션/상태 emit ───────────────
    def _emit_positions(self, price_map):
        rows = []
        for m, p in self.positions.items():
            cur = price_map.get(m, p.buy_price)
            rows.append({
                "market": m, "buy_price": p.buy_price, "cur_price": cur,
                "units": p.units, "invested": p.invested,
                "profit_pct": p.profit_pct(cur),
                "hold_min": (datetime.now() - p.buy_time).total_seconds() / 60,
                "reason": p.reason,
            })
        self.sig_positions.emit(rows)

    def _emit_status(self, price_map):
        equity = self.balance if self.paper else 0.0
        unreal = 0.0
        for m, p in self.positions.items():
            cur = price_map.get(m, p.buy_price)
            val = p.units * cur
            unreal += val - p.invested
            if self.paper:
                equity += val
        total_equity = (self.balance + sum(p.units * price_map.get(m, p.buy_price)
                        for m, p in self.positions.items())) if self.paper else self.initial_balance + self.realized_pnl + unreal
        roi = (total_equity - self.initial_balance) / self.initial_balance if self.initial_balance else 0
        win_rate = self.wins / self.total_trades * 100 if self.total_trades else 0
        self.sig_status.emit({
            "mode": "모의투자" if self.paper else "실거래",
            "golden_hour": self._golden_hour(),
            "balance": self.balance, "equity": total_equity, "roi": roi,
            "daily_pnl": self.risk.daily_pnl, "positions": len(self.positions),
            "trades": self.total_trades, "wins": self.wins, "losses": self.losses,
            "win_rate": win_rate, "unrealized": unreal,
        })

    # ─────────────── 장승 통합 대시보드 ───────────────
    def _push_pattern(self, text: str):
        ts = datetime.now().strftime("%H:%M:%S")
        self._pattern_events.append(f"{ts}  {text}")
        if len(self._pattern_events) > 20:
            self._pattern_events = self._pattern_events[-20:]

    def _emit_dashboard(self, rows):
        # 1) Theme Engine — 섹터별 평균 등락률 / 주도 테마
        change_by = {r["market"]: r.get("change", 0.0) for r in rows}
        theme = self.theme.analyze(change_by)

        # 2) LLM Planner — 현재 리스크 상태로 플랜 산출(규칙기반 기본, 옵션 LLM)
        can, why = self.risk.can_open()
        state = {
            "crash": bool(self.risk.crash_pause_until and datetime.now() < self.risk.crash_pause_until),
            "cooldown": bool(self.risk.cooldown_until and datetime.now() < self.risk.cooldown_until),
            "daily_loss_hit": self.risk.daily_pnl <= self.risk.max_daily_loss,
            "golden_hour": self._golden_hour(),
            "daily_pnl": self.risk.daily_pnl,
            "max_concurrent": self.max_concurrent,
            "entry_threshold": self._effective_threshold(),
            "best_sector": theme["best_sector"],
        }
        summary = {
            "best_sector": theme["best_sector"],
            "best_sector_rate": round(theme["best_sector_rate"] * 100, 3),
            "sector_performance": {k: round(v * 100, 3) for k, v in theme["sector_performance"].items()},
            "positions": len(self.positions), "daily_pnl_pct": round(self.risk.daily_pnl * 100, 3),
        }
        plan = self.planner.get_plan(state, summary)
        self._last_plan = plan
        self.theme.update_weights(plan.get("sector_weights", {}))

        # 3) ATR Manager — 포지션별 동적 손절폭
        atr_rows = []
        for m, p in self.positions.items():
            atr_rows.append({"market": m, "atr_ratio": p.atr_ratio,
                             "stop_pct": self.risk.dynamic_stoploss(p.atr_ratio)})

        self.sig_dashboard.emit({
            "theme": theme,
            "plan": plan,
            "patterns": list(reversed(self._pattern_events)),   # 최신 먼저
            "atr": atr_rows,
        })

    # ─────────────── 포지션 복원 ───────────────
    def _restore_positions(self):
        """이전 세션에서 이 시스템이 보유 중이던 포지션을 DB에서 복원.
        HTS 등 외부 보유분은 DB에 없으므로 복원 대상이 아니다.
        라이브에서는 지갑에 실제 남아있는 수량만큼만 복원한다(외부 청산분 정리)."""
        mode = "paper" if self.paper else "live"
        try:
            saved = self.db.load_positions(mode)
        except Exception as e:
            self.log(f"⚠️ 포지션 복원 조회 실패: {e}", "WARN")
            return
        restored = 0
        for d in saved:
            market = d["market"]
            units = float(d["units"] or 0)
            invested = float(d["invested"] or 0)
            if units <= 0:
                self.db.delete_position(market)
                continue
            if not self.paper:
                wallet = self.client.get_coin_balance(market)
                if wallet <= 0:
                    self.db.delete_position(market)
                    self.log(f"   ⤷ {market} 지갑 잔고 없음 → 복원 제외(외부 청산 추정)")
                    continue
                if wallet < units:
                    units = wallet  # 남아있는 만큼만 관리
            try:
                buy_time = datetime.fromisoformat(d["buy_time"])
            except Exception:
                buy_time = datetime.now()
            pos = Position(
                market=market, buy_price=float(d["buy_price"]), units=units,
                invested=invested, buy_time=buy_time,
                atr_ratio=float(d["atr_ratio"] or 0.003),
                highest=float(d["highest"] or d["buy_price"]),
                reason=(d.get("reason") or "복원됨"))
            self.positions[market] = pos
            if self.paper:
                self.balance -= invested
            restored += 1
        if restored:
            self.log(f"♻️ 이전 세션 포지션 {restored}건 복원 (이 시스템 매수분만 관리)")

    # ─────────────── 메인 루프 ───────────────
    def run(self):
        self._running = True
        self._resolve_universe()
        self._restore_positions()
        self._restore_daily_stats()
        self.log("🚀 업비트 골든아워 스캘퍼 가동")
        self.log(f"   모드 {'모의투자' if self.paper else '실거래'} | 매매예산 {self.max_total:,.0f}원 "
                 f"| 동시보유 {self.max_concurrent} | 1회 {self.per_trade_krw:,.0f}원")
        self.log("   ℹ️ HTS 등 외부 보유분은 건드리지 않고, 이 시스템이 매수한 포지션만 운용합니다.")
        mode_kr = "순응/돌파(cis)" if self.entry_mode == "momentum" else "역추세(눌림목)"
        self.log(f"   엔진 | AI {'ON(모델)' if self.ai_enabled else 'OFF(지표 재분배)'} "
                 f"| 익절 비용반영 {'ON' if self.fee_aware else 'OFF'}(왕복 {self.round_trip_cost:.2%}) "
                 f"| 추세필터 {'ON' if self.scorer.require_uptrend else 'OFF'} | 신호 닫힌봉 기준")
        self.log(f"   진입 | 모드 {mode_kr} | 돌파룩백 {self.breakout_lookback}봉 "
                 f"| 체결강도 {'ON' if self.taker_flow_enabled else 'OFF'}({self.taker_ticks}틱)")
        self.alert.send(f"업비트 골든아워 스캘퍼 시작\n모드 {'모의투자' if self.paper else '실거래'} | "
                        f"자본 {self.balance:,.0f}원", "start")

        cycle = 0
        while self._running:
            try:
                cycle += 1
                rows = self._scan()
                price_map = {r["market"]: r["price"] for r in rows}

                # 0) 수동 청산 요청 처리(워커 스레드에서만 매도 → 이중매도 방지)
                self._drain_close_requests(price_map)

                # 1) 보유 포지션 청산 감시 + 급락 체크
                for m in list(self.positions.keys()):
                    if not self._running:
                        break
                    if self.risk.check_crash(m, price_map.get(m, self.positions[m].buy_price)):
                        self._push_pattern(f"🚨 급락 감지 {m} → 긴급청산")
                        self._sell(self.positions[m], price_map.get(m, self.positions[m].buy_price),
                                   "급락 긴급청산")
                        continue
                    self._check_exit(self.positions[m])

                # 2) 신규 진입
                plan_suspend = self.planner_apply_suspend and self._last_plan and self._last_plan.get("suspend_trading")
                if plan_suspend:
                    if cycle % 20 == 0:
                        self.log(f"⏸ 플래너 보류({self._last_plan.get('risk_mode')}): {self._last_plan.get('comments','')}")
                elif len(self.positions) < self.max_concurrent:
                    if self.gh_only and not self._golden_hour():
                        if cycle % 20 == 0:
                            self.log("⏸ 골든아워 외 시간 — 신규 진입 보류(only_golden_hour)")
                    else:
                        can, why = self.risk.can_open()
                        if not can:
                            if cycle % 20 == 0:
                                self.log(f"⏸ 진입제한: {why}")
                        else:
                            for cand in self._candidates(rows):
                                if len(self.positions) >= self.max_concurrent:
                                    break
                                self._confirm_and_buy(cand["market"])

                self._emit_positions(price_map)
                now = time.time()
                if now - self._last_health >= 1:
                    self._emit_status(price_map)
                    self._emit_dashboard(rows)
                    self._last_health = now

                time.sleep(self.refresh_sec)
            except Exception as e:
                self.log(f"❌ 루프 오류: {e}", "ERROR")
                time.sleep(5)

        # 종료 정리
        self._emit_status({})
        roi = (self.initial_balance + self.realized_pnl - self.initial_balance) / self.initial_balance if self.initial_balance else 0
        self.log("🛑 스캘퍼 종료")
        self.alert.send(f"스캘퍼 종료\n실현손익 {self.realized_pnl:,.0f}원 | "
                        f"거래 {self.total_trades}회 (승 {self.wins}/패 {self.losses})", "summary")
