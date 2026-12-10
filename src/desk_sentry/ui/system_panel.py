"""系統狀態 page: what the main window shows on its first page while disguised."""

from __future__ import annotations

from PySide6.QtCore import QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QHideEvent, QPainter, QPaintEvent, QShowEvent
from PySide6.QtWidgets import QFrame, QGridLayout, QLabel, QVBoxLayout, QWidget

from desk_sentry.sysinfo import SystemSampler, SystemStats, format_uptime
from desk_sentry.ui import theme

SAMPLE_INTERVAL_MS = 2000


class _Meter(QWidget):
    def __init__(self) -> None:
        super().__init__()
        self.value: float | None = None
        self.setFixedHeight(6)

    def set_value(self, value: float | None) -> None:
        self.value = value
        self.update()

    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802 - Qt API
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(theme.RAISED_HOVER))
        painter.drawRoundedRect(QRectF(self.rect()), 3, 3)
        if self.value is not None:
            painter.setBrush(QColor(theme.TEXT_2))
            width = max(self.height(), self.width() * min(100.0, self.value) / 100)
            painter.drawRoundedRect(QRectF(0, 0, width, self.height()), 3, 3)
        painter.end()


class _StatCard(QFrame):
    def __init__(self, label: str, *, meter: bool) -> None:
        super().__init__()
        self.setObjectName("settingsCard")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(
            theme.D["space_20"], theme.D["space_16"], theme.D["space_20"], theme.D["space_20"]
        )
        layout.setSpacing(theme.D["space_6"])
        caption = QLabel(label)
        caption.setObjectName("statLabel")
        layout.addWidget(caption)
        self.value = QLabel("—")
        self.value.setObjectName("statValue")
        layout.addWidget(self.value)
        self.detail = QLabel("")
        self.detail.setObjectName("statLabel")
        layout.addWidget(self.detail)
        self.meter = _Meter() if meter else None
        if self.meter is not None:
            layout.addSpacing(theme.D["space_6"])
            layout.addWidget(self.meter)
        layout.addStretch(1)


class SystemPanel(QWidget):
    """Three live cards: processor, memory, uptime. Samples only while shown."""

    def __init__(self, sampler: SystemSampler | None = None) -> None:
        super().__init__()
        self._sampler = sampler or SystemSampler()
        grid = QGridLayout(self)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setSpacing(theme.D["space_16"])
        self.cpu = _StatCard("處理器", meter=True)
        self.memory = _StatCard("記憶體", meter=True)
        self.uptime = _StatCard("已開機", meter=False)
        for column, card in enumerate((self.cpu, self.memory, self.uptime)):
            grid.addWidget(card, 0, column)
            grid.setColumnStretch(column, 1)
        grid.setRowStretch(1, 1)
        self._timer = QTimer(self)
        self._timer.setInterval(SAMPLE_INTERVAL_MS)
        self._timer.timeout.connect(self.refresh)
        self.set_stats(self._sampler.sample())

    def refresh(self) -> None:
        self.set_stats(self._sampler.sample())

    def set_stats(self, stats: SystemStats) -> None:
        self.cpu.value.setText("—" if stats.cpu_percent is None else f"{stats.cpu_percent:.0f}%")
        self.cpu.detail.setText("目前使用率")
        if self.cpu.meter is not None:
            self.cpu.meter.set_value(stats.cpu_percent)
        self.memory.value.setText(
            "—" if stats.memory_percent is None else f"{stats.memory_percent:.0f}%"
        )
        self.memory.detail.setText(
            ""
            if stats.memory_used_gb is None or stats.memory_total_gb is None
            else f"{stats.memory_used_gb:.1f} / {stats.memory_total_gb:.0f} GB"
        )
        if self.memory.meter is not None:
            self.memory.meter.set_value(stats.memory_percent)
        self.uptime.value.setText(format_uptime(stats.uptime_seconds))
        self.uptime.detail.setText("自上次開機")

    def showEvent(self, event: QShowEvent) -> None:  # noqa: N802 - Qt API
        self.refresh()
        self._timer.start()
        super().showEvent(event)

    def hideEvent(self, event: QHideEvent) -> None:  # noqa: N802 - Qt API
        self._timer.stop()
        super().hideEvent(event)
