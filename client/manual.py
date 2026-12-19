import asyncio
from collections.abc import Awaitable, Callable
from typing import Literal

import flet as ft

from client.appearance import (
    AMBER,
    AMBER_TINT,
    BACKGROUND,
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
    TEXT,
    surface_shadow,
)
from client.connection import RobotConnection, RobotError
from common.protocol import (
    MANUAL_HEARTBEAT_TIMEOUT,
    ManualDirection,
    RunStarted,
    RunState,
)

ManualCommand = ManualDirection | Literal["stop"]
COMMANDS: dict[str, ManualCommand] = {
    "вперед": "forward",
    "назад": "backward",
    "влево": "left",
    "вправо": "right",
    "стоп": "stop",
}
TITLES: dict[ManualCommand, str] = {
    "forward": "Вперёд",
    "backward": "Назад",
    "left": "Влево на 45°",
    "right": "Вправо на 45°",
    "stop": "Стоп",
}
CONTROL_ICONS = {
    "forward": ft.Icons.ARROW_UPWARD_ROUNDED,
    "backward": ft.Icons.ARROW_DOWNWARD_ROUNDED,
    "left": ft.Icons.ARROW_BACK_ROUNDED,
    "right": ft.Icons.ARROW_FORWARD_ROUNDED,
    "stop": ft.Icons.STOP_ROUNDED,
}
HEARTBEAT_PERIOD = 0.25


def spoken_command(phrase: str) -> ManualCommand | None:
    return COMMANDS.get(phrase.strip().casefold().replace("ё", "е"))


