import asyncio
from collections import deque
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta
from math import isfinite
from typing import Literal
from uuid import UUID

import flet as ft
import flet.canvas as cv

from client.appearance import (
    AMBER,
    AMBER_TINT,
    CONTROL_RADIUS,
    ERROR,
    ERROR_TINT,
    LINE,
    MUTED,
    PRIMARY,
    PRIMARY_TINT,
    SUBTLE,
    SUCCESS,
    SUCCESS_TINT,
    SURFACE,
    TEAL,
    TEAL_TINT,
    TEXT,
    button_row,
    surface_shadow,
)
from client.connection import RobotConnection, RobotError
from common.protocol import Experiment, ExperimentDetails, MetricSample, SystemTelemetry

RUN_STATUS = {
    "running": "Выполняется",
    "stopping": "Останавливается…",
    "succeeded": "Завершён",
    "stopped": "Остановлен",
    "failed": "Завершён с ошибкой",
    "interrupted": "Прерван",
}
EMPTY = "—"
MEBIBYTE = 2**20
HISTORY_PAGE = 20
SYSTEM_SERIES = {
    "cpu_percent": ("Загрузка ЦП", "%", 1, PRIMARY),
    "ram_used_bytes": ("Занято ОЗУ", "МиБ", MEBIBYTE, TEAL),
    "ram_total_bytes": ("Всего ОЗУ", "МиБ", MEBIBYTE, TEAL),
    "temperature_c": ("Температура", "°C", 1, AMBER),
    "network_rx_bytes": ("Принято по сети", "МиБ", MEBIBYTE, SUCCESS),
    "network_tx_bytes": ("Передано по сети", "МиБ", MEBIBYTE, PRIMARY),
}
WINDOWS = {
    15: "15 секунд",
    60: "1 минута",
    300: "5 минут",
    900: "15 минут",
    3600: "1 час",
    0: "С отметки",
}


def extrema(points, limit=100):
    if len(points) <= limit * 2:
        return points
    step = (len(points) + limit - 1) // limit
    result = []
    for i in range(0, len(points), step):
        group = points[i : i + step]
        valid = [p for p in group if p[1] is not None]
        if len(valid) != len(group):
            result.append(next(p for p in group if p[1] is None))
        if valid:
            result.extend([min(valid, key=lambda p: p[1]), max(valid, key=lambda p: p[1])])
    return sorted(set([points[0], *result, points[-1]]), key=lambda p: p[0])


def timestamp(value: datetime | None) -> str:
    return value.astimezone().strftime("%d.%m.%Y %H:%M:%S") if value else EMPTY


def scalar(value: object) -> str:
    if value is None:
        return EMPTY
    if isinstance(value, bool):
        return "Да" if value else "Нет"
    if isinstance(value, float):
        return f"{value:.6g}"
    return str(value)


def measured(value: float | int | None, unit: str, *, scale: float = 1) -> str:
    return f"{value / scale:.1f} {unit}" if value is not None else "Нет данных"


def section_title(label: str) -> ft.Text:
    return ft.Text(label, size=17, weight=ft.FontWeight.W_600, color=TEXT)


def field(label: str, value: str, *, col: dict[str, int] | int = 12) -> ft.Column:
    return ft.Column(
        [
            ft.Text(label, color=MUTED, size=13),
            ft.Text(value, color=TEXT, size=14),
        ],
        spacing=4,
        col=col,
    )


def table(rows: list[tuple[str, ...]], *, header: tuple[str, ...] = ()) -> ft.Column:
    controls = []
    for index, cells in enumerate([header, *rows] if header else rows):
        heading = bool(header) and index == 0
        controls.append(
            ft.Container(
                ft.Row(
                    [
                        ft.Text(
                            value,
                            expand=True,
                            size=13,
                            color=MUTED if heading else TEXT,
                            weight=ft.FontWeight.W_600 if heading else None,
                        )
                        for value in cells
                    ],
                    spacing=10,
                    vertical_alignment=ft.CrossAxisAlignment.START,
                ),
                bgcolor=SUBTLE if heading else None,
                border=ft.Border.only(bottom=ft.BorderSide(1, LINE)),
                padding=ft.Padding.symmetric(horizontal=10, vertical=10),
            )
        )
    return ft.Column(
        controls,
        spacing=0,
        horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
    )


def scroll_lines(lines: list[str]) -> ft.Control:
    if not lines:
        return ft.Text("Нет записей.", color=MUTED)
    return ft.Container(
        ft.SelectionArea(
            content=ft.Text("\n".join(lines), size=13, color=TEXT, font_family="monospace")
        ),
        bgcolor=SUBTLE,
        border_radius=CONTROL_RADIUS,
        padding=12,
    )


