from datetime import UTC, datetime
from typing import Literal

import flet as ft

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
    SUCCESS,
    SUCCESS_TINT,
    SURFACE,
    TEAL,
    TEXT,
    button_row,
)
from common.protocol import LOG_LIMIT, LogLine, RunState, SafetyState

JournalMode = Literal["summary", "full"]
TERMINAL = "#191A20"
TERMINAL_TEXT = "#FFF9EE"
TERMINAL_WARNING = "#FFD090"
TERMINAL_ERROR = "#FFABA6"
RUN_NOTES = {
    "running": ("Запуск начат.", "info"),
    "stopping": ("Запрошена остановка.", "warning"),
    "succeeded": ("Запуск завершён.", "success"),
    "stopped": ("Запуск остановлен.", "warning"),
    "failed": ("Ошибка запуска.", "error"),
}
NOTE_STYLES = {
    "info": (ft.Icons.INFO_OUTLINE, PRIMARY, PRIMARY_TINT, "Событие"),
    "success": (ft.Icons.CHECK_CIRCLE_OUTLINE, SUCCESS, SUCCESS_TINT, "Выполнено"),
    "warning": (ft.Icons.WARNING_AMBER_OUTLINED, AMBER, AMBER_TINT, "Предупреждение"),
    "error": (ft.Icons.ERROR_OUTLINE, ERROR, ERROR_TINT, "Ошибка"),
}
MANUAL_EVENTS = {"manual_started": "info", "manual_finished": "success"}


