#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
upbit_api.py — 업비트 거래소 클라이언트

· 시세(공개 REST): 마켓목록 / 티커배치 / 1분봉 / 호가  → requests 만으로 동작
  (pyupbit 미설치여도 모의투자/스캔은 즉시 가능)
· 주문(인증):       pyupbit.Upbit 사용 (실거래 모드, 키 필요)
"""
import time

import requests
import pandas as pd

try:
    import pyupbit
    PYUPBIT_AVAILABLE = True
except ImportError:
    PYUPBIT_AVAILABLE = False

REST = "https://api.upbit.com/v1"


class UpbitClient:
    MAX_RETRIES = 3
    RETRY_DELAY = 1.0

    def __init__(self, access_key="", secret_key="", paper=True, fee_rate=0.0005,
                 min_order_krw=5000, slippage_rate=0.0005, ohlcv_cache_sec=2.0, logger=None):
        self.paper = paper
        self.fee_rate = fee_rate
        self.slippage_rate = slippage_rate
        self.min_order_krw = min_order_krw
        # 1분봉 단기 캐시: 한 루프 안에서 같은 마켓을 여러 번(청산감시/진입확인) 조회해도
        # 한 번만 REST 호출하도록 TTL 캐시. 신호는 닫힌 봉 기준이라 수 초 지연은 무방.
        self.ohlcv_cache_sec = ohlcv_cache_sec
        self._ohlcv_cache = {}   # (market,unit) -> (fetched_ts, df)
        self.log = logger or (lambda *a, **k: None)
        self.session = requests.Session()
        self.upbit = None

        if not paper:
            if not PYUPBIT_AVAILABLE:
                raise ImportError("실거래에는 pyupbit 가 필요합니다. (pip install pyupbit)")
            if not access_key or not secret_key:
                raise ValueError("실거래에는 UPBIT_ACCESS_KEY / UPBIT_SECRET_KEY 가 필요합니다.")
            self.upbit = pyupbit.Upbit(access_key.strip(), secret_key.strip())

    # ─────────────────── 공개(시세) API ───────────────────
    def _get(self, path, params=None):
        for attempt in range(1, self.MAX_RETRIES + 1):
            try:
                r = self.session.get(f"{REST}/{path}", params=params, timeout=6)
                r.raise_for_status()
                return r.json()
            except Exception as e:
                if attempt == self.MAX_RETRIES:
                    self.log(f"⚠️ Upbit GET {path} 실패: {e}")
                    return None
                time.sleep(self.RETRY_DELAY * attempt)

    def get_krw_markets(self):
        """원화마켓 코드 목록."""
        data = self._get("market/all", {"isDetails": "false"})
        if not data:
            return []
        return [m["market"] for m in data if m["market"].startswith("KRW-")]

    def get_tickers(self, markets):
        """여러 마켓 현재가/등락률/거래대금 배치 조회. {market: {...}} 반환."""
        if not markets:
            return {}
        out = {}
        # 업비트 URL 길이 제한 대비 100개씩 분할
        for i in range(0, len(markets), 100):
            chunk = markets[i:i + 100]
            data = self._get("ticker", {"markets": ",".join(chunk)})
            if not data:
                continue
            for t in data:
                out[t["market"]] = t
        return out

    def get_ohlcv(self, market, count=200, unit=1):
        """1분봉 DataFrame (timestamp, open, high, low, close, volume) 오름차순.
        TTL 캐시: 최근 fetch 가 ohlcv_cache_sec 이내이고 행수가 충분하면 재호출 생략."""
        key = (market, unit)
        cached = self._ohlcv_cache.get(key)
        if cached is not None:
            ts, cdf = cached
            if time.time() - ts < self.ohlcv_cache_sec and len(cdf) >= count:
                return cdf
        data = self._get(f"candles/minutes/{unit}", {"market": market, "count": count})
        if not data:
            return None
        raw = pd.DataFrame(data)
        if raw.empty:
            return None
        # 업비트 응답에 이미 'timestamp'(ms) 필드가 있어 rename 충돌 방지를 위해 명시 구성
        df = pd.DataFrame({
            "timestamp": pd.to_datetime(raw["candle_date_time_kst"]),
            "open": raw["opening_price"].astype(float),
            "high": raw["high_price"].astype(float),
            "low": raw["low_price"].astype(float),
            "close": raw["trade_price"].astype(float),
            "volume": raw["candle_acc_trade_volume"].astype(float),
        })
        df = df.iloc[::-1].reset_index(drop=True)  # 최신이 마지막
        self._ohlcv_cache[key] = (time.time(), df)
        return df

    def get_taker_ratio(self, market, count=50):
        """최근 체결 틱에서 공격적 매수 비중(체결강도). 반환 0~1 (>0.5=매수세 우위).
        Upbit ask_bid: 'BID'=매수자 주도 체결, 'ASK'=매도자 주도 체결. 실패 시 None."""
        data = self._get("trades/ticks", {"market": market, "count": count})
        if not data:
            return None
        buy = sum(float(t.get("trade_volume", 0) or 0) for t in data if t.get("ask_bid") == "BID")
        sell = sum(float(t.get("trade_volume", 0) or 0) for t in data if t.get("ask_bid") == "ASK")
        tot = buy + sell
        return (buy / tot) if tot > 0 else None

    def get_orderbook(self, market):
        """호가 {bids:[[price,size]...], asks:[...]}"""
        data = self._get("orderbook", {"markets": market})
        if not data:
            return {"bids": [], "asks": []}
        units = data[0].get("orderbook_units", [])
        bids = [[u["bid_price"], u["bid_size"]] for u in units]
        asks = [[u["ask_price"], u["ask_size"]] for u in units]
        return {"bids": bids, "asks": asks}

    def get_price(self, market):
        t = self.get_tickers([market])
        return float(t.get(market, {}).get("trade_price", 0) or 0)

    # ─────────────────── 인증(주문) API ───────────────────
    def get_krw_balance(self):
        if self.paper or not self.upbit:
            return 0.0
        try:
            b = self.upbit.get_balance("KRW")
            return float(b or 0)
        except Exception as e:
            self.log(f"❌ KRW 잔고조회 실패: {e}")
            return 0.0

    def get_coin_balance(self, market):
        if self.paper or not self.upbit:
            return 0.0
        try:
            b = self.upbit.get_balance(market)
            return float(b or 0)
        except Exception as e:
            self.log(f"❌ {market} 잔고조회 실패: {e}")
            return 0.0

    def buy_market(self, market, amount_krw, price):
        """시장가 매수. paper면 슬리피지를 반영한 가상 체결 결과 반환."""
        if self.paper:
            fill = price * (1 + self.slippage_rate)   # 매수는 호가가 밀려 더 비싸게 체결
            qty = amount_krw / fill
            fee = amount_krw * self.fee_rate
            return {"id": f"paper_buy_{int(time.time()*1000)}", "price": fill,
                    "quantity": qty * (1 - self.fee_rate), "fee": fee, "status": "filled"}
        qty = amount_krw / price
        fee = amount_krw * self.fee_rate
        res = self._retry(self.upbit.buy_market_order, market, amount_krw)
        oid = res.get("uuid") if isinstance(res, dict) else None
        return {"id": oid, "price": price, "quantity": qty * (1 - self.fee_rate),
                "fee": fee, "status": "submitted", "raw": res}

    def sell_market(self, market, quantity, price):
        """시장가 매도. paper면 슬리피지를 반영한 가상 체결 결과 반환."""
        if self.paper:
            fill = price * (1 - self.slippage_rate)   # 매도는 호가가 밀려 더 싸게 체결
            gross = quantity * fill
            fee = gross * self.fee_rate
            return {"id": f"paper_sell_{int(time.time()*1000)}", "price": fill,
                    "quantity": quantity, "net_amount": gross - fee, "fee": fee,
                    "status": "filled"}
        gross = quantity * price
        fee = gross * self.fee_rate
        res = self._retry(self.upbit.sell_market_order, market, quantity)
        oid = res.get("uuid") if isinstance(res, dict) else None
        return {"id": oid, "price": price, "quantity": quantity,
                "net_amount": gross - fee, "fee": fee, "status": "submitted", "raw": res}

    def _retry(self, func, *args, **kwargs):
        for attempt in range(1, self.MAX_RETRIES + 1):
            try:
                return func(*args, **kwargs)
            except Exception as e:
                if attempt == self.MAX_RETRIES:
                    raise
                self.log(f"⚠️ 주문 재시도 {attempt}/{self.MAX_RETRIES}: {e}")
                time.sleep(self.RETRY_DELAY * attempt)