class SeriesPlot:
    def __init__(self, title: str, *, color: str = PRIMARY) -> None:
        self.width = 240.0
        self.points: list[tuple[datetime, float | None]] = []
        self.color = color
        self.unit = ""
        self.limits: tuple[float, float] | None = None
        self.graph = cv.Canvas(height=110, resize_interval=0, on_resize=self.resize)
        self.range = ft.Text(color=MUTED, size=12, max_lines=2)
        self.content = ft.Container(
            ft.Column(
                [
                    ft.Text(
                        title,
                        color=color,
                        weight=ft.FontWeight.W_600,
                        max_lines=2,
                        overflow=ft.TextOverflow.ELLIPSIS,
                        tooltip=title,
                    ),
                    self.graph,
                    self.range,
                ],
                spacing=6,
                horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            ),
            bgcolor=SURFACE,
            border=ft.Border.all(1, LINE),
            border_radius=CONTROL_RADIUS,
            padding=12,
            height=218,
            col={"xs": 12, "md": 6},
        )

    async def resize(self, event: cv.CanvasResizeEvent) -> None:
        if event.width > 12 and event.width != self.width:
            self.width = event.width
            self.render()
            self.content.update()

    def set_values(
        self,
        points: list[tuple[datetime, float | None]],
        *,
        unit: str = "",
        limits: tuple[float, float] | None = None,
    ) -> None:
        self.points, self.unit, self.limits = points, unit, limits
        self.render()

    def render(self) -> None:
        present = [value for _, value in self.points if value is not None and isfinite(value)]
        if not present:
            self.graph.shapes = []
            self.range.value = "Для графика пока нет данных."
            return

        low, high = self.limits or (min(present), max(present))
        scale = max(abs(low), abs(high)) if not isfinite(high - low) else 1
        scaled_low = low / scale
        spread = high / scale - scaled_low
        start, end = self.points[0][0], self.points[-1][0]
        span = (end - start).total_seconds()
        left, right, top, bottom = 5, self.width - 5, 5, 105
        guide = ft.Paint(color=LINE, stroke_width=1)
        line = ft.Paint(color=self.color, stroke_width=2.5)
        shapes = [cv.Line(left, y, right, y, guide) for y in (top, (top + bottom) / 2, bottom)]
        previous = None
        for when, value in extrema(self.points):
            if value is None or not isfinite(value):
                previous = None
                continue
            age = (when - start).total_seconds()
            x = left + (right - left) * (min(1, max(0, age / span)) if span > 0 else 0.5)
            y = bottom - (bottom - top) * ((value / scale - scaled_low) / spread if spread else 0.5)
            if previous is not None:
                shapes.append(cv.Line(*previous, x, y, line))
            if previous is None or len(present) <= 40:
                shapes.append(cv.Circle(x, y, 2, line))
            previous = (x, y)
        self.graph.shapes = shapes
        axis = f"{low:.4g}–{high:.4g} {self.unit}".strip()
        self.range.value = (
            f"{start.astimezone():%H:%M:%S} — {end.astimezone():%H:%M:%S}"
            f" · {axis} · {len(present)} точ."
        )


def history_chart(samples: list[MetricSample], *, system: bool = False) -> ft.Control:
    if not samples:
        return ft.Text("Нет отсчётов.", color=MUTED)
    grouped: dict[str, list[tuple[datetime, float | None]]] = {}
    for sample in sorted(samples, key=lambda sample: sample.timestamp):
        grouped.setdefault(sample.name, []).append((sample.timestamp, sample.value))
    cards = []
    for name, points in sorted(grouped.items()):
        title, unit, scale, color = (
            SYSTEM_SERIES.get(name, (name, "", 1, PRIMARY)) if system else (name, "", 1, PRIMARY)
        )
        plot = SeriesPlot(f"{title}, {unit}" if unit else title, color=color)
        plot.set_values([(t, v / scale) for t, v in points], unit=unit)
        cards.append(plot.content)
    return ft.ResponsiveRow(cards, spacing=12, run_spacing=12)