def dial_svg(dark: bool = False) -> str:
    face, edge, ring, shade, tick = (
        ("#514F4F", "#27272A", "#666467", "#0A090B", "#D3C7B9")
        if dark
        else ("#FFFEF8", "#EEDFCB", "#FFF9EF", "#AB8B67", "#634E3C")
    )
    marks = "".join(
        f'<path transform="rotate({i * 6} 150 150)" d="M150 2v{12 if i % 15 == 0 else 6}" stroke="{tick}" stroke-width="{3 if i % 15 == 0 else 1}" stroke-linecap="round"/>'
        for i in range(60)
    )
    key = "M99 74 Q78 37 121 31 Q150 25 179 31 Q222 37 201 74 L185 99 Q179 109 166 104 Q150 98 134 104 Q121 109 115 99Z"
    keys = "".join(
        f'<g transform="rotate({angle} 150 150)"><path d="{key}" fill="{shade}" transform="translate(0 4)"/>'
        f'<path d="{key}" fill="url(#key)" stroke="{ring}" stroke-width="2"/></g>'
        for angle in (0, 90, 180, 270)
    )
    return f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 300 300" width="300" height="300">
    <defs>
    <linearGradient id="key" x1="0" y1="0" x2="0.2" y2="1"><stop stop-color="{face}"/><stop offset="1" stop-color="{edge}"/></linearGradient>
    <radialGradient id="base"><stop stop-color="{shade}"/><stop offset=".62" stop-color="{shade}"/><stop offset="1" stop-color="{edge}"/></radialGradient>
    <radialGradient id="red" cx=".44" cy=".24" r=".8"><stop stop-color="#FF7558"/><stop offset=".58" stop-color="#F33119"/><stop offset="1" stop-color="#BF1708"/></radialGradient>
    </defs>{marks}
    <circle cx="150" cy="152" r="128" fill="url(#base)" stroke="{shade}" stroke-width="2"/>
    <circle cx="150" cy="150" r="125" fill="none" stroke="{ring}" stroke-width="3"/>
    <circle cx="150" cy="150" r="119" fill="none" stroke="{shade}" stroke-width="1"/>
    {keys}
    <circle cx="150" cy="153" r="46" fill="#86190F"/>
    <circle cx="150" cy="149" r="44" fill="url(#red)" stroke="#FF947A" stroke-width="2"/>
    </svg>"""


def contour_svg(dark: bool) -> str:
    color = "#69574B" if dark else "#D0A579"
    paths = "".join(
        f'<path d="M-40 {i * 12 - 46} C85 {i * 12 + 10} 73 {i * 12 - 40} 162 {i * 12 - 8} S232 {i * 12 + 97} 400 {i * 12 + 51}" />'
        for i in range(34)
    )
    return f'<svg xmlns="http://www.w3.org/2000/svg" width="360" height="360"><g fill="none" stroke="{color}" stroke-width=".85" opacity=".28">{paths}</g></svg>'


class ManualPanel:
    def __init__(
        self,
        page: ft.Page,
        ready_robot: Callable[[], RobotConnection | None],
        refresh: Callable[[], None],
        *,
        stop_script: Callable[[], Awaitable[bool]] | None = None,
    ) -> None:
        self.ready_robot = ready_robot
        self.refresh = refresh
        self.stop_script = stop_script
        self.voice = None
        if not page.web:
            from client.voice import VoiceInput

            self.voice = VoiceInput(page, self.on_phrase, self.on_voice_error)
            if self.voice.control is not None:
                page.services.append(self.voice.control)
        self.voice_lock = asyncio.Lock()
        self.voice_requested = False
        self.script_voice = False
        self.last_phrase: tuple[ManualCommand, float] | None = None
        self.lock = asyncio.Lock()
        self.generation = 0
        self.owned: tuple[RobotConnection, RunStarted, ManualDirection] | None = None
        self.heartbeat_task: asyncio.Task[None] | None = None
        self.status = ft.Text(color=TEXT, size=13, expand=True)
        self.status_icon = ft.Icon(ft.Icons.INFO_OUTLINE, size=18, color=PRIMARY)
        self.mode_status = ft.Text(color=MUTED, size=13, visible=False)
        self.voice_status = ft.Text(color=TEXT, size=13, expand=True)
        self.voice_icon = ft.Icon(ft.Icons.RECORD_VOICE_OVER_OUTLINED, size=18, color=PRIMARY)
        self.voice_problem = False
        self.microphone = ft.IconButton(
            icon=ft.Icons.MIC_NONE_ROUNDED,
            selected_icon=ft.Icons.MIC_ROUNDED,
            icon_size=29,
            width=64,
            height=64,
            tooltip="Включить голос",
            on_click=self.toggle_voice,
        )
        self.voice_mode = ft.Text(
            "Голос",
            size=12,
            color=MUTED,
            text_align=ft.TextAlign.CENTER,
            weight=ft.FontWeight.W_600,
        )
        self.microphone_controls = ft.Column(
            [self.microphone, self.voice_mode],
            tight=True,
            expand=True,
            spacing=6,
            horizontal_alignment=ft.CrossAxisAlignment.CENTER,
        )
        self.buttons = {
            command: ft.TextButton(
                content=ft.Column(
                    [ft.Icon(CONTROL_ICONS[command], size=22)]
                    + (
                        [ft.Text("СТОП", size=10, weight=ft.FontWeight.W_700)]
                        if command == "stop"
                        else []
                    ),
                    spacing=0,
                    horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                    alignment=ft.MainAxisAlignment.CENTER,
                ),
                data=command,
                tooltip=title,
                on_click=self.press,
                disabled=True,
                style=ft.ButtonStyle(
                    shape=ft.CircleBorder(),
                    padding=ft.Padding.all(0),
                    bgcolor=ft.Colors.TRANSPARENT,
                    elevation=0,
                    color={
                        ft.ControlState.DEFAULT: "#FFFFFF" if command == "stop" else TEXT,
                        ft.ControlState.DISABLED: "#FFFFFF" if command == "stop" else MUTED,
                    },
                ),
            )
            for command, title in TITLES.items()
        }
        self.dial = ft.Image(src=dial_svg(), width=260, height=260)
        self.direction_pad = ft.Stack([self.dial, *self.buttons.values()], width=260, height=260)
        self.voice_feedback = self.feedback_box(self.voice_icon, self.voice_status)
        self.motion_feedback = self.feedback_box(self.status_icon, self.status)
        self.voice_pill = ft.Container(
            ft.Row(
                [self.microphone, self.voice_mode],
                tight=True,
                spacing=8,
                alignment=ft.MainAxisAlignment.CENTER,
            ),
            bgcolor=SURFACE,
            border=ft.Border.all(1, LINE),
            shadow=surface_shadow(),
            border_radius=28,
            padding=ft.Padding.only(left=5, top=3, bottom=3, right=22),
            on_click=self.toggle_voice,
        )
        self.controls = ft.Row(
            [self.direction_pad, self.microphone_controls],
            alignment=ft.MainAxisAlignment.CENTER,
            spacing=12,
        )
        self.controls_box = ft.Container(
            self.controls, alignment=ft.Alignment.CENTER, padding=ft.Padding.symmetric(vertical=8)
        )
        self.contours = ft.Image(
            src=contour_svg(False), fit=ft.BoxFit.COVER, left=0, right=0, top=0, bottom=0
        )
        self.dial_area = ft.Stack([self.contours, self.controls_box])

        self.set_compact((getattr(page, "width", None) or 1024) < 640)
        self.content = ft.Container(
            ft.Column(
                [
                    self.dial_area,
                    self.mode_status,
                    self.voice_feedback,
                    self.motion_feedback,
                ],
                spacing=9,
                horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            ),
            bgcolor=BACKGROUND,
            padding=4,
            visible=False,
        )

    def set_theme(self, dark: bool) -> None:
        self.dial.src = dial_svg(dark)
        self.contours.src = contour_svg(dark)

    def set_compact(self, compact: bool) -> None:
        size = 170 if compact else 268
        self.direction_pad.width = self.direction_pad.height = self.dial.width = (
            self.dial.height
        ) = size
        self.microphone_controls.expand = True if compact else False
        self.microphone.width = self.microphone.height = 64 if compact else 44
        self.microphone.icon_size = 29 if compact else 24
        self.voice_mode.size = 13 if compact else 15
        self.microphone_controls.width = None if compact else 180
        self.controls_box.content = (
            self.controls
            if compact
            else ft.Column(
                [self.direction_pad, self.voice_pill],
                spacing=10,
                tight=True,
                horizontal_alignment=ft.CrossAxisAlignment.CENTER,
            )
        )

        for key, (x, y) in {
            "forward": (0, -1),
            "left": (-1, 0),
            "right": (1, 0),
            "backward": (0, 1),
            "stop": (0, 0),
        }.items():
            button = self.buttons[key]
            d = size * 0.286
            button.width = button.height = d
            button.left = (size - d) / 2 + x * size * 0.29
            button.top = (size - d) / 2 + y * size * 0.29
            button.content.controls[0].size = 19 if compact else 26

    @staticmethod
    def feedback_box(icon: ft.Icon, text: ft.Text) -> ft.Container:
        return ft.Container(
            ft.Semantics(
                content=ft.Row(
                    [icon, text], spacing=8, vertical_alignment=ft.CrossAxisAlignment.START
                ),
                live_region=True,
            ),
            padding=ft.Padding.symmetric(horizontal=10, vertical=8),
            bgcolor=PRIMARY_TINT,
            border_radius=10,
            visible=False,
        )

    def motion_result(
        self, message: str, kind: Literal["info", "success", "warning", "error"]
    ) -> None:
        icon, color, tint = {
            "info": (ft.Icons.INFO_OUTLINE, PRIMARY, PRIMARY_TINT),
            "success": (ft.Icons.CHECK_CIRCLE_OUTLINE, SUCCESS, SUCCESS_TINT),
            "warning": (ft.Icons.STOP_CIRCLE_OUTLINED, AMBER, AMBER_TINT),
            "error": (ft.Icons.ERROR_OUTLINE, ERROR, ERROR_TINT),
        }[kind]
        self.status.value = message
        self.status_icon.icon, self.status_icon.color = icon, color
        self.motion_feedback.bgcolor = tint

    def update(
        self,
        available: bool,
        *,
        mock: bool = False,
        motion_disabled: bool = False,
        script_voice: bool = False,
    ) -> None:
        self.script_voice = script_voice
        voice_visible = self.voice is not None and (
            available or script_voice or self.voice_requested
        )
        self.content.visible = available or motion_disabled or voice_visible
        self.mode_status.visible = motion_disabled or (available and mock)
        self.mode_status.value = (
            "Движение отключено в настройках агента Yahboom."
            if motion_disabled
            else "Mock Robot имитирует движение."
        )
        self.direction_pad.visible = available
        self.controls_box.visible = available or voice_visible
        self.voice_pill.visible = self.microphone_controls.visible = self.microphone.visible = (
            voice_visible
        )
        self.voice_feedback.visible = voice_visible and bool(self.voice_status.value)
        self.voice_feedback.bgcolor = ERROR_TINT if self.voice_problem else PRIMARY_TINT
        self.voice_icon.color = ERROR if self.voice_problem else PRIMARY
        self.motion_feedback.visible = bool(self.status.value)
        disabled = self.ready_robot() is None
        for command, button in self.buttons.items():
            button.disabled = (
                disabled
                if command != "stop"
                else disabled and not (self.owned or self.lock.locked() or script_voice)
            )
        self.microphone.disabled = disabled and not (self.voice_requested or script_voice)
        self.voice_pill.disabled = self.microphone.disabled
        self.microphone.selected = self.voice_requested
        self.microphone.tooltip = "Выключить голос" if self.voice_requested else "Включить голос"
        self.voice_mode.value = "Голос"
        if self.voice_requested and self.voice is not None:
            self.voice_mode.value = "Слушает" if self.voice.active else "Подключение…"
        self.voice_mode.color = TEAL if self.voice_requested else TEXT
        self.microphone.style = ft.ButtonStyle(
            shape=ft.CircleBorder(),
            padding=ft.Padding.all(0),
            bgcolor={
                ft.ControlState.DEFAULT: TEAL if self.voice_requested else PRIMARY_TINT,
                ft.ControlState.DISABLED: SUBTLE,
            },
            icon_color={
                ft.ControlState.DEFAULT: SURFACE if self.voice_requested else PRIMARY,
                ft.ControlState.DISABLED: MUTED,
            },
        )

    async def press(self, event: ft.ControlEvent) -> None:
        if event.control.data == "stop" and self.script_voice and self.stop_script is not None:
            await self.stop_script()
            return
        await self.command(event.control.data)

    async def toggle_voice(self, event: ft.ControlEvent) -> None:
        if self.voice is None:
            return
        if self.voice_requested:
            await self.deactivate()
            return
        if self.ready_robot() is None and not self.script_voice:
            return
        self.voice_requested = True
        self.voice_problem = False
        self.voice_status.value = "Подключается микрофон…"
        self.refresh()
        async with self.voice_lock:
            if not self.voice_requested:
                return
            try:
                await self.voice.start()
            except RuntimeError as exc:
                self.voice_requested = False
                self.voice_problem = True
                self.voice_status.value = str(exc)
            else:
                if self.voice_requested:
                    self.voice_status.value = (
                        "Во время скрипта слушаю «стоп»."
                        if self.script_voice
                        else "Слушаю. Скажите одну из пяти команд."
                    )
            finally:
                self.refresh()

    async def deactivate(self) -> None:
        self.voice_requested = False
        self.voice_problem = False
        self.last_phrase = None
        self.voice_status.value = ""
        await asyncio.gather(self.command("stop", quiet=True), self.close_microphone())

    async def close_microphone(self) -> None:
        if self.voice is not None:
            async with self.voice_lock:
                await self.voice.stop()

    async def on_phrase(self, phrase: str) -> None:
        if not self.voice_requested:
            return
        command = spoken_command(phrase)
        if command != "stop" and self.ready_robot() is None:
            return
        if command is None:
            self.voice_status.value = "Команда не распознана."
            self.refresh()
            return
        now = asyncio.get_running_loop().time()
        previous = self.last_phrase
        if command != "stop" and previous and previous[0] == command and now - previous[1] < 1:
            return
        self.last_phrase = (command, now)
        self.voice_status.value = f"Распознано «{TITLES[command].lower()}»."
        self.refresh()
        await asyncio.shield(self.voice_command(command))

    async def voice_command(self, command: ManualCommand) -> None:
        if not self.voice_requested:
            return
        if command == "stop" and self.stop_script is not None and await self.stop_script():
            return
        await self.command(command)

    async def on_voice_error(self, message: str) -> None:
        self.voice_requested = False
        self.voice_problem = True
        self.last_phrase = None
        self.voice_status.value = message
        await self.command("stop", quiet=True)

    async def command(self, command: ManualCommand, *, quiet: bool = False) -> None:
        robot = self.ready_robot()
        if command != "stop" and robot is None:
            return
        if self.owned is not None and self.owned[2] == command and not self.lock.locked():
            return
        self.generation += 1
        generation = self.generation
        if command == "stop":
            self.cancel_heartbeat()
        async with self.lock:
            if generation != self.generation:
                return
            try:
                had_run = self.owned is not None
                if self.owned is not None:
                    await self.stop_owned()
                if command == "stop":
                    if had_run or not quiet:
                        self.motion_result("Ручное движение остановлено.", "warning")
                    return
                if generation != self.generation or robot is not self.ready_robot():
                    return
                assert robot is not None
                self.motion_result(f"Отправляется команда «{TITLES[command].lower()}».", "info")
                self.refresh()
                started = await robot.start_manual(command)
                self.owned = (robot, started, command)
                if generation != self.generation or robot is not self.ready_robot():
                    await self.stop_owned()
                    return
                self.heartbeat_task = asyncio.create_task(self.keep_lease(robot, started))
                self.motion_result(f"Робот принял команду «{TITLES[command].lower()}».", "success")
            except RobotError as exc:
                self.motion_result(str(exc), "error")
            finally:
                self.refresh()

    async def stop_owned(self) -> None:
        self.cancel_heartbeat()
        assert self.owned is not None
        owned = self.owned
        robot, started, _ = owned
        assert started.lease is not None
        await robot.stop_manual(started.id, started.lease)
        if self.owned is owned:
            self.owned = None

    def cancel_heartbeat(self) -> None:
        if self.heartbeat_task is not None:
            self.heartbeat_task.cancel()
            self.heartbeat_task = None

    def observe(self, run: RunState | None) -> None:
        if self.owned is None or run is None or run.id != self.owned[1].id:
            return
        if run.status not in ("running", "stopping"):
            self.cancel_heartbeat()
            self.owned = None
            if run.status == "failed":
                self.motion_result("Агент сообщил об ошибке движения.", "error")
            elif run.status == "stopped":
                self.motion_result("Ручное движение остановлено.", "warning")
            else:
                self.motion_result("Ручное движение завершено.", "success")

    async def keep_lease(self, robot: RobotConnection, started: RunStarted) -> None:
        assert started.lease is not None
        loop = asyncio.get_running_loop()
        deadline = loop.time() + MANUAL_HEARTBEAT_TIMEOUT
        while (sent := loop.time()) < deadline:
            try:
                async with asyncio.timeout(HEARTBEAT_PERIOD):
                    await robot.heartbeat(started.id, started.lease)
            except TimeoutError:
                pass
            except RobotError as exc:
                if not exc.retryable:
                    break
            else:
                deadline = sent + MANUAL_HEARTBEAT_TIMEOUT
            await asyncio.sleep(max(0, sent + HEARTBEAT_PERIOD - loop.time()))
