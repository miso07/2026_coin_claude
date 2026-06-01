#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
alert_manager.py — 텔레그램 알림 매니저 (비동기 큐 전송, GUI 블로킹 방지)
"""
import queue
import threading

import requests


class AlertManager:
    """이벤트별 아이콘 + 텔레그램 전송. 별도 스레드 큐로 처리해 UI를 막지 않는다."""

    ICONS = {
        "start": "🚀", "buy": "🟢", "sell_profit": "💰", "sell_loss": "🛑",
        "sell": "🔻", "signal": "📡", "scan": "🔎", "risk": "⏸",
        "crash": "🚨", "summary": "📊", "error": "❗", "info": "ℹ️",
    }

    def __init__(self, token: str, chat_id: str, enabled: bool = True):
        self.token = token
        self.chat_id = chat_id
        self.enabled = enabled and bool(token and chat_id)
        self._q: "queue.Queue[str]" = queue.Queue()
        self._stop = threading.Event()
        self._worker = threading.Thread(target=self._run, daemon=True)
        self._worker.start()

    def send(self, message: str, kind: str = "info"):
        if not self.enabled:
            return
        icon = self.ICONS.get(kind, "")
        self._q.put(f"{icon} {message}".strip())

    def _run(self):
        while not self._stop.is_set():
            try:
                msg = self._q.get(timeout=0.5)
            except queue.Empty:
                continue
            try:
                requests.post(
                    f"https://api.telegram.org/bot{self.token}/sendMessage",
                    json={"chat_id": self.chat_id, "text": msg},
                    timeout=8,
                )
            except Exception:
                pass  # 알림 실패는 매매에 영향 주지 않음

    def stop(self):
        self._stop.set()