class TelemetryDrawer:
    def __init__(self, compact: bool) -> None:
        self.dark = False
        self.compact = compact
        self.expanded = not compact
        self.changed = False
        self.samples: deque[SystemTelemetry] = deque(maxlen=3601)
        self.seconds = 60
        self.mark: datetime | None = None
        self.panel: TelemetryPanel | None = None
        self.error = ""
        self.summary = ft.Text(
            "Ждём данные…",
            size=12,
            color=MUTED,
            expand=True,
            max_lines=1,
            overflow=ft.TextOverflow.ELLIPSIS,
        )
        self.arrow = ft.Icon(ft.Icons.EXPAND_LESS)
        self.values = [
            ft.Text("—", size=17, weight=ft.FontWeight.W_700, color=TEXT) for _ in range(4)
        ]
        self.lines = [ft.Image(src=self.spark([]), width=66, height=26) for _ in range(4)]
        labels = ("ЦП", "ОЗУ", "Температура", "Сеть")
        icons = (
            ft.Icons.MEMORY_ROUNDED,
            ft.Icons.STORAGE_ROUNDED,
            ft.Icons.THERMOSTAT_ROUNDED,
            ft.Icons.WIFI_ROUNDED,
        )
        self.grid = ft.ResponsiveRow(
            [
                ft.Container(
                    ft.Row(
                        [
                            ft.Icon(symbol, size=18, color=MUTED),
                            ft.Column(
                                [ft.Text(name, size=12, color=MUTED), value], spacing=1, expand=True
                            ),
                            line,
                        ]
                    ),
                    padding=ft.Padding.symmetric(horizontal=8, vertical=3),
                )
                for name, value, line, symbol in zip(
                    labels, self.values, self.lines, icons, strict=True
                )
            ],
            spacing=4,
            run_spacing=4,
        )
        self.header = ft.Container(
            on_click=self.toggle,
            content=ft.Row(
                [
                    ft.Icon(ft.Icons.MONITOR_HEART_OUTLINED, size=20, color=PRIMARY),
                    ft.Text("Телеметрия", size=15, weight=ft.FontWeight.W_700),
                    self.summary,
                    self.arrow,
                ]
            ),
        )
        self.content = ft.Container(
            ft.Column(
                [
                    self.header,
                    self.grid,
                ],
                spacing=4,
            ),
            padding=ft.Padding.symmetric(horizontal=12, vertical=8),
            border=ft.Border.all(1, LINE),
            border_radius=16,
            shadow=surface_shadow(),
            bgcolor=SURFACE,
            visible=False,
        )
        self.layout(compact)

    def window(self) -> list[SystemTelemetry]:
        if not self.samples:
            return []
        end = self.samples[-1].timestamp
        cutoff = end - timedelta(seconds=self.seconds) if self.seconds else self.mark
        if cutoff is not None and cutoff > end:
            return [self.samples[-1]]
        return [s for s in self.samples if cutoff is None or s.timestamp >= cutoff]

    async def select_period(self, event: ft.ControlEvent) -> None:
        self.seconds = int(event.control.data)
        if not self.seconds and self.mark is None and self.samples:
            self.mark = self.samples[-1].timestamp
        self.publish()

    async def mark_now(self, event: ft.ControlEvent) -> None:
        self.mark = self.samples[-1].timestamp if self.samples else None
        self.seconds = 0
        self.publish()

    def layout(self, compact: bool) -> None:
        self.compact = compact
        if not self.changed:
            self.expanded = not compact
        for line in self.lines:
            line.visible = not compact or self.expanded
        for card in self.grid.controls:
            card.col = 12 if compact else {"xs": 6, "md": 3}

        self.grid.visible = self.expanded and bool(self.samples) and not self.error
        self.arrow.icon = ft.Icons.EXPAND_LESS if self.expanded else ft.Icons.EXPAND_MORE

    async def toggle(self, event: ft.ControlEvent) -> None:
        self.changed = True
        self.expanded = not self.expanded
        self.layout(self.compact)
        self.publish()

    def set_theme(self, dark: bool) -> None:
        self.dark = dark
        if self.samples:
            self.draw(self.samples[-1])

    def spark(self, points: list[float]) -> str:
        color = "#FF9952" if self.dark else "#E4540A"
        path = ""
        if len(points) > 1:
            lo = min(points)
            scale = max(max(points) - lo, 0.01)
            path = " ".join(
                f"{i * 64 / (len(points) - 1):.1f},{23 - 20 * (v - lo) / scale:.1f}"
                for i, v in enumerate(points)
            )
        return f'<svg xmlns="http://www.w3.org/2000/svg" width="66" height="26"><polyline points="{path}" stroke="{color}" fill="none" stroke-width="2"/></svg>'

    def render(self, sample: SystemTelemetry) -> None:
        self.samples.append(sample)
        if self.seconds == 0 and self.mark is None:
            self.mark = sample.timestamp
        self.error = ""
        self.draw(sample)
        self.grid.visible = self.expanded

    def draw(self, sample: SystemTelemetry) -> None:
        data = self.window()
        cpu = measured(sample.cpu_percent, "%")
        temp = measured(sample.temperature_c, "°C")
        ram = measured(sample.ram_used_bytes, "МиБ", scale=MEBIBYTE)
        if sample.ram_total_bytes and sample.ram_used_bytes is not None:
            ram = f"{sample.ram_used_bytes / 2**30:.1f} / {sample.ram_total_bytes / 2**30:.1f} ГБ"
        network = {True: "Активна", False: "Нет связи", None: "—"}[sample.network_operational]
        self.summary.value = (
            ("" if self.compact else f"Обновлено {sample.timestamp.astimezone():%H:%M:%S}")
            if self.expanded
            else f"ЦП {cpu} · {temp}"
        )
        for value, text, line, key in zip(
            self.values,
            [cpu, ram, temp, network],
            self.lines,
            ["cpu_percent", "ram_used_bytes", "temperature_c", "network_rx_bytes"],
            strict=True,
        ):
            value.value = text
            series = [v for s in data if (v := getattr(s, key)) is not None]
            if key == "network_rx_bytes":
                series = [max(0, b - a) for a, b in zip(series, series[1:])]
            line.src = self.spark([v for _, v in extrema(list(enumerate(series)), 32)])

    def publish(self) -> None:
        if self.content.visible:
            if self.samples:
                self.draw(self.samples[-1])
            self.grid.visible = self.expanded and bool(self.samples) and not self.error
            if self.error:
                self.summary.value = "Нет связи"
            if self.content.parent is not None:
                self.content.update()
        if self.panel:
            self.panel.sync()
            if self.panel.content.parent is not None:
                self.panel.content.update()

    async def poll(self, robot: RobotConnection) -> None:
        self.samples.clear()
        self.mark = None
        self.error = ""
        self.summary.value = "Ждём данные…"
        self.grid.visible = False
        async with robot.http_client() as http:
            while True:
                try:
                    sample = await robot.telemetry(http)
                except RobotError as exc:
                    self.error = str(exc)
                else:
                    self.error = ""
                    self.samples.append(sample)
                    if self.seconds == 0 and self.mark is None:
                        self.mark = sample.timestamp
                self.publish()
                await asyncio.sleep(1)