class RunJournal:
    def __init__(self) -> None:
        self.summary = ft.Column(spacing=8, horizontal_alignment=ft.CrossAxisAlignment.STRETCH)
        self.full = ft.Column(spacing=4)
        self.summary_empty = ft.Text("Важные события появятся после запуска.", color=MUTED)
        self.full_empty = ft.Text("Ожидание вывода…", color=TERMINAL_TEXT, font_family="monospace")
        self.gap = ft.Text("Часть предыдущих сообщений пропущена.", color=AMBER, visible=False)
        self.summary_button = ft.OutlinedButton(
            ft.Text("Важные события", text_align=ft.TextAlign.CENTER, weight=ft.FontWeight.W_600),
            min_height=42,
            on_click=self.show_summary,
        )
        self.full_button = ft.OutlinedButton(
            ft.Text("Полный журнал", text_align=ft.TextAlign.CENTER, weight=ft.FontWeight.W_600),
            min_height=42,
            on_click=self.show_full,
        )
        self.timeline = ft.Container(
            content=ft.Column([self.summary_empty, self.summary], spacing=6),
            padding=12,
            border=ft.Border.all(1, LINE),
            border_radius=CONTROL_RADIUS,
            bgcolor=SURFACE,
        )
        self.terminal = ft.Container(
            content=ft.Column(
                [self.full_empty, ft.SelectionArea(content=self.full)],
                spacing=6,
            ),
            padding=12,
            bgcolor=TERMINAL,
            border_radius=CONTROL_RADIUS,
        )
        self.follow = ft.Switch(
            label="К новым", value=False, tooltip="Прокручивать страницу к новым событиям"
        )
        self.search = ft.TextField(
            hint_text="Найти в журнале",
            prefix_icon=ft.Icons.SEARCH,
            dense=True,
            expand=True,
            on_change=self.filter_lines,
        )
        self.issues = ft.IconButton(
            ft.Icons.WARNING_AMBER_ROUNDED,
            tooltip="Только ошибки и предупреждения",
            selected=False,
            on_click=self.toggle_issues,
        )
        self.counter = ft.Text(color=MUTED, size=12)
        self.filters = ft.Row([self.search, self.counter, self.issues], spacing=6)
        self.content = ft.Column(
            [
                ft.Row(
                    [
                        ft.Text("Журнал", size=21, weight=ft.FontWeight.W_700, color=TEXT),
                        self.follow,
                    ],
                    alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                ),
                button_row(self.summary_button, self.full_button),
                self.gap,
                self.filters,
                self.timeline,
                self.terminal,
            ],
            spacing=9,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
        )
        self.set_mode("summary")

    def set_mode(self, mode: JournalMode) -> None:
        self.timeline.visible = mode == "summary"
        self.terminal.visible = self.filters.visible = mode == "full"
        for active, button in (
            (self.timeline.visible, self.summary_button),
            (self.terminal.visible, self.full_button),
        ):
            button.style = ft.ButtonStyle(
                shape=ft.RoundedRectangleBorder(radius=CONTROL_RADIUS),
                bgcolor=PRIMARY_TINT if active else SURFACE,
                color=TEAL if active else MUTED,
                side=ft.BorderSide(1, PRIMARY if active else LINE),
                padding=ft.Padding.symmetric(horizontal=6, vertical=8),
            )

    async def show_summary(self, event: ft.ControlEvent) -> None:
        self.set_mode("summary")
        self.content.update()

    async def show_full(self, event: ft.ControlEvent) -> None:
        self.set_mode("full")
        self.content.update()

    def matches(self, line: ft.Text) -> bool:
        return (not self.issues.selected or line.data in {"WARNING", "ERROR"}) and (
            self.search.value or ""
        ).casefold() in line.value.casefold()

    def update_count(self):
        count = sum(item.visible for item in self.full.controls)
        self.counter.value = f"{count}/{len(self.full.controls)}"
        self.full_empty.visible = not count
        self.full_empty.value = "Нет совпадений" if self.full.controls else "Ожидание вывода…"

    async def filter_lines(self, event):
        for item in self.full.controls:
            item.visible = self.matches(item)
        self.update_count()
        self.content.update()

    async def toggle_issues(self, event):
        self.issues.selected = not self.issues.selected
        self.issues.bgcolor = AMBER_TINT if self.issues.selected else None
        await self.filter_lines(event)

    def reset(self) -> None:
        self.search.value = ""
        self.issues.selected = False
        self.issues.bgcolor = None
        self.summary.controls.clear()
        self.full.controls.clear()
        self.update_count()
        self.summary_empty.visible = self.full_empty.visible = True
        self.gap.visible = False

    def note(self, message: str, kind: str, when: datetime) -> None:
        icon, color, background, label = NOTE_STYLES[kind]
        self.summary.controls.append(
            ft.Container(
                content=ft.Row(
                    [
                        ft.Icon(icon, color=color, size=18, semantics_label=label),
                        ft.Column(
                            [
                                ft.Text(
                                    when.astimezone().strftime("%H:%M:%S"), size=11, color=MUTED
                                ),
                                ft.Text(message, size=14, color=TEXT),
                            ],
                            expand=True,
                            spacing=3,
                            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
                        ),
                    ],
                    spacing=8,
                    vertical_alignment=ft.CrossAxisAlignment.START,
                ),
                padding=ft.Padding.symmetric(horizontal=9, vertical=7),
                bgcolor=background,
                border_radius=CONTROL_RADIUS,
            )
        )
        del self.summary.controls[:-LOG_LIMIT]
        self.summary_empty.visible = False

    def record_run(self, previous: RunState | None, current: RunState | None) -> None:
        if current is None or (
            previous is not None and previous.id == current.id and previous.status == current.status
        ):
            return
        message, kind = RUN_NOTES[current.status]
        if current.status == "failed" and current.exit_code is not None:
            message = f"{message} Код завершения {current.exit_code}."
        when = current.started_at if current.status == "running" else datetime.now(UTC)
        self.note(message, kind, when)

    def record_safety(self, previous: SafetyState | None, state: SafetyState | None) -> None:
        if state is None:
            return
        if state.latched and (
            previous is None or not previous.latched or previous.reason != state.reason
        ):
            detail = f" {state.reason}" if state.reason else ""
            self.note(f"Аварийная блокировка включена.{detail}", "error", datetime.now(UTC))
        if (
            state.latched
            and state.motor_disable_confirmed
            and (previous is None or previous.motor_disable_confirmed is not True)
        ):
            self.note("Отключение приводов подтверждено.", "success", datetime.now(UTC))
        if not state.latched and previous is not None and previous.latched:
            self.note("Аварийная блокировка снята.", "info", datetime.now(UTC))

    def record_line(self, line: LogLine) -> None:
        stamp = line.timestamp.astimezone().strftime("%H:%M:%S")
        color = {"ERROR": TERMINAL_ERROR, "WARNING": TERMINAL_WARNING}.get(
            line.level, TERMINAL_TEXT
        )
        self.full.controls.append(
            ft.Text(
                f"{stamp}  {line.level}  {line.source}  {line.message}",
                size=13,
                color=color,
                font_family="monospace",
                data=line.level,
            )
        )
        del self.full.controls[:-LOG_LIMIT]
        self.full.controls[-1].visible = self.matches(self.full.controls[-1])
        self.update_count()
        kind = {"WARNING": "warning", "ERROR": "error"}.get(line.level)
        if kind is None and line.event is not None:
            kind = MANUAL_EVENTS.get(line.event)
        if kind is not None or line.source == "agent":
            kind = kind or "info"
            self.note(line.message, kind, line.timestamp)
