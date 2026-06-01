#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
chart_popup.py — 개별 종목 1분봉 종가/볼린저밴드 라인 차트 팝업 (QtChart)
"""
from PyQt5.QtCore import Qt, QPointF
from PyQt5.QtGui import QPen, QColor
from PyQt5.QtWidgets import QDialog, QVBoxLayout, QLabel, QPushButton, QHBoxLayout
from PyQt5.QtChart import QChart, QChartView, QLineSeries, QValueAxis

from indicators import FeatureProcessor


class ChartPopup(QDialog):
    def __init__(self, market, client, parent=None):
        super().__init__(parent)
        self.market = market
        self.client = client
        self.processor = FeatureProcessor()
        self.setWindowTitle(f"{market} 1분봉 차트")
        self.resize(820, 520)

        layout = QVBoxLayout(self)
        top = QHBoxLayout()
        self.title = QLabel(f"📈 {market}")
        self.title.setStyleSheet("font-size:15px;font-weight:bold;")
        top.addWidget(self.title)
        top.addStretch()
        btn = QPushButton("새로고침")
        btn.clicked.connect(self.refresh)
        top.addWidget(btn)
        layout.addLayout(top)

        self.chart = QChart()
        self.chart.setTitle(f"{market} 종가 / 볼린저밴드 (1분봉)")
        self.chart.legend().setAlignment(Qt.AlignBottom)
        self.view = QChartView(self.chart)
        layout.addWidget(self.view)

        self.refresh()

    def refresh(self):
        df = self.client.get_ohlcv(self.market, count=120)
        if df is None or len(df) < 30:
            self.title.setText(f"📈 {self.market} — 데이터 부족")
            return
        df = self.processor.add_indicators(df).tail(80).reset_index(drop=True)

        close = QLineSeries(); close.setName("종가")
        upper = QLineSeries(); upper.setName("BB 상단")
        lower = QLineSeries(); lower.setName("BB 하단")
        sma = QLineSeries(); sma.setName("SMA20")
        upper.setPen(QPen(QColor("#e57373"), 1, Qt.DashLine))
        lower.setPen(QPen(QColor("#64b5f6"), 1, Qt.DashLine))
        sma.setPen(QPen(QColor("#ffb74d"), 1))
        close.setPen(QPen(QColor("#2e7d32"), 2))

        lo, hi = float("inf"), float("-inf")
        for i, r in df.iterrows():
            close.append(i, r["close"])
            lo = min(lo, r["close"]); hi = max(hi, r["close"])
            if r.notna()["bb_upper"]:
                upper.append(i, r["bb_upper"]); lower.append(i, r["bb_lower"]); sma.append(i, r["sma"])
                lo = min(lo, r["bb_lower"]); hi = max(hi, r["bb_upper"])

        self.chart.removeAllSeries()
        for s in (upper, lower, sma, close):
            self.chart.addSeries(s)
        self.chart.createDefaultAxes()
        axes_y = self.chart.axes(Qt.Vertical)
        if axes_y and lo < hi:
            axes_y[0].setRange(lo * 0.999, hi * 1.001)
        last = df.iloc[-1]
        self.title.setText(f"📈 {self.market}  현재 {last['close']:,.4g}  "
                           f"RSI {last['rsi']:.0f}  ATR {last['atr']/last['close']*100:.2f}%")