class TelemetryPanel:
    SERIES = {k: v for k, v in SYSTEM_SERIES.items() if k != "ram_total_bytes"}

    def __init__(self, robot: RobotConnection, drawer: TelemetryDrawer | None = None) -> None:
        self.source = drawer or TelemetryDrawer(False)
        self.samples = self.source.samples
        self.ranges = [
            ft.Container(
                ft.Text(label, size=13, weight=ft.FontWeight.W_600, text_align=ft.TextAlign.CENTER),
                alignment=ft.Alignment.CENTER,
                height=40,
                border_radius=10,
                col={"xs": 4, "md": 2},
                data=seconds,
                on_click=self.source.select_period,
            )
            for seconds, label in WINDOWS.items()
        ]
        self.period = ft.Container(
            ft.Column(
                [
                    ft.Row(
                        [
                            ft.Text("Период", weight=ft.FontWeight.W_700, expand=True),
                            ft.TextButton(
                                "Поставить отметку",
                                icon=ft.Icons.FLAG_OUTLINED,
                                on_click=self.source.mark_now,
                            ),
                        ]
                    ),
                    ft.ResponsiveRow(
                        self.ranges, spacing=4, run_spacing=4, breakpoints={"xs": 0, "md": 640}
                    ),
                ],
                spacing=4,
            ),
            bgcolor=SURFACE,
            border=ft.Border.all(1, LINE),
            border_radius=16,
            padding=10,
        )
        self.status = ft.Text("Получаем телеметрию…", color=MUTED)
        self.readings = ft.ResponsiveRow(
            spacing=12,
            run_spacing=12,
            breakpoints={"xs": 0, "sm": 300, "md": 670},
            visible=False,
        )
        self.reading_values: list[tuple[ft.Text, ft.Text]] = []
        for label in ("Загрузка ЦП", "ОЗУ", "Температура", "Сеть"):
            value = ft.Text(
                size=17,
                weight=ft.FontWeight.W_700,
                max_lines=1,
                overflow=ft.TextOverflow.ELLIPSIS,
            )
            unit = ft.Text(color=MUTED, size=12)
            self.reading_values.append((value, unit))
            self.readings.controls.append(
                ft.Container(
                    ft.Column([ft.Text(label, color=MUTED, size=13), value, unit], spacing=2),
                    col={"xs": 12, "sm": 6, "md": 3},
                    height=95,
                    border_radius=CONTROL_RADIUS,
                    padding=12,
                )
            )
        self.connections = ft.ResponsiveRow(spacing=16, run_spacing=14)
        self.system = ft.Column(
            [section_title("Система и сеть"), self.connections],
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            spacing=14,
            visible=False,
        )
        self.plots = {
            key: SeriesPlot(label, color=color) for key, (label, _, _, color) in self.SERIES.items()
        }
        self.chart_grid = ft.ResponsiveRow(
            [plot.content for plot in self.plots.values()], spacing=12, run_spacing=12
        )
        self.chart = ft.Column(
            [section_title("Графики"), self.chart_grid],
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            spacing=12,
            visible=False,
        )
        self.metrics = ft.Column(horizontal_alignment=ft.CrossAxisAlignment.STRETCH, visible=False)
        self.content = ft.Column(
            [self.period, self.status, self.readings, self.chart, self.system, self.metrics],
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            spacing=22,
        )

    def start(self) -> None:
        self.source.panel = self
        self.sync()
        if self.content.parent is not None:
            self.content.update()

    def close(self) -> None:
        if self.source.panel is self:
            self.source.panel = None

    def sync(self) -> None:
        for option in self.ranges:
            selected = option.data == self.source.seconds
            option.bgcolor = PRIMARY if selected else SUBTLE
            option.content.color = ft.Colors.ON_PRIMARY if selected else TEXT
        if self.samples:
            self.render(self.samples[-1])
            window = self.source.window()
            self.status.value = f"{window[0].timestamp.astimezone():%H:%M:%S} — {window[-1].timestamp.astimezone():%H:%M:%S} · {len(window)} отсч."
        if self.source.error:
            self.status.value = "Обновление приостановлено. " + self.source.error
            self.status.color = ERROR

    def render(self, sample: SystemTelemetry) -> None:
        ram = "Нет данных"
        ram_unit = ""
        if sample.ram_used_bytes is not None and sample.ram_total_bytes is not None:
            ram = (
                f"{sample.ram_used_bytes / MEBIBYTE:.0f} / {sample.ram_total_bytes / MEBIBYTE:.0f}"
            )
            ram_unit = "МиБ"
        network, network_color, network_tint = {
            True: ("Активна", SUCCESS, SUCCESS_TINT),
            False: ("Неактивна", ERROR, ERROR_TINT),
            None: ("Нет данных", MUTED, SUBTLE),
        }[sample.network_operational]
        self.status.value = f"Обновлено {sample.timestamp.astimezone():%H:%M:%S}"
        self.status.color = MUTED
        readings = [
            (measured(sample.cpu_percent, "%"), "", PRIMARY, PRIMARY_TINT),
            (ram, ram_unit, TEAL, TEAL_TINT),
            (measured(sample.temperature_c, "°C"), "", AMBER, AMBER_TINT),
            (network, "", network_color, network_tint),
        ]
        connections = [
            ("Сетевые интерфейсы", ", ".join(sample.interfaces) or "Нет данных"),
            ("Принято с запуска ОС", measured(sample.network_rx_bytes, "МиБ", scale=MEBIBYTE)),
            ("Передано с запуска ОС", measured(sample.network_tx_bytes, "МиБ", scale=MEBIBYTE)),
            ("Режим агента", "Yahboom" if sample.robot == "yahboom" else "Mock Robot"),
            ("Оборудование в RoboLab", "Занято" if sample.hardware_busy else "Свободно"),
            ("Камера", "Настроена" if sample.camera_available else "Не настроена"),
        ]
        for card, (value_text, unit_text), (value, unit, color, tint) in zip(
            self.readings.controls, self.reading_values, readings, strict=True
        ):
            value_text.value = value_text.tooltip = value
            value_text.color = color
            unit_text.value = unit
            unit_text.visible = bool(unit)
            card.bgcolor = tint
        self.connections.controls = [
            field(label, value, col={"xs": 6, "sm": 4}) for label, value in connections
        ]
        self.readings.visible = self.chart.visible = self.system.visible = self.metrics.visible = (
            True
        )

        self.metrics.controls = [
            section_title("Метрики скрипта"),
            *([ft.Text(str(sample.run_id), color=MUTED, size=12)] if sample.run_id else []),
            (
                table([(name, scalar(value)) for name, value in sorted(sample.metrics.items())])
                if sample.metrics
                else ft.Text("Метрик пока нет.", color=MUTED)
            ),
        ]
        self.render_graphs(sample.run_id)

    def render_graphs(self, run_id: UUID | None) -> None:
        samples = self.source.window()
        for key, (_, unit, scale, _) in self.SERIES.items():
            points = [
                (
                    sample.timestamp,
                    None if (value := getattr(sample, key)) is None else value / scale,
                )
                for sample in samples
            ]
            self.plots[key].set_values(
                points, unit=unit, limits=(0, 100) if key == "cpu_percent" else None
            )

        names = {name for sample in samples if sample.run_id == run_id for name in sample.metrics}
        metric_keys = {f"metric:{name}" for name in names}
        if metric_keys != self.plots.keys() - self.SERIES.keys():
            for key in self.plots.keys() - self.SERIES.keys() - metric_keys:
                del self.plots[key]
            for name in sorted(names):
                key = f"metric:{name}"
                if key not in self.plots:
                    self.plots[key] = SeriesPlot(name, color=TEAL)
            self.chart_grid.controls = [
                self.plots[key].content for key in (*self.SERIES, *sorted(metric_keys))
            ]
        for name in names:
            points = [
                (sample.timestamp, sample.metrics.get(name) if sample.run_id == run_id else None)
                for sample in samples
            ]
            self.plots[f"metric:{name}"].set_values(points)


