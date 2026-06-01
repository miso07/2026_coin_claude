#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
sqlite_manager.py — 거래/로그 저장 (스레드 안전)
· SQLite DB 에 logs/trades/open_positions 테이블 저장
· 추가로 사람이 읽기 쉬운 파일로도 기록(추후 수익성/문제 분석용):
    logs/scalper_YYYY-MM-DD.log  — 모든 이벤트 로그(날짜별)
    logs/trades.csv              — 모든 매수/매도 내역(엑셀 분석용, 누적)
"""
import csv
import os
import sqlite3
import threading
from datetime import datetime


class SQLiteManager:
    def __init__(self, db_path: str):
        self.db_path = db_path
        self._lock = threading.Lock()
        self.conn = sqlite3.connect(db_path, check_same_thread=False)
        self._init_tables()

        # ── 파일 로깅 경로(= DB 와 같은 logs 폴더) ──
        self.log_dir = os.path.dirname(os.path.abspath(db_path))
        os.makedirs(self.log_dir, exist_ok=True)
        self.trade_csv_path = os.path.join(self.log_dir, "trades.csv")
        self._event_fh = None          # 날짜별 이벤트 로그 파일 핸들
        self._event_date = None        # 현재 핸들의 날짜(자정 넘어가면 새 파일)

    # ── 파일 로깅 helper ──
    def _event_file(self):
        """오늘 날짜의 이벤트 로그 파일 핸들(자정에 자동 롤오버). 실패해도 None 반환."""
        today = datetime.now().strftime("%Y-%m-%d")
        if self._event_fh is not None and self._event_date == today:
            return self._event_fh
        try:
            if self._event_fh is not None:
                self._event_fh.close()
            path = os.path.join(self.log_dir, f"scalper_{today}.log")
            self._event_fh = open(path, "a", encoding="utf-8")
            self._event_date = today
        except Exception:
            self._event_fh = None
        return self._event_fh

    def _init_tables(self):
        with self._lock:
            cur = self.conn.cursor()
            cur.execute("""
                CREATE TABLE IF NOT EXISTS trades(
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ts TEXT, market TEXT, side TEXT, price REAL, quantity REAL,
                    krw_amount REAL, fee REAL, profit_pct REAL, reason TEXT, mode TEXT
                )""")
            cur.execute("""
                CREATE TABLE IF NOT EXISTS logs(
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ts TEXT, level TEXT, message TEXT
                )""")
            # 이 시스템이 보유 중인(미청산) 포지션. 재시작 후 자기 매수분을 복원하는 용도.
            # 마켓당 1포지션이므로 market 을 PK 로 둔다. HTS 보유분은 여기에 기록되지 않는다.
            cur.execute("""
                CREATE TABLE IF NOT EXISTS open_positions(
                    market TEXT PRIMARY KEY,
                    buy_price REAL, units REAL, invested REAL, buy_time TEXT,
                    atr_ratio REAL, highest REAL, reason TEXT, mode TEXT, updated TEXT
                )""")
            # 일일 리스크 통계(손실한도·거래수·연속손실). 재시작으로 한도가 리셋되어
            # 당일 손실한도를 우회하는 것을 막기 위해 (날짜,모드)별로 저장한다.
            cur.execute("""
                CREATE TABLE IF NOT EXISTS daily_stats(
                    date TEXT, mode TEXT, daily_pnl REAL, daily_trades INTEGER,
                    consecutive_losses INTEGER, updated TEXT,
                    PRIMARY KEY(date, mode)
                )""")
            self.conn.commit()

    def log_trade(self, market, side, price, quantity, krw_amount, fee,
                  profit_pct=0.0, reason="", mode="paper"):
        ts = datetime.now().isoformat(timespec="seconds")
        with self._lock:
            self.conn.execute(
                "INSERT INTO trades(ts,market,side,price,quantity,krw_amount,fee,profit_pct,reason,mode)"
                " VALUES(?,?,?,?,?,?,?,?,?,?)",
                (ts, market, side, price, quantity, krw_amount, fee, profit_pct, reason, mode))
            self.conn.commit()
            # 엑셀 분석용 CSV 누적(헤더는 최초 1회). 거래는 드물어 매번 open/close 해도 부담 없음.
            try:
                new_file = (not os.path.exists(self.trade_csv_path)
                            or os.path.getsize(self.trade_csv_path) == 0)
                with open(self.trade_csv_path, "a", encoding="utf-8-sig", newline="") as f:
                    wr = csv.writer(f)
                    if new_file:
                        wr.writerow(["ts", "market", "side", "price", "quantity",
                                     "krw_amount", "fee", "profit_pct", "reason", "mode"])
                    wr.writerow([ts, market, side, price, quantity, krw_amount,
                                 fee, round(profit_pct, 6), reason, mode])
            except Exception:
                pass

    def log_event(self, level, message):
        ts = datetime.now().isoformat(timespec="seconds")
        with self._lock:
            self.conn.execute(
                "INSERT INTO logs(ts,level,message) VALUES(?,?,?)", (ts, level, message))
            self.conn.commit()
            # 사람이 읽는 텍스트 로그 파일로도 기록
            fh = self._event_file()
            if fh is not None:
                try:
                    fh.write(f"{ts} [{level}] {message}\n")
                    fh.flush()
                except Exception:
                    pass

    # ── 시스템 보유 포지션 영속화 ──
    def save_position(self, market, buy_price, units, invested, buy_time,
                      atr_ratio, highest, reason="", mode="paper"):
        """매수 시 포지션 저장(있으면 갱신)."""
        with self._lock:
            self.conn.execute(
                "INSERT OR REPLACE INTO open_positions"
                "(market,buy_price,units,invested,buy_time,atr_ratio,highest,reason,mode,updated)"
                " VALUES(?,?,?,?,?,?,?,?,?,?)",
                (market, buy_price, units, invested, buy_time, atr_ratio, highest,
                 reason, mode, datetime.now().isoformat(timespec="seconds")))
            self.conn.commit()

    def update_position_highest(self, market, highest):
        """트레일링용 고점 갱신(재시작 후에도 트레일링 기준 유지)."""
        with self._lock:
            self.conn.execute(
                "UPDATE open_positions SET highest=?, updated=? WHERE market=?",
                (highest, datetime.now().isoformat(timespec="seconds"), market))
            self.conn.commit()

    def delete_position(self, market):
        """청산 시 포지션 제거."""
        with self._lock:
            self.conn.execute("DELETE FROM open_positions WHERE market=?", (market,))
            self.conn.commit()

    def load_positions(self, mode):
        """해당 모드(paper/live)의 미청산 포지션을 dict 리스트로 반환."""
        with self._lock:
            cur = self.conn.execute(
                "SELECT market,buy_price,units,invested,buy_time,atr_ratio,highest,reason"
                " FROM open_positions WHERE mode=?", (mode,))
            cols = ["market", "buy_price", "units", "invested", "buy_time",
                    "atr_ratio", "highest", "reason"]
            return [dict(zip(cols, row)) for row in cur.fetchall()]

    # ── 일일 리스크 통계 영속화 ──
    def save_daily_stats(self, date, mode, daily_pnl, daily_trades, consecutive_losses):
        with self._lock:
            self.conn.execute(
                "INSERT OR REPLACE INTO daily_stats"
                "(date,mode,daily_pnl,daily_trades,consecutive_losses,updated)"
                " VALUES(?,?,?,?,?,?)",
                (date, mode, daily_pnl, daily_trades, consecutive_losses,
                 datetime.now().isoformat(timespec="seconds")))
            self.conn.commit()

    def load_daily_stats(self, date, mode):
        """해당 (날짜,모드) 통계 dict 반환. 없으면 None."""
        with self._lock:
            cur = self.conn.execute(
                "SELECT daily_pnl,daily_trades,consecutive_losses"
                " FROM daily_stats WHERE date=? AND mode=?", (date, mode))
            row = cur.fetchone()
            if not row:
                return None
            return {"daily_pnl": row[0], "daily_trades": row[1],
                    "consecutive_losses": row[2]}

    def recent_trades(self, limit=200):
        with self._lock:
            cur = self.conn.execute(
                "SELECT ts,market,side,price,quantity,krw_amount,profit_pct,reason"
                " FROM trades ORDER BY id DESC LIMIT ?", (limit,))
            return cur.fetchall()

    def close(self):
        with self._lock:
            if self._event_fh is not None:
                try:
                    self._event_fh.close()
                except Exception:
                    pass
                self._event_fh = None
            self.conn.close()