class HistoryRange:
    def __init__(self, details: ExperimentDetails):
        self.details = details
        times = sorted({s.timestamp for s in [*details.telemetry, *details.samples, *details.logs]})
        self.start = times[0] if times else details.run.started_at
        self.span = (times[-1] - times[0]).total_seconds() if times else 0
        self.label = ft.Text(size=14, color=TEXT, weight=ft.FontWeight.W_600, expand=True)
        self.slider = ft.RangeSlider(
            start_value=0,
            end_value=self.span,
            min=0,
            max=max(self.span, 0.01),
            round=3,
            on_change=self.preview,
            on_change_end=self.apply,
            visible=self.span > 0,
        )
        self.charts = ft.Column(horizontal_alignment=ft.CrossAxisAlignment.STRETCH, spacing=14)
        self.content = ft.Column(
            [
                ft.Container(
                    ft.Column(
                        [
                            ft.Row([self.label, ft.TextButton("Весь запуск", on_click=self.reset)]),
                            self.slider,
                        ],
                        spacing=0,
                    ),
                    bgcolor=SURFACE,
                    border_radius=CONTROL_RADIUS,
                    padding=12,
                ),
                self.charts,
            ],
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            spacing=16,
        )
        self.render()

    def bounds(self):
        return (
            self.start + timedelta(seconds=self.slider.start_value),
            self.start + timedelta(seconds=self.slider.end_value),
        )

    def update_label(self):
        lo, hi = self.bounds()
        self.label.value = f"{lo.astimezone():%H:%M:%S} — {hi.astimezone():%H:%M:%S}  ·  {(hi - lo).total_seconds():.1f} с"

    async def preview(self, event):
        self.update_label()
        self.label.update()

    async def reset(self, event):
        self.slider.start_value = 0
        self.slider.end_value = self.span
        await self.apply(event)

    async def apply(self, event):
        self.render()
        self.content.update()

    def render(self):
        self.update_label()
        lo, hi = self.bounds()
        telemetry = [s for s in self.details.telemetry if lo <= s.timestamp <= hi]
        samples = [s for s in self.details.samples if lo <= s.timestamp <= hi]
        logs = [
            f"{timestamp(s.timestamp)} · {s.level} · {s.source} · {s.message}"
            for s in self.details.logs
            if lo <= s.timestamp <= hi
        ]
        self.charts.controls = [
            section_title("Системная телеметрия"),
            history_chart(telemetry, system=True),
            section_title("Графики метрик"),
            history_chart(samples),
            section_title(f"Журнал эксперимента · {len(logs)}"),
            scroll_lines(logs),
            section_title(f"Отсчёты метрик · {len(samples)}"),
            scroll_lines(
                [f"{timestamp(s.timestamp)} · {s.name} · {scalar(s.value)}" for s in samples]
            ),
        ]


def run_summary(details: ExperimentDetails) -> dict[str, str]:
    values = {}
    for key, title in [
        ("cpu_percent", "Средняя загрузка ЦП"),
        ("ram_used_bytes", "Пик ОЗУ"),
        ("temperature_c", "Пик температуры"),
    ]:
        series = [s.value for s in details.telemetry if s.name == key]
        _, unit, scale, _ = SYSTEM_SERIES[key]
        if series:
            value = sum(series) / len(series) if key == "cpu_percent" else max(series)
            values[title] = measured(value, unit, scale=scale)
    values["Предупреждения"] = str(sum(line.level == "WARNING" for line in details.logs))
    values["Ошибки"] = str(sum(line.level == "ERROR" for line in details.logs))
    return values


def relative_series(details: ExperimentDetails):
    grouped = {}
    for system, records in ((True, details.telemetry), (False, details.samples)):
        for record in records:
            if not isfinite(record.value):
                continue
            title, unit, scale, _ = (
                SYSTEM_SERIES.get(record.name, (record.name, "", 1, PRIMARY))
                if system
                else (record.name, "", 1, PRIMARY)
            )
            label = (f"{title}, {unit}" if unit else title) if system else f"Метрика · {title}"
            elapsed = max(0, (record.timestamp - details.run.started_at).total_seconds())
            grouped.setdefault(label, []).append((elapsed, record.value / scale))
    return {label: extrema(sorted(points), 60) for label, points in grouped.items()}


class ComparisonPlot:
    COLORS = (PRIMARY, "#3889C9", SUCCESS, "#A368CA", "#DA547B", AMBER)

    def __init__(self, series):
        self.series = series
        labels = sorted({label for data in series for label in data})
        self.width = 320
        self.graph = cv.Canvas(height=144, on_resize=self.resize)
        self.choice = ft.Dropdown(
            label="Сравнить по показателю",
            dense=True,
            value=next((label for label in labels if label.startswith("Загрузка ЦП")), labels[0]),
            options=[ft.DropdownOption(key=k, text=k) for k in labels],
            on_select=self.choose,
        )
        self.legend = ft.Row(wrap=True, spacing=14, run_spacing=6)
        self.axis = ft.Text(size=12, color=MUTED)
        self.content = ft.Container(
            ft.Column(
                [self.choice, self.graph, self.axis, self.legend],
                horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            ),
            bgcolor=SURFACE,
            padding=14,
            border_radius=CONTROL_RADIUS,
        )
        self.draw()

    async def resize(self, event: cv.CanvasResizeEvent):
        if event.width > 20 and event.width != self.width:
            self.width = event.width
            self.draw()
            self.content.update()

    async def choose(self, event):
        self.draw()
        self.content.update()

    def draw(self):
        lines = [data.get(self.choice.value, []) for data in self.series]
        points = [p for line in lines for p in line]
        end = max(x for x, _ in points)
        low = min(y for _, y in points)
        high = max(y for _, y in points)
        scale = max(abs(low), abs(high), 1)
        span = high / scale - low / scale
        guide = ft.Paint(color=LINE, stroke_width=1)
        shapes = [cv.Line(4, y, self.width - 4, y, guide) for y in (6, 39, 72, 105, 138)]
        self.legend.controls = []
        for i, line in enumerate(lines):
            color = self.COLORS[i % len(self.COLORS)]
            ink = ft.Paint(color=color, stroke_width=2)
            previous = None
            for t, v in line:
                x = 4 + (self.width - 8) * t / (end or 1)
                y = 138 - 132 * ((v / scale - low / scale) / span if span else 0.5)
                if previous is not None:
                    shapes.append(cv.Line(*previous, x, y, ink))
                previous = (x, y)
            if previous:
                shapes.append(cv.Circle(*previous, 3, ink))
            self.legend.controls.append(
                ft.Text(
                    f"● № {i + 1}  {scalar(line[-1][1]) if line else 'нет данных'}",
                    color=color if line else MUTED,
                    weight=ft.FontWeight.W_600,
                    size=13,
                )
            )
        self.graph.shapes = shapes
        self.axis.value = f"От старта до {end:.1f} с  ·  Шкала {scalar(low)}–{scalar(high)}  ·  Последние значения"


class ExperimentsPanel:
    def __init__(
        self,
        page: ft.Page,
        robot: RobotConnection,
        picker: ft.FilePicker,
        workspace: ft.Column | None = None,
        selection: dict[UUID, Experiment] | None = None,
    ) -> None:
        self.page = page
        self.robot = robot
        self.picker = picker
        self.workspace = workspace
        self.closed = False
        self.task: asyncio.Task[None] | None = None
        self.page_items: list[Experiment] = []
        self.offset = 0
        self.has_more = False
        self.selected = selection if selection is not None else {}
        self.checkboxes: dict[UUID, ft.Checkbox] = {}
        self.detail_id: UUID | None = None
        self.loading = ft.ProgressBar(visible=False, color=PRIMARY)
        self.notice = ft.Text(visible=False)
        self.body = ft.Column(horizontal_alignment=ft.CrossAxisAlignment.STRETCH, spacing=14)
        self.selection_count = ft.Text(color=MUTED)
        self.compare_button = ft.FilledButton(
            "Сравнить", height=44, on_click=self.compare, disabled=True
        )
        self.clear_button = ft.OutlinedButton(
            "Сбросить выбор", height=44, on_click=self.clear, disabled=True
        )
        self.content = ft.Column(
            [self.loading, self.notice, self.body],
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            spacing=14,
        )
        self.render_list()

    def start(self) -> None:
        self.submit(lambda: self.load(0))

    def close(self) -> asyncio.Task[None] | None:
        self.closed = True
        task, self.task = self.task, None
        if task is not None:
            task.cancel()
        return task

    def set_notice(self, message: str, *, error: bool = False) -> None:
        self.notice.value = message
        self.notice.color = ERROR if error else SUCCESS
        self.notice.visible = bool(message)

    def submit(self, action: Callable[[], Awaitable[None]]) -> None:
        if self.closed or self.task is not None:
            return
        self.set_notice("")
        self.loading.visible = self.body.disabled = True
        self.task = asyncio.create_task(self.perform(action))
        self.content.update()

    async def perform(self, action: Callable[[], Awaitable[None]]) -> None:
        try:
            await action()
            if not self.closed and self.workspace is not None:
                await self.workspace.scroll_to(offset=0)
        except RobotError as exc:
            self.set_notice(str(exc), error=True)
        finally:
            if not self.closed:
                self.task = None
                self.loading.visible = self.body.disabled = False
                self.content.update()

    async def load(self, offset: int) -> None:
        rows = await self.robot.history(limit=HISTORY_PAGE + 1, offset=offset)
        self.page_items, self.offset = rows[:HISTORY_PAGE], offset
        self.has_more = len(rows) > HISTORY_PAGE
        for run in self.page_items:
            if run.id in self.selected:
                self.selected[run.id] = run
        self.render_list()

    async def go_to_page(self, event: ft.ControlEvent) -> None:
        self.submit(lambda: self.load(event.control.data))

    def render_list(self) -> None:
        self.detail_id = None
        self.checkboxes.clear()
        rows = []
        for run in self.page_items:
            checkbox = ft.Checkbox(label="Для сравнения", on_change=self.choose, data=run)
            self.checkboxes[run.id] = checkbox
            rows.append(
                ft.Container(
                    border=ft.Border.only(bottom=ft.BorderSide(1, LINE)),
                    padding=ft.Padding.symmetric(vertical=14),
                    content=ft.ResponsiveRow(
                        [
                            ft.Column(
                                [
                                    section_title(run.script_name),
                                    ft.Text(
                                        f"{timestamp(run.started_at)} · {RUN_STATUS[run.status]} · "
                                        f"{run.elapsed_seconds:.1f} с",
                                        size=13,
                                        color=MUTED,
                                    ),
                                ],
                                spacing=5,
                                col={"xs": 12, "md": 7},
                            ),
                            ft.Container(
                                button_row(
                                    ft.OutlinedButton(
                                        "Открыть",
                                        height=44,
                                        tooltip=f"Открыть эксперимент «{run.script_name}»",
                                        data=run.id,
                                        on_click=self.open,
                                    ),
                                    checkbox,
                                ),
                                col={"xs": 12, "md": 5},
                            ),
                        ],
                        spacing=16,
                        run_spacing=4,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                )
            )
        self.body.controls = [
            ft.Row(
                [
                    self.selection_count,
                    ft.TextButton("Выбрать страницу", on_click=self.select_page),
                ],
                alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                wrap=True,
            ),
            button_row(self.compare_button, self.clear_button),
            *(
                [ft.Column(rows, spacing=0, horizontal_alignment=ft.CrossAxisAlignment.STRETCH)]
                if rows
                else [
                    ft.Container(
                        ft.Text("На этой странице нет экспериментов.", color=MUTED),
                        bgcolor=SUBTLE,
                        border_radius=CONTROL_RADIUS,
                        padding=16,
                    )
                ]
            ),
            ft.Text(
                f"Страница {self.offset // HISTORY_PAGE + 1}",
                color=MUTED,
                text_align=ft.TextAlign.CENTER,
            ),
            button_row(
                ft.OutlinedButton(
                    "Назад",
                    height=44,
                    tooltip="Предыдущая страница",
                    data=max(0, self.offset - HISTORY_PAGE),
                    on_click=self.go_to_page,
                    disabled=self.offset == 0,
                ),
                ft.OutlinedButton(
                    "Далее",
                    height=44,
                    tooltip="Следующая страница",
                    data=self.offset + HISTORY_PAGE,
                    on_click=self.go_to_page,
                    disabled=not self.has_more,
                ),
                ft.OutlinedButton(
                    "Обновить", height=44, data=self.offset, on_click=self.go_to_page
                ),
            ),
        ]
        self.update_selection()

    def update_selection(self) -> None:
        count = len(self.selected)
        self.selection_count.value = (
            f"Выбрано запусков · {count}" if count else "Выберите два или больше запусков"
        )
        self.compare_button.disabled = count < 2
        self.clear_button.disabled = count == 0
        for run_id, checkbox in self.checkboxes.items():
            checkbox.value = run_id in self.selected

    async def select_page(self, event: ft.ControlEvent) -> None:
        if self.closed or self.task is not None:
            return
        self.selected.update({run.id: run for run in self.page_items})
        self.update_selection()
        self.content.update()

    async def choose(self, event: ft.ControlEvent) -> None:
        if self.closed or self.task is not None:
            return
        run = event.control.data
        if event.control.value:
            self.selected[run.id] = run
        elif not event.control.value:
            self.selected.pop(run.id, None)
        self.update_selection()
        self.content.update()

    async def clear(self, event: ft.ControlEvent) -> None:
        if self.closed or self.task is not None:
            return
        self.selected.clear()
        self.update_selection()
        self.content.update()

    async def back(self, event: ft.ControlEvent) -> None:
        if self.closed or self.task is not None:
            return
        self.set_notice("")
        self.render_list()
        self.content.update()
        if self.workspace is not None:
            await self.workspace.scroll_to(offset=0)

    async def open(self, event: ft.ControlEvent) -> None:
        self.submit(lambda: self.load_detail(event.control.data))

    async def load_detail(self, run_id: UUID) -> None:
        details = await self.robot.experiment(run_id)
        self.detail_id = run_id
        if run_id in self.selected:
            self.selected[run_id] = details.run
        self.render_detail(details)

    def render_detail(self, details: ExperimentDetails) -> None:
        run = details.run
        items = [
            ("Состояние", RUN_STATUS[run.status]),
            ("Начало", timestamp(run.started_at)),
            ("Окончание", timestamp(run.finished_at)),
            ("Длительность", f"{run.elapsed_seconds:.2f} с"),
            ("Код выхода", scalar(run.exit_code)),
        ]
        self.body.controls = [
            button_row(
                ft.TextButton("К списку", height=44, on_click=self.back),
                *[
                    ft.OutlinedButton(
                        format.upper(),
                        height=44,
                        tooltip=f"Сохранить {format.upper()}",
                        data=format,
                        on_click=self.save,
                    )
                    for format in ("json", "csv")
                ],
            ),
            ft.Text(run.script_name, size=22, weight=ft.FontWeight.W_600, color=TEXT),
            ft.Text(f"{run.script_id} · {run.id}", size=12, color=MUTED, selectable=True),
            ft.Container(
                ft.ResponsiveRow(
                    [field(label, value, col={"xs": 6, "md": 4}) for label, value in items],
                    spacing=14,
                    run_spacing=14,
                ),
                bgcolor=SUBTLE,
                border_radius=CONTROL_RADIUS,
                padding=14,
            ),
            section_title("Параметры"),
            self.mapping(run.parameters),
            section_title("Последние значения метрик"),
            self.mapping(run.metrics),
            section_title("Интервал просмотра"),
            HistoryRange(details).content,
        ]

    @staticmethod
    def mapping(values: dict) -> ft.Control:
        if not values:
            return ft.Text("Нет записей.", color=MUTED)
        return table([(name, scalar(value)) for name, value in sorted(values.items())])

    async def compare(self, event: ft.ControlEvent) -> None:
        if len(self.selected) >= 2:
            self.submit(self.load_comparison)

    async def load_comparison(self) -> None:
        summaries = []
        series = []
        for i, run_id in enumerate(list(self.selected), 1):
            self.set_notice(f"Загрузка запусков · {i} / {len(self.selected)}")
            self.notice.update()
            details = await self.robot.experiment(run_id)
            self.selected[run_id] = details.run
            summaries.append(run_summary(details))
            series.append(relative_series(details))
        self.set_notice("")
        self.render_comparison(summaries, series)

    def render_comparison(self, summaries: list[dict[str, str]], series) -> None:
        runs = list(self.selected.values())
        fields = [
            {
                "Состояние": RUN_STATUS[r.status],
                "Длительность": f"{r.elapsed_seconds:.2f} с",
                "Код выхода": scalar(r.exit_code),
            }
            for r in runs
        ]
        groups = [
            ("Запуски", fields),
            ("Телеметрия и журнал", summaries),
            ("Параметры", [r.parameters for r in runs]),
            ("Последние метрики", [r.metrics for r in runs]),
        ]
        different = ft.Switch(label="Только различия", value=False)
        results = ft.Column(spacing=12, horizontal_alignment=ft.CrossAxisAlignment.STRETCH)

        def fill():
            results.controls = []
            for title, rows in groups:
                keys = list(dict.fromkeys(k for row in rows for k in row))
                if different.value:
                    keys = [k for k in keys if len({scalar(row.get(k)) for row in rows}) > 1]
                if not keys:
                    continue
                results.controls.append(section_title(title))
                for k in keys:
                    values = [scalar(row.get(k)) for row in rows]
                    cells = [
                        ft.Column(
                            [
                                ft.Text(f"№ {i}", size=12, color=MUTED),
                                ft.Text(
                                    v,
                                    size=15,
                                    color=TEAL if v != values[0] else TEXT,
                                    weight=ft.FontWeight.W_600,
                                    selectable=True,
                                ),
                            ],
                            col={
                                "xs": 6,
                                "sm": 12 // min(3, len(runs)),
                                "md": 12 // min(4, len(runs)),
                                "lg": 12 // min(6, len(runs)),
                            },
                            spacing=2,
                        )
                        for i, v in enumerate(values, 1)
                    ]
                    results.controls.append(
                        ft.Container(
                            ft.Column(
                                [
                                    ft.Text(k, size=14, weight=ft.FontWeight.W_600),
                                    ft.ResponsiveRow(cells, spacing=10, run_spacing=10),
                                ]
                            ),
                            padding=12,
                            bgcolor=SURFACE,
                            border_radius=CONTROL_RADIUS,
                        )
                    )
            if not results.controls:
                results.controls = [ft.Text("Различий в показателях нет.", color=MUTED)]

        async def toggle(event):
            fill()
            results.update()

        different.on_change = toggle
        fill()
        self.body.controls = [
            ft.Row(
                [
                    ft.TextButton("К списку", icon=ft.Icons.ARROW_BACK, on_click=self.back),
                    different,
                ],
                alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                wrap=True,
            ),
            section_title(f"Сравнение запусков · {len(runs)}"),
            ft.ResponsiveRow(
                [
                    ft.Container(
                        ft.Column(
                            [
                                ft.Text(
                                    f"№ {i}  ·  {r.script_name}",
                                    weight=ft.FontWeight.W_700,
                                    color=TEXT,
                                ),
                                ft.Text(timestamp(r.started_at), color=MUTED, size=13),
                                ft.TextButton(
                                    "Открыть журнал",
                                    icon=ft.Icons.ARTICLE_OUTLINED,
                                    data=r.id,
                                    on_click=self.open,
                                ),
                            ],
                            spacing=4,
                        ),
                        col={"xs": 12, "sm": 6, "lg": 4},
                        bgcolor=PRIMARY_TINT,
                        border_radius=CONTROL_RADIUS,
                        padding=12,
                    )
                    for i, r in enumerate(runs, 1)
                ],
                spacing=10,
                run_spacing=10,
            ),
            *([ComparisonPlot(series).content] if any(series) else []),
            ft.Text(
                "Цветом отмечены отличия от № 1. Ошибки и предупреждения подсчитаны по сохранённым строкам журнала.",
                color=MUTED,
                size=13,
            ),
            results,
        ]

    async def save(self, event: ft.ControlEvent) -> None:
        run_id = self.detail_id
        if run_id is not None:
            self.submit(lambda: self.save_file(run_id, event.control.data))

    async def save_file(self, run_id: UUID, format: Literal["csv", "json"]) -> None:
        data = await self.robot.export_experiment(run_id, format)
        try:
            path = await self.picker.save_file(
                dialog_title="Сохранить эксперимент",
                file_name=f"robolab-{run_id}.{format}",
                src_bytes=data,
                file_type=ft.FilePickerFileType.CUSTOM,
                allowed_extensions=[format],
            )
        except (OSError, RuntimeError, TimeoutError, ValueError):
            self.set_notice(f"Не удалось сохранить {format.upper()}.", error=True)
        else:
            if path is not None or self.page.web:
                self.set_notice(
                    "Загрузка передана браузеру." if self.page.web else "Файл сохранён."
                )
