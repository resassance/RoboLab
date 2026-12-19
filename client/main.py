import argparse
import asyncio
import hashlib
import json
import shlex
from collections.abc import Awaitable, Callable
from contextlib import aclosing, suppress
from uuid import UUID

import flet as ft

from client.appearance import (
    AMBER,
    AMBER_TINT,
    CONTROL_RADIUS,
    DANGER,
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
    THEME_KEY,
    app_theme,
    button_row,
    surface_shadow,
)
from client.camera import CameraPanel
from client.configuration import ConfigurationStore, ParameterDialog
from client.connection import RobotConnection, RobotError
from client.experiments import (
    RUN_STATUS,
    ExperimentsPanel,
    TelemetryDrawer,
    TelemetryPanel,
)
from client.files import FilePanel
from client.manual import ManualPanel
from client.run_journal import RunJournal
from client.sftp_files import HOME_ROOT
from client.ssh import PoweroffUnconfirmed, SshError, SshSession, SshTarget
from client.ssh_login import SshLogin, confirm, safe_poweroff
from common.protocol import (
    MANUAL_SCRIPT_ID,
    EventFrame,
    Experiment,
    RunState,
    SafetyState,
    Script,
)

HEARTBEAT_PERIOD = 0.7
LEASE_TIMEOUT = 4


class Dashboard:
    def __init__(self, page: ft.Page) -> None:
        self.page = page
        self.task: asyncio.Task[None] | None = None
        self.heartbeat_task: asyncio.Task[None] | None = None
        self.robot: RobotConnection | None = None
        self.ssh_session: SshSession | None = None
        self.ssh_target: SshTarget | None = None
        self.ssh_task: asyncio.Task[None] | None = None
        self.ssh_monitor: asyncio.Task[None] | None = None
        self.agent_task: asyncio.Task[None] | None = None
        self.poweroff_pending = False
        self.poweroff_dialog = False
        self.disconnecting = False
        self.current: RunState | None = None
        self.starting_script: RobotConnection | None = None
        self.stop_requested = False
        self.safety: SafetyState | None = None
        self.safety_pending: RobotConnection | None = None
        self.event_generation = 0
        self.lease_generation = 0
        self.leased_run: UUID | None = None
        self.cursor = 0
        self.run_id: UUID | None = None
        self.first_frame = asyncio.Event()
        self.connected = False
        self.pending = False
        self.closed = False
        self.page_available = True
        self.scripts: dict[str, Script] = {}
        self.configurations = ConfigurationStore()
        self.camera: CameraPanel | None = None
        self.camera_hold: UUID | None = None
        self.camera_picker = ft.FilePicker()
        self.history_selection: dict[UUID, Experiment] = {}
        self.observability: TelemetryPanel | ExperimentsPanel | None = None
        self.files: FilePanel | None = None
        self.files_open = False
        self.compact = False

        self.address = ft.TextField(label="Адрес агента", value="http://127.0.0.1:8765")
        self.token = ft.TextField(label="Токен агента", password=True, can_reveal_password=True)
        self.ssh_login = None if page.web else SshLogin(page)
        self.connection_mode = ft.Dropdown(
            label="Способ подключения",
            value="ssh" if self.ssh_login else "agent",
            options=[
                ft.DropdownOption(key="ssh", text="SSH к Raspberry Pi"),
                ft.DropdownOption(key="agent", text="Напрямую к агенту"),
            ],
            visible=self.ssh_login is not None,
            on_select=self.select_connection,
        )
        self.connection_button = ft.FilledButton(
            "Подключиться",
            on_click=self.toggle_connection,
            height=46,
        )
        self.exit_button = ft.TextButton("Выйти", on_click=self.exit)
        self.poweroff_button = ft.OutlinedButton(
            "Выключить Pi",
            icon=ft.Icons.POWER_SETTINGS_NEW,
            height=44,
            on_click=self.request_poweroff,
            visible=False,
        )
        self.connection_status = ft.Text("Нет подключения", color=MUTED)
        self.telemetry_button = ft.OutlinedButton(
            "Телеметрия", visible=False, on_click=self.open_telemetry
        )
        self.experiments_button = ft.OutlinedButton(
            "Эксперименты", visible=False, on_click=self.open_experiments
        )
        self.files_button = self.action_button(
            "Файлы",
            "Открыть домашнюю папку",
            ft.Icons.FOLDER_OUTLINED,
            self.open_files,
        )
        self.agent_button = self.action_button(
            "Подготовить эксперименты",
            "Свои файлы .py и сценарии Yahboom",
            ft.Icons.PLAY_ARROW_OUTLINED,
            self.prepare_agent,
            primary=True,
        )
        self.observability_content = ft.Column(horizontal_alignment=ft.CrossAxisAlignment.STRETCH)
        self.observability_card = ft.Container(
            alignment=ft.Alignment.TOP_CENTER, content=self.observability_content
        )
        self.observability_card.visible = False
        self.selector = ft.Dropdown(
            label="Скрипт", disabled=True, on_select=self.select_script, expand=True
        )
        self.reload_scripts_button = ft.IconButton(
            ft.Icons.REFRESH, tooltip="Обновить список скриптов", on_click=self.reload_scripts
        )
        self.script_picker = ft.Row([self.selector, self.reload_scripts_button], spacing=6)
        self.custom_mode = False
        self.source_switch = ft.SegmentedButton(
            segments=[
                ft.Segment(value="files", label=ft.Text("Мои .py")),
                ft.Segment(value="builtin", label=ft.Text("Встроенные")),
            ],
            selected=["builtin"],
            on_change=self.change_source,
            show_selected_icon=False,
            style=ft.ButtonStyle(
                shape=ft.RoundedRectangleBorder(radius=10),
                bgcolor={ft.ControlState.SELECTED: PRIMARY, ft.ControlState.DEFAULT: SURFACE},
                color={ft.ControlState.SELECTED: SURFACE, ft.ControlState.DEFAULT: TEXT},
            ),
        )
        self.sudo = ft.Switch(label="Запустить с sudo", value=False, on_change=self.toggle_sudo)
        self.sudo_note = ft.Container(
            ft.Text(
                "Права root на один запуск. Только для доверенных файлов.", color=AMBER, size=13
            ),
            bgcolor=AMBER_TINT,
            padding=10,
            border_radius=10,
            visible=False,
        )
        self.description = ft.Text(color=MUTED, size=13, selectable=True)
        self.parameters_button = ft.OutlinedButton(
            "Параметры",
            icon=ft.Icons.TUNE_ROUNDED,
            height=44,
            disabled=True,
            on_click=self.configure,
        )
        self.start_button = ft.FilledButton(
            "Запустить",
            icon=ft.Icons.PLAY_ARROW_ROUNDED,
            height=44,
            disabled=True,
            on_click=self.start,
        )
        self.stop_button = ft.OutlinedButton(
            ft.Text(
                "Остановить скрипт", text_align=ft.TextAlign.CENTER, weight=ft.FontWeight.W_700
            ),
            icon=ft.Icons.STOP_ROUNDED,
            height=44,
            disabled=True,
            on_click=self.stop,
        )
        self.run_status = ft.Text(size=13, weight=ft.FontWeight.W_700)
        self.run_detail = ft.Text(
            color=MUTED,
            size=12,
            visible=False,
            max_lines=3,
            overflow=ft.TextOverflow.ELLIPSIS,
            selectable=True,
        )
        self.run_status_icon = ft.Icon(ft.Icons.INFO_OUTLINE, size=20, color=MUTED)
        self.run_status_box = ft.Container(
            ft.Row(
                [
                    self.run_status_icon,
                    ft.Column(
                        [ft.Semantics(content=self.run_status, live_region=True), self.run_detail],
                        spacing=2,
                        expand=True,
                    ),
                ],
                spacing=8,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
            padding=ft.Padding.symmetric(horizontal=10, vertical=8),
            border_radius=10,
            bgcolor=PRIMARY_TINT,
        )
        self.emergency_button = ft.FilledButton(
            ft.Text(
                "Аварийная остановка", text_align=ft.TextAlign.CENTER, weight=ft.FontWeight.W_700
            ),
            icon=ft.Icons.WARNING_AMBER_ROUNDED,
            height=44,
            style=ft.ButtonStyle(
                bgcolor=DANGER,
                color="#FFFFFF",
                elevation=2,
                shape=ft.RoundedRectangleBorder(radius=CONTROL_RADIUS),
            ),
            disabled=True,
            on_click=self.emergency_stop,
        )
        self.reset_button = ft.OutlinedButton(
            "Снять блокировку", height=44, disabled=True, on_click=self.reset_safety
        )
        self.safety_status = ft.Text(color=MUTED)
        self.safety_controls = ft.Column(
            [self.safety_status, self.reset_button],
            visible=False,
            spacing=8,
        )
        self.error = ft.Text(color=ERROR, visible=False)
        self.journal = RunJournal()
        self.drawer = TelemetryDrawer((page.width or 1024) < 640)
        self.arguments = ft.TextField(
            label="Аргументы",
            hint_text="--speed 25",
            dense=True,
            text_style=ft.TextStyle(font_family="monospace"),
            on_change=self.edit_arguments,
        )
        self.argument_key: str | None = None
        self.loading_arguments: str | None = None
        self.last_command: tuple[UUID, str] | None = None
        self.argument_edits: dict[str, str] = {}
        self.manual = ManualPanel(
            page, self.manual_robot, self.refresh, stop_script=self.stop_script_by_voice
        )

    def mount(self) -> None:
        self.page.title = "RoboLab"
        self.page.theme_mode = ft.ThemeMode.LIGHT
        self.page.theme = app_theme(False)
        self.page.dark_theme = app_theme(True)
        self.theme_button = ft.IconButton(
            ft.Icons.DARK_MODE_OUTLINED,
            tooltip="Включить тёмную тему",
            on_click=self.toggle_theme,
            icon_color=TEXT,
            bgcolor=SUBTLE,
            width=40,
            height=40,
        )
        self.theme_changed = False
        self.theme_lock = asyncio.Lock()
        self.page.bgcolor = self.page.theme.color_scheme.surface_container_lowest
        self.page.padding = 0
        self.page.on_connect = self.reconnect_page
        self.page.on_disconnect = self.disconnect_page
        self.page.on_close = self.close
        self.page.on_resize = self.resize
        self.page.on_app_lifecycle_state_change = self.manual_lifecycle
        self.page.services.append(self.camera_picker)

        self.desktop_status = ft.Text(size=15, color=MUTED)
        self.mobile_status = ft.Text(
            size=13, color=MUTED, max_lines=2, overflow=ft.TextOverflow.ELLIPSIS
        )
        self.desktop_dot = self.status_dot()
        self.mobile_dot = self.status_dot()
        self.desktop_identity = ft.Row(
            [
                ft.Container(height=29, width=1, bgcolor=LINE, margin=ft.Margin.only(right=4)),
                self.desktop_dot,
                ft.Container(self.desktop_status, expand=True),
            ],
            spacing=9,
            expand=True,
        )
        self.mobile_identity = ft.Row(
            [self.mobile_dot, ft.Container(self.mobile_status, expand=True)], spacing=8
        )
        self.brand = self.heading("RoboLab", 30)
        self.header = ft.Container(
            content=ft.Column(
                [
                    ft.Row(
                        [
                            ft.Row(
                                [
                                    ft.Container(
                                        ft.Icon(
                                            ft.Icons.SMART_TOY_OUTLINED, color="#FFFFFF", size=24
                                        ),
                                        padding=7,
                                        border_radius=11,
                                        gradient=ft.LinearGradient(
                                            colors=["#FF7D1A", "#D63800"],
                                            begin=ft.Alignment.TOP_LEFT,
                                            end=ft.Alignment.BOTTOM_RIGHT,
                                        ),
                                        shadow=surface_shadow(),
                                    ),
                                    self.brand,
                                ],
                                spacing=10,
                            ),
                            self.desktop_identity,
                            self.theme_button,
                            self.poweroff_button,
                            self.exit_button,
                        ],
                        alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                        spacing=20,
                    ),
                    self.mobile_identity,
                ],
                spacing=3,
            ),
            bgcolor=SURFACE,
            border=ft.Border.only(bottom=ft.BorderSide(1, LINE)),
        )
        self.live_run = ft.Text(
            size=16,
            weight=ft.FontWeight.W_700,
            expand=True,
            max_lines=1,
            overflow=ft.TextOverflow.ELLIPSIS,
        )
        self.emergency_strip = ft.Container(
            ft.Row(
                [self.live_run, self.stop_button, self.emergency_button],
                alignment=ft.MainAxisAlignment.END,
                spacing=8,
            ),
            alignment=ft.Alignment.CENTER_RIGHT,
            visible=False,
        )

        controls = (
            ("run", "Работа", ft.Icons.PLAY_ARROW_OUTLINED, self.show_run),
            ("files", "Файлы", ft.Icons.FOLDER_OUTLINED, self.open_files),
            ("telemetry", "Телеметрия", ft.Icons.QUERY_STATS, self.open_telemetry),
            ("experiments", "История", ft.Icons.HISTORY, self.open_experiments),
        )
        self.nav = {
            key: self.tab(label, icon, click, mobile=False) for key, label, icon, click in controls
        }
        self.mobile_nav = {
            key: self.tab("История" if key == "experiments" else label, icon, click, mobile=True)
            for key, label, icon, click in controls
        }
        self.desktop_navigation = ft.Container(
            ft.Row(list(self.nav.values()), spacing=0, scroll=ft.ScrollMode.AUTO),
            bgcolor=SURFACE,
            border=ft.Border.only(bottom=ft.BorderSide(1, LINE)),
        )
        self.mobile_navigation = ft.Container(
            ft.Row(list(self.mobile_nav.values()), spacing=0),
            bgcolor=SURFACE,
            border=ft.Border.only(top=ft.BorderSide(1, LINE)),
        )

        self.connection_view = ft.Container(
            alignment=ft.Alignment.TOP_CENTER,
            content=ft.Container(
                bgcolor=SURFACE,
                border=ft.Border.all(1, LINE),
                border_radius=20,
                content=ft.Column(
                    [
                        ft.Row(
                            [
                                ft.Container(
                                    ft.Icon(ft.Icons.HUB_OUTLINED, color=TEAL),
                                    bgcolor=TEAL_TINT,
                                    padding=10,
                                    border_radius=12,
                                ),
                                ft.Text(
                                    "Подключение к роботу",
                                    size=23,
                                    weight=ft.FontWeight.W_700,
                                    color=TEXT,
                                    expand=True,
                                ),
                            ],
                            spacing=14,
                        ),
                        self.connection_mode,
                        *([self.ssh_login.control] if self.ssh_login is not None else []),
                        self.address,
                        self.token,
                        self.connection_button,
                    ],
                    spacing=16,
                    horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
                ),
            ),
        )
        self.workspace_title = self.heading("Работа с роботом", 40)
        self.workspace_home = ft.Column(
            [self.workspace_title, self.agent_button, self.files_button],
            spacing=26,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            visible=False,
        )
        self.run_title = self.heading("Работа с роботом", 32)
        self.script_picker.col = {"xs": 12, "md": 7}
        self.arguments.col = {"xs": 12, "md": 5}
        self.sudo.col = {"xs": 12, "md": 5}
        self.launch_buttons = button_row(self.parameters_button, self.start_button)
        self.script_settings = ft.Column(
            [
                self.source_switch,
                ft.ResponsiveRow(
                    [self.script_picker, self.arguments],
                    spacing=8,
                    run_spacing=10,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
                self.description,
                self.sudo_note,
                ft.ResponsiveRow(
                    [self.sudo, self.launch_buttons],
                    spacing=8,
                    run_spacing=6,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
            ],
            spacing=10,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
        )
        self.launch_card = ft.Container(
            ft.Column(
                [
                    self.run_title,
                    self.script_settings,
                    self.run_status_box,
                ],
                spacing=10,
                horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            )
        )
        self.camera_slot = ft.Container(visible=False)
        self.journal_slot = ft.Container(self.journal.content)
        self.pilot = ft.Column(
            [self.manual.content, self.camera_slot],
            spacing=12,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            col={"xs": 12, "md": 4},
        )
        self.work = ft.Column(
            [self.launch_card, self.journal_slot],
            spacing=14,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            col={"xs": 12, "md": 8},
        )
        self.monitor_grid = ft.ResponsiveRow(
            [self.pilot, self.work],
            spacing=24,
            run_spacing=12,
            vertical_alignment=ft.CrossAxisAlignment.START,
        )
        self.run_controls = ft.Column(
            [self.drawer.content, self.monitor_grid],
            spacing=14,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            visible=False,
        )
        self.run_body = ft.Container(
            content=ft.Column(
                [
                    self.connection_view,
                    self.workspace_home,
                    self.run_controls,
                ],
                spacing=16,
                horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            )
        )
        self.run_view = ft.Container(content=self.run_body, alignment=ft.Alignment.TOP_CENTER)
        self.files_view = ft.Container(visible=False, alignment=ft.Alignment.TOP_CENTER)
        self.workspace = ft.Column(
            [self.run_view, self.observability_card, self.files_view],
            expand=True,
            spacing=0,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            scroll=ft.ScrollMode.AUTO,
        )
        self.error_banner = ft.Container(
            self.error,
            bgcolor=ERROR_TINT,
            border_radius=CONTROL_RADIUS,
            visible=False,
            padding=ft.Padding.symmetric(horizontal=13, vertical=9),
        )
        self.files_safety = ft.Text(size=14, color=ERROR, visible=False)
        self.layout()
        self.page.add(
            ft.SafeArea(
                expand=True,
                content=ft.Column(
                    [
                        ft.GestureDetector(
                            content=ft.Column(
                                [
                                    self.header,
                                    self.desktop_navigation,
                                    self.emergency_strip,
                                    self.safety_controls,
                                    self.error_banner,
                                    self.files_safety,
                                ],
                                spacing=0,
                                horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
                                tight=True,
                            ),
                            on_scroll=self.forward_scroll,
                        ),
                        self.workspace,
                        self.mobile_navigation,
                    ],
                    spacing=0,
                    horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
                ),
            )
        )
        self.refresh()
        if self.ssh_login is not None:
            self.page.run_task(self.restore_login)
        self.page.run_task(self.restore_theme)

    def apply_theme(self, dark: bool) -> None:
        self.page.theme_mode = ft.ThemeMode.DARK if dark else ft.ThemeMode.LIGHT
        self.page.bgcolor = (
            self.page.dark_theme if dark else self.page.theme
        ).color_scheme.surface_container_lowest
        self.theme_button.icon = (
            ft.Icons.LIGHT_MODE_OUTLINED if dark else ft.Icons.DARK_MODE_OUTLINED
        )
        self.theme_button.tooltip = "Включить светлую тему" if dark else "Включить тёмную тему"
        self.manual.set_theme(dark)
        self.drawer.set_theme(dark)
        self.page.update()

    async def restore_theme(self) -> None:
        try:
            dark = await asyncio.wait_for(self.configurations.preferences.get(THEME_KEY), timeout=3)
        except (TimeoutError, RuntimeError):
            return
        if dark is True and not self.theme_changed and not self.closed:
            self.apply_theme(True)

    async def toggle_theme(self, event: ft.ControlEvent) -> None:
        self.theme_changed = True
        dark = self.page.theme_mode != ft.ThemeMode.DARK
        self.apply_theme(dark)
        async with self.theme_lock:
            try:
                saved = await asyncio.wait_for(
                    self.configurations.preferences.set(THEME_KEY, dark), timeout=3
                )
            except (TimeoutError, RuntimeError):
                saved = False
            if not saved and not self.closed:
                self.theme_button.tooltip += " · Настройка не сохранена"
                self.page.update()

    @staticmethod
    def heading(text: str, size: int) -> ft.Text:
        return ft.Text(text, size=size, color=TEXT, weight=ft.FontWeight.W_800)

    @staticmethod
    def status_dot() -> ft.Container:
        return ft.Container(width=9, height=9, bgcolor=MUTED, border_radius=5)

    @staticmethod
    def action_button(
        title: str,
        detail: str,
        icon: ft.IconData,
        handler: Callable[[ft.ControlEvent], Awaitable[None]],
        *,
        primary: bool = False,
    ) -> ft.Button:
        color = SURFACE if primary else TEXT
        return ft.Button(
            content=ft.Row(
                [
                    ft.Icon(icon, size=32, color=color),
                    ft.Column(
                        [
                            ft.Text(title, size=22, color=color, weight=ft.FontWeight.W_700),
                            ft.Text(detail, size=15, color=color if primary else MUTED),
                        ],
                        spacing=3,
                        expand=True,
                        alignment=ft.MainAxisAlignment.CENTER,
                    ),
                    ft.Icon(ft.Icons.CHEVRON_RIGHT, size=25, color=color),
                ],
                spacing=17,
            ),
            style=ft.ButtonStyle(
                bgcolor=PRIMARY if primary else TEAL_TINT,
                color=color,
                shape=ft.RoundedRectangleBorder(radius=CONTROL_RADIUS),
                padding=ft.Padding.symmetric(horizontal=21, vertical=13),
                elevation=0,
            ),
            height=96,
            on_click=handler,
            visible=False,
        )

    @staticmethod
    def tab(
        label: str,
        icon: ft.IconData,
        action: Callable[[ft.ControlEvent], Awaitable[None]],
        *,
        mobile: bool,
    ) -> ft.Container:
        if mobile:
            content = ft.Column(
                [
                    ft.Icon(icon, size=20),
                    ft.Text(
                        label,
                        size=12,
                        weight=ft.FontWeight.W_600,
                        max_lines=1,
                        overflow=ft.TextOverflow.ELLIPSIS,
                    ),
                ],
                spacing=2,
                horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                alignment=ft.MainAxisAlignment.CENTER,
            )
        else:
            content = ft.Row(
                [ft.Icon(icon, size=19), ft.Text(label, size=15, weight=ft.FontWeight.W_600)],
                tight=True,
                spacing=8,
            )
        return ft.Container(
            ft.TextButton(
                content, tooltip=label, on_click=action, expand=True, height=54 if mobile else 42
            ),
            expand=mobile,
        )

    def layout(self) -> None:
        width = self.page.width or 1024
        self.compact = width < 640
        inset = 16 if self.compact else 34
        self.header.content.controls[0].spacing = 4 if self.compact else 14
        self.header.padding = ft.Padding.symmetric(
            horizontal=inset, vertical=7 if self.compact else 10
        )
        self.desktop_identity.visible = not self.compact
        self.mobile_identity.visible = self.compact
        self.brand.size = 18 if self.compact else 26
        self.exit_button.content = (
            ft.Icon(ft.Icons.LOGOUT_ROUNDED, size=20) if self.compact else "Выйти"
        )
        self.exit_button.tooltip = "Выйти"
        self.exit_button.width = 44 if self.compact else None
        self.desktop_navigation.padding = ft.Padding.symmetric(horizontal=inset)
        self.run_view.padding = ft.Padding.only(
            left=inset, right=inset, top=32 if self.compact else 62, bottom=24
        )
        self.run_body.width = min(max(width - inset * 2, 1), 1320)
        self.connection_view.content.width = min(self.run_body.width, 552)
        self.connection_view.content.padding = 15 if self.compact else 28
        self.workspace_title.size = 29 if self.compact else 46
        self.workspace_home.spacing = 20 if self.compact else 30
        self.observability_content.width = min(max(width - inset * 2, 1), 1110)
        self.observability_card.padding = ft.Padding.symmetric(horizontal=inset, vertical=20)
        self.error_banner.margin = ft.Margin.only(left=inset, right=inset, top=8)
        self.emergency_strip.padding = ft.Padding.only(right=inset, left=inset, top=8)
        self.manual.set_compact(width < 840)
        self.drawer.layout(width < 800)
        self.live_run.visible = width >= 840
        for button in (self.stop_button, self.emergency_button):
            button.height = 54 if self.compact else 44
            button.expand = 1 if width < 840 else False
        self.poweroff_button.content = "" if width < 800 else "Выключить Pi"
        self.poweroff_button.tooltip = "Выключить Raspberry Pi"
        self.poweroff_button.width = 46 if width < 800 else None

        self.files_view.padding = ft.Padding.symmetric(horizontal=inset, vertical=12)
        self.files_button.height = self.agent_button.height = None if self.compact else 136
        if self.camera is not None:
            self.camera.set_compact(self.compact)
        if self.files is not None:
            self.files.set_compact(self.compact)

    async def resize(self, event: ft.ControlEvent) -> None:
        self.layout()
        self.refresh()

    async def restore_login(self) -> None:
        login = self.ssh_login
        if login is not None:
            await login.restore()
            self.refresh()

    async def select_connection(self, event: ft.ControlEvent) -> None:
        self.set_error("")
        self.refresh()

    async def exit(self, event: ft.ControlEvent) -> None:
        if not self.poweroff_pending:
            await self.disconnect()

    async def toggle_connection(self, event: ft.ControlEvent) -> None:
        if self.closed or not self.page_available or self.connection_button.disabled:
            return
        if self.task is not None or self.ssh_task is not None or self.ssh_session is not None:
            return
        self.set_error("")
        if self.ssh_login is not None and self.connection_mode.value == "ssh":
            self.ssh_login.message("")
            self.ssh_task = asyncio.create_task(self.connect_ssh(self.ssh_login))
            self.connection_status.value = "Подключение по SSH…"
            self.refresh()
            return
        try:
            robot = RobotConnection(self.address.value or "", (self.token.value or "").strip())
        except ValueError as exc:
            self.set_error(str(exc))
            self.refresh()
            return
        self.connect_agent(robot)

    async def connect_ssh(self, login: SshLogin) -> None:
        session = None
        try:
            target, session = await login.connect()
            if self.closed or not self.page_available:
                return
            self.ssh_target, self.ssh_session = target, session
            self.ssh_monitor = asyncio.create_task(self.monitor_ssh(session))
            self.connection_status.value = "SSH · подключено"
            session = None
        except (SshError, ValueError) as exc:
            self.connection_status.value = "Нет подключения"
            self.set_error(str(exc))
        except (RuntimeError, TimeoutError):
            self.connection_status.value = "Нет подключения"
            self.set_error("Не удалось прочитать или сохранить параметры SSH.")
        finally:
            if self.ssh_task is asyncio.current_task():
                self.ssh_task = None
            if session is not None:
                await session.close()
            self.refresh()

    async def monitor_ssh(self, session: SshSession) -> None:
        await session.wait_closed()
        if self.ssh_session is session and not self.poweroff_pending:
            await self.disconnect()
            self.connection_status.value = "SSH-соединение закрыто"
            self.refresh()

    def folder_key(self) -> str:
        target = self.ssh_target
        if target is None:
            return ""
        identity = json.dumps([target.host, target.port, target.username])
        return "robolab.paths.v1." + hashlib.sha256(identity.encode()).hexdigest()

    async def saved_folders(self, key: str) -> tuple[str, str]:
        if key:
            try:
                value = await asyncio.wait_for(self.configurations.preferences.get(key), timeout=3)
                if isinstance(value, str):
                    paths = json.loads(value)
                    if (
                        isinstance(paths, list)
                        and len(paths) == 2
                        and all(isinstance(p, str) for p in paths)
                    ):
                        return paths[0], paths[1]
            except (RuntimeError, TimeoutError, ValueError):
                pass
        return "", ""

    async def choose_robot_folder(
        self, session: SshSession, purpose: str, initial: str
    ) -> str | None:
        files = session.files
        panel = FilePanel(
            self.page, files, self.camera_picker, self.show_run, self.compact, purpose=purpose
        )
        panel.storage = await files.file_storage()
        path = ()
        if initial:
            prefix = (await files.absolute_folder(())).rstrip("/") + "/"
            if initial.startswith(prefix) and initial != prefix:
                path = tuple(initial[len(prefix) :].rstrip("/").split("/"))
        try:
            await panel.load_folders(HOME_ROOT, path)
        except RobotError:
            if not path:
                raise
            await panel.load_folders(HOME_ROOT, ())
            panel.message("Не удалось открыть прошлую папку. Открыта домашняя.", warning=True)
        panel.render()
        result = asyncio.get_running_loop().create_future()

        def cancel(event):
            if not result.done():
                result.set_result(None)

        def accept(event):
            if not result.done() and not panel.accept.disabled and panel.task is None:
                result.set_result(panel.path)

        panel.accept.on_click = accept
        dialog = ft.AlertDialog(
            modal=True,
            scrollable=True,
            inset_padding=ft.Padding.symmetric(horizontal=16, vertical=16),
            title=ft.Text("Папка драйвера" if purpose == "driver" else "Папка скриптов"),
            content=panel.content,
            actions=[
                button_row(ft.OutlinedButton("Отмена", height=44, on_click=cancel), panel.accept)
            ],
            on_dismiss=cancel,
        )
        self.page.show_dialog(dialog)
        try:
            selected = await result
        finally:
            panel.close()
            if dialog.open:
                self.page.pop_dialog()
        return await files.absolute_folder(selected) if selected is not None else None

    async def use_folder(self, purpose: str, path: str) -> None:
        if not self.files_open or self.agent_button.disabled:
            return
        await self.prepare_agent(None, purpose=purpose, selected=path)

    async def prepare_agent(
        self, event: ft.ControlEvent | None, *, purpose: str = "", selected: str = ""
    ) -> None:
        session = self.ssh_session
        if session is None or session.closed or self.agent_button.disabled:
            return
        self.agent_task = asyncio.current_task()
        self.refresh()
        try:
            key = self.folder_key()
            last_scripts, last_driver = await self.saved_folders(key)
            if self.ssh_session is not session or session.closed:
                return
            folder = ft.TextField(
                value=selected if purpose == "driver" else last_driver,
                label="Папка драйвера Yahboom",
                hint_text="/путь/на/роботе",
            )
            experiments = ft.TextField(
                value=selected if purpose == "experiments" else last_scripts,
                label="Папка скриптов",
                hint_text="/путь/на/роботе",
            )
            motion = ft.Checkbox(label="Разрешить движение Yahboom", value=False)
            folder_error = ft.Text(color=ERROR, visible=False)

            async def browse(event: ft.ControlEvent) -> None:
                try:
                    field = folder if event.control.data == "driver" else experiments
                    selected = await self.choose_robot_folder(
                        session, event.control.data, (field.value or "").strip()
                    )
                except RobotError as exc:
                    folder_error.value, folder_error.visible = str(exc), True
                else:
                    if selected is not None:
                        field.value = selected
                    folder_error.visible = False
                self.page.update()

            accepted = await confirm(
                self.page,
                "Подготовить эксперименты",
                ft.Column(
                    [
                        ft.Text("Мои скрипты", weight=ft.FontWeight.W_700, color=TEAL),
                        ft.Text(
                            "В списке запуска появятся файлы .py из этой папки.",
                            size=13,
                            color=MUTED,
                        ),
                        experiments,
                        ft.OutlinedButton(
                            "Обзор", icon=ft.Icons.FOLDER_OPEN, data="experiments", on_click=browse
                        ),
                        ft.Divider(),
                        ft.Text("Yahboom · по желанию", weight=ft.FontWeight.W_700),
                        ft.Text(
                            "Для встроенных сценариев укажите папку с robot_navigation.py.",
                            size=13,
                            color=MUTED,
                        ),
                        folder,
                        ft.OutlinedButton(
                            "Обзор", icon=ft.Icons.FOLDER_OPEN, data="driver", on_click=browse
                        ),
                        motion,
                        folder_error,
                    ],
                    width=500,
                    tight=True,
                ),
                "Подготовить",
            )
            if not accepted or self.ssh_session is not session or session.closed:
                return
            body = (folder.value or "").strip()
            self.set_error("")
            self.connection_status.value = "SSH · подготовка агента…"
            self.refresh()
            if motion.value and not body:
                raise SshError("Чтобы разрешить движение, выберите папку драйвера Yahboom.")
            address, token = await session.prepare_agent(
                body or None,
                allow_motion=bool(motion.value),
                experiments_dir=(experiments.value or "").strip() or None,
            )
            robot = RobotConnection(address, token)
            await robot.catalog()
            if self.ssh_session is session:
                self.connect_agent(robot)
                await self.show_run(None)
                if key:
                    with suppress(RuntimeError, TimeoutError):
                        await asyncio.wait_for(
                            self.configurations.preferences.set(
                                key, json.dumps([(experiments.value or "").strip(), body])
                            ),
                            timeout=3,
                        )
        except (RobotError, SshError, ValueError) as exc:
            if self.ssh_session is session and not session.closed:
                self.connection_status.value = "SSH · подключено"
                self.set_error(str(exc))
        finally:
            try:
                if self.robot is None:
                    await session.close_agent()
            finally:
                if self.agent_task is asyncio.current_task():
                    self.agent_task = None
                self.refresh()

    def connect_agent(self, robot: RobotConnection) -> None:
        self.robot = robot
        self.history_selection.clear()
        self.drawer.samples.clear()
        self.drawer.mark = None
        self.drawer.grid.visible = False
        self.scripts = {}
        self.custom_mode = False
        self.sudo.value = False
        self.selector.options = []
        self.selector.value = None
        self.current, self.run_id, self.cursor = None, None, 0
        self.camera_hold = None
        self.journal.reset()
        self.connection_status.value = "Подключение…"
        self.first_frame.clear()
        self.task = asyncio.create_task(self.watch(robot))
        self.refresh()

    async def disconnect(self) -> None:
        self.disconnecting = True
        await self.manual.deactivate()
        task, self.task = self.task, None
        ssh_task, self.ssh_task = self.ssh_task, None
        agent_task, self.agent_task = self.agent_task, None
        monitor, self.ssh_monitor = self.ssh_monitor, None
        session, self.ssh_session, self.ssh_target = self.ssh_session, None, None
        self.drop_lease()
        self.robot = None
        self.connected = False
        self.safety = None
        self.camera_hold = None
        self.token.value = ""
        if self.ssh_login is not None:
            self.ssh_login.password.value = ""
        self.set_error("")
        self.connection_status.value = "Отключено"
        observability_task = self.close_observability()
        files_task = self.close_files()
        camera_task = self.close_camera()
        tasks = [
            pending
            for pending in (task, ssh_task, agent_task, monitor)
            if pending is not None and pending is not asyncio.current_task()
        ]
        for pending in tasks:
            pending.cancel()
        self.refresh()
        try:
            for pending in (*tasks, observability_task, files_task, camera_task):
                if pending is not None:
                    with suppress(asyncio.CancelledError):
                        await pending
        finally:
            try:
                if session is not None:
                    await session.close()
            finally:
                self.disconnecting = False
                self.refresh()

    async def watch(self, robot: RobotConnection) -> None:
        delay = 1
        meter = None
        try:
            while True:
                try:
                    scripts = await robot.catalog()
                    if not robot.camera_available:
                        self.close_camera()
                    if not robot.observability_available:
                        self.close_observability()
                    if self.ssh_session is None and not robot.files_available:
                        self.close_files()
                    self.update_catalog(scripts)
                    await self.restore_arguments()
                    if robot.observability_available and meter is None:
                        meter = asyncio.create_task(self.drawer.poll(robot))
                    generation = self.event_generation
                    async with aclosing(robot.events(self.run_id, self.cursor)) as events:
                        async for packet in events:
                            if generation != self.event_generation:
                                break
                            self.connected = True
                            delay = 1
                            name = (
                                "Yahboom" if robot.kind == "yahboom" else "Mock Robot · симулятор"
                            )
                            if (
                                self.ssh_session
                                and robot.custom_scripts_available
                                and robot.kind == "mock"
                            ):
                                name = "Raspberry Pi · SSH"
                            self.connection_status.value = f"{name} · онлайн"
                            self.show_frame(packet)
                            self.first_frame.set()
                            self.refresh()
                            if packet.logs and self.run_view.visible and self.journal.follow.value:
                                await self.workspace.scroll_to(offset=-1)
                except RobotError as exc:
                    self.connected = False
                    await self.manual.deactivate()
                    self.close_observability()
                    if self.ssh_session is None:
                        self.close_files()
                    self.close_camera()
                    self.drop_lease()
                    if robot.kind == "yahboom":
                        self.safety = None
                        self.camera_hold = None
                    if self.ssh_session is not None and self.ssh_session.closed:
                        self.connection_status.value = "SSH-соединение закрыто"
                        self.set_error("Подключитесь заново.")
                        return
                    if not exc.retryable or (
                        self.ssh_session is not None and self.ssh_session.manages_agent
                    ):
                        self.connection_status.value = (
                            "SSH · подключено" if self.ssh_session else "Нет подключения"
                        )
                        self.set_error(str(exc))
                        return
                    self.connection_status.value = f"{exc} Повтор через {delay} с"
                    self.refresh()
                    await asyncio.sleep(delay)
                    delay = min(delay * 2, 8)
        finally:
            if meter is not None:
                meter.cancel()
                await asyncio.gather(meter, return_exceptions=True)
            if robot is self.robot:
                await self.manual.deactivate()
                self.drop_lease()
                self.robot = None
                self.connected = False
                self.safety = None
                self.close_observability()
                if self.ssh_session is None:
                    self.close_files()
                camera_task = self.close_camera()
                session = self.ssh_session
                try:
                    if camera_task is not None:
                        with suppress(asyncio.CancelledError):
                            await camera_task
                    if session is not None:
                        await session.close_agent()
                finally:
                    if self.task is asyncio.current_task():
                        self.task = None
                    self.refresh()

    def show_frame(self, packet: EventFrame) -> None:
        previous = self.current
        previous_safety = self.safety
        self.current = packet.run
        self.safety = packet.safety
        self.manual.observe(packet.run)
        run_id = packet.run.id if packet.run else None
        if self.leased_run is not None and (
            (packet.safety is not None and packet.safety.latched)
            or (
                packet.run is not None
                and run_id == self.leased_run
                and packet.run.status != "running"
            )
            or (previous is not None and previous.id == self.leased_run and run_id != previous.id)
        ):
            self.drop_lease()
        if run_id != self.run_id:
            self.run_id, self.cursor = run_id, 0
            self.journal.reset()
        if run_id == self.camera_hold:
            self.camera_hold = None
        starting = packet.run is not None and packet.run.status == "running"
        if starting:
            self.journal.record_run(previous, packet.run)
        if packet.gap:
            self.journal.gap.visible = True
        for line in packet.logs:
            if line.sequence > self.cursor:
                self.journal.record_line(line)
                self.cursor = line.sequence
        if not starting:
            self.journal.record_run(previous, packet.run)
        self.journal.record_safety(previous_safety, packet.safety)

    def refresh(self) -> None:
        if self.closed or not self.page_available:
            return
        live_ssh = self.ssh_session is not None and not self.ssh_session.closed
        watching = self.task is not None or self.ssh_task is not None or live_ssh
        current = self.current
        via_ssh = self.ssh_login is not None and self.connection_mode.value == "ssh"
        busy = current is not None and current.status in ("running", "stopping")
        hardware = self.robot is not None and self.robot.kind == "yahboom"
        safety_pending = hardware and self.safety_pending is self.robot
        safety = self.safety
        self.address.visible = self.token.visible = not via_ssh
        self.address.disabled = self.token.disabled = watching or self.disconnecting
        self.connection_mode.disabled = watching or self.disconnecting
        if self.ssh_login is not None:
            self.ssh_login.control.visible = via_ssh
            self.ssh_login.refresh(watching or self.disconnecting)
        self.connection_button.visible = not watching
        self.connection_button.disabled = (
            self.disconnecting
            or self.poweroff_pending
            or bool(
                via_ssh and self.ssh_login and (self.ssh_login.loading or self.ssh_login.forgetting)
            )
        )
        self.exit_button.visible = watching
        self.exit_button.disabled = self.poweroff_pending
        self.poweroff_button.visible = bool(hardware and self.connected and self.ssh_session)
        self.poweroff_button.disabled = bool(
            busy
            or self.poweroff_pending
            or self.poweroff_dialog
            or self.safety_pending
            or self.pending
        )
        online = self.connected or live_ssh
        display_status = self.connection_status.value
        if display_status == "SSH · подключено":
            display_status = "Raspberry Pi · SSH подключён"
        self.desktop_status.value = self.mobile_status.value = display_status
        self.desktop_dot.bgcolor = self.mobile_dot.bgcolor = SUCCESS if online else MUTED
        self.refresh_camera(
            (hardware or self.script_active())
            and (busy or self.pending or self.camera_hold is not None)
        )
        self.telemetry_button.visible = self.experiments_button.visible = bool(
            self.connected and self.robot is not None and self.robot.observability_available
        )
        self.telemetry_button.disabled = isinstance(self.observability, TelemetryPanel)
        self.experiments_button.disabled = isinstance(self.observability, ExperimentsPanel)
        self.files_button.visible = live_ssh or bool(
            self.connected and self.robot is not None and self.robot.files_available
        )
        self.agent_button.visible = live_ssh and self.task is None and self.robot is None
        self.agent_button.disabled = (
            not self.agent_button.visible or self.agent_task is not None or self.disconnecting
        )
        self.connection_view.visible = not live_ssh and self.robot is None
        self.workspace_home.visible = live_ssh and self.robot is None
        self.run_controls.visible = self.robot is not None
        self.monitor_grid.visible = self.run_controls.visible
        if self.run_controls.visible:
            self.run_view.padding.top = 10 if self.compact else 14
        else:
            self.run_view.padding.top = 16 if self.compact else 42
        self.error_banner.visible = self.error.visible
        self.run_view.visible = not self.files_open and self.observability is None
        self.files_view.visible = self.files_open
        if self.files is not None and hasattr(self.files, "roles") and live_ssh:
            self.files.use_folder = self.use_folder if self.agent_button.visible else None
            self.files.roles.visible = self.agent_button.visible and self.files.root == HOME_ROOT
        self.drawer.content.visible = (
            self.run_view.visible and self.connected and self.telemetry_button.visible
        )
        self.refresh_navigation()
        self.selector.disabled = not self.connected or busy or self.pending or self.poweroff_dialog
        selected = self.scripts.get(self.selector.value or "")
        self.script_settings.visible = self.selector.visible = not busy
        self.reload_scripts_button.visible = bool(
            self.robot and getattr(self.robot, "custom_scripts_available", False)
        )
        self.reload_scripts_button.disabled = self.selector.disabled
        self.source_switch.visible = self.reload_scripts_button.visible
        self.source_switch.disabled = self.selector.disabled
        custom = bool(selected and selected.command_line)
        self.arguments.visible = custom
        self.arguments.disabled = self.selector.disabled or self.loading_arguments is not None
        self.sudo.visible = custom and bool(getattr(self.robot, "sudo_available", False))
        self.script_picker.col = {"xs": 12, "md": 7} if custom else 12
        self.launch_buttons.col = {"xs": 12, "md": 7} if self.sudo.visible else 12
        self.sudo.disabled = self.selector.disabled
        if not self.sudo.visible or not self.connected:
            self.sudo.value = False
        self.sudo_note.visible = bool(self.sudo.value)
        self.start_button.content = "Пуск · sudo" if self.sudo.value else "Запустить"
        self.start_button.style = (
            ft.ButtonStyle(bgcolor=AMBER, color=ft.Colors.ON_TERTIARY)
            if self.sudo.value
            else ft.ButtonStyle(elevation=2)
        )
        self.parameters_button.icon = None if self.compact else ft.Icons.TUNE_ROUNDED
        self.start_button.icon = None if self.compact else ft.Icons.PLAY_ARROW_ROUNDED
        self.parameters_button.content = "Пресеты" if custom else "Параметры"
        self.run_title.value = "Запуск скрипта"
        self.run_title.visible = not busy
        self.run_title.size = 19 if self.compact else 22
        self.description.value = (
            selected.description
            if selected
            else (
                "Файлов .py нет. Загрузите файл в выбранную папку и нажмите ↻."
                if self.custom_mode
                else ""
            )
        )
        self.description.visible = bool(self.description.value)
        self.start_button.disabled = (
            self.selector.disabled
            or selected is None
            or self.loading_arguments is not None
            or self.heartbeat_task is not None
            or (
                hardware
                and (selected.requires_heartbeat or selected.command_line)
                and (safety_pending or safety is None or safety.latched)
            )
        )
        self.parameters_button.disabled = (
            self.start_button.disabled
            or selected is None
            or not (selected.parameters or selected.command_line)
        )
        self.stop_button.disabled = (
            not self.connected
            or self.stop_requested
            or (self.starting_script is None and (current is None or current.status != "running"))
        )
        manual_available = bool(self.robot and getattr(self.robot, "manual_available", False))
        self.manual.update(
            manual_available,
            mock=self.connected and not hardware,
            motion_disabled=self.connected and hardware and not manual_available,
            script_voice=self.connected and self.script_active(),
        )

        self.pilot.visible = self.manual.content.visible or self.camera_slot.visible
        self.work.col = {"xs": 12, "md": 8} if self.pilot.visible else 12
        self.start_button.visible = not busy
        self.live_run.value = (
            "Готов к запуску" if self.connected else "Нет связи · остановка не подтверждена"
        )
        if busy and self.connected:
            name = self.scripts.get(current.script_id)
            seconds = int(current.elapsed_seconds)
            self.live_run.value = (
                f"{name.name if name else 'Управление'}  ·  {seconds // 60:02}:{seconds % 60:02}"
            )
        self.safety_controls.visible = hardware and bool(safety and safety.latched)
        self.run_status_box.visible = current is not None
        self.emergency_button.visible = self.robot is not None
        self.emergency_strip.visible = self.robot is not None
        self.emergency_button.disabled = self.robot is None
        self.emergency_button.tooltip = (
            "Завершить процесс и запросить отключение приводов"
            if hardware
            else "Принудительно завершить процесс. Адаптер приводов не подключён."
        )
        if self.robot and not hardware and busy and current.script_id.startswith("uploaded-"):
            self.live_run.value += "  ·  Без контроля GPIO"
        self.reset_button.disabled = (
            not hardware
            or not self.connected
            or safety_pending
            or self.poweroff_dialog
            or busy
            or self.pending
            or self.heartbeat_task is not None
            or safety is None
            or not safety.latched
        )
        self.safety_status.value = self.format_safety(safety)
        self.safety_status.color = ERROR if safety and safety.latched else MUTED
        self.files_safety.value = self.safety_status.value
        self.files_safety.visible = bool(self.files_open and safety and safety.latched)
        self.update_run_status(current)
        self.page.update()

    def refresh_navigation(self) -> None:
        online = self.connected or (self.ssh_session is not None and not self.ssh_session.closed)
        self.desktop_navigation.visible = online and not self.compact
        self.mobile_navigation.visible = online and self.compact
        for name, button in (
            ("telemetry", self.telemetry_button),
            ("experiments", self.experiments_button),
            ("files", self.files_button),
        ):
            self.nav[name].visible = self.mobile_nav[name].visible = button.visible
        selected = "run"
        if self.files_open:
            selected = "files"
        elif isinstance(self.observability, TelemetryPanel):
            selected = "telemetry"
        elif isinstance(self.observability, ExperimentsPanel):
            selected = "experiments"
        for mobile, navigation in ((False, self.nav), (True, self.mobile_nav)):
            compact_labels = sum(tab.visible for tab in navigation.values()) > 3
            for name, tab in navigation.items():
                is_selected = name == selected
                side = ft.BorderSide(3, PRIMARY if is_selected else SURFACE)
                tab.border = ft.Border.only(top=side) if mobile else ft.Border.only(bottom=side)
                tab.content.style = ft.ButtonStyle(
                    padding=ft.Padding.symmetric(horizontal=3 if mobile else 20),
                    shape=ft.RoundedRectangleBorder(radius=2),
                    color=PRIMARY if is_selected else MUTED,
                )
                if mobile:
                    tab.content.content.controls[1].size = 10 if compact_labels else 12

    @staticmethod
    def format_safety(safety: SafetyState | None) -> str:
        if safety is None:
            return "Состояние блокировки неизвестно."
        fields = [
            "Аппаратные запуски заблокированы." if safety.latched else "Аварийная блокировка снята."
        ]
        if safety.motor_disable_confirmed is True:
            fields.append("ENA и ENB: LOW (проверка GPIO).")
        elif safety.latched:
            fields.append(
                "Проверка GPIO не подтвердила LOW на ENA и ENB."
                if safety.motor_disable_confirmed is False
                else "Программное отключение двигателей пока не подтверждено."
            )
        if safety.reason:
            fields.append(safety.reason)
        return " ".join(fields)

    def update_run_status(self, current: RunState | None) -> None:
        icon, color, tint = {
            "running": (ft.Icons.PLAY_CIRCLE_OUTLINE, TEAL, TEAL_TINT),
            "stopping": (ft.Icons.HOURGLASS_TOP_ROUNDED, AMBER, AMBER_TINT),
            "stopped": (ft.Icons.STOP_CIRCLE_OUTLINED, AMBER, AMBER_TINT),
            "succeeded": (ft.Icons.CHECK_CIRCLE_OUTLINE, SUCCESS, SUCCESS_TINT),
            "failed": (ft.Icons.ERROR_OUTLINE, ERROR, ERROR_TINT),
        }.get(current.status if current else "", (ft.Icons.INFO_OUTLINE, MUTED, PRIMARY_TINT))
        self.run_status_icon.icon, self.run_status_icon.color = icon, color
        self.run_status.color, self.run_status_box.bgcolor = color, tint
        self.run_detail.visible = current is not None
        if current is None:
            self.run_status.value = "Запусков пока нет."
            self.run_detail.value = ""
            return
        self.run_status.value = RUN_STATUS[current.status]
        if (
            self.robot
            and self.robot.kind != "yahboom"
            and current.script_id.startswith("uploaded-")
            and current.status == "running"
        ):
            self.run_status.value += " · Отключение моторов не контролируется"
        script = self.scripts.get(current.script_id)
        name = script.name if script is not None else "Скрипт"
        if current.script_id == MANUAL_SCRIPT_ID:
            mock = self.robot is not None and self.robot.kind == "mock"
            name = "Симуляция движения" if mock else "Ручное управление"
        fields = [name, f"{current.elapsed_seconds:.1f} с"]
        if current.pid is not None:
            fields.append(f"PID {current.pid}")
        if current.exit_code is not None:
            fields.append(f"Код {current.exit_code}")
        self.run_detail.value = " · ".join(fields)
        if (
            self.last_command
            and self.last_command[0] == current.id
            and current.status in ("running", "stopping")
        ):
            self.run_detail.value += "\n" + self.last_command[1]

    def set_error(self, message: str) -> None:
        self.error.value = message
        self.error.visible = bool(message)

    async def toggle_sudo(self, event: ft.ControlEvent) -> None:
        self.refresh()

    async def edit_arguments(self, event: ft.ControlEvent) -> None:
        if self.argument_key:
            self.argument_edits[self.argument_key] = self.arguments.value or ""

    async def restore_arguments(self) -> None:
        script = self.scripts.get(self.selector.value or "")
        if not script or not script.command_line or not self.robot:
            self.argument_key = None
            self.loading_arguments = None
            self.arguments.value = ""
            return
        key = self.configuration_key(self.robot, script)
        self.argument_key = key
        self.loading_arguments = key if key not in self.argument_edits else None
        self.arguments.value = self.argument_edits.get(key, "")
        self.refresh()
        if key in self.argument_edits:
            return
        try:
            params = await self.configurations.current(key, script)
        except (RuntimeError, TimeoutError):
            self.set_error("Не удалось загрузить сохранённые аргументы.")
            return
        finally:
            if self.loading_arguments == key:
                self.loading_arguments = None
                self.refresh()
        if key == self.argument_key and key not in self.argument_edits:
            self.arguments.value = str(params.get("arguments", ""))
            self.refresh()

    async def select_script(self, event: ft.ControlEvent) -> None:
        self.sudo.value = False
        await self.restore_arguments()
        self.refresh()

    async def change_source(self, event: ft.ControlEvent) -> None:
        self.custom_mode = "files" in self.source_switch.selected
        self.filter_scripts()
        await self.restore_arguments()
        self.refresh()

    def update_catalog(self, scripts: list[Script]) -> None:
        if not self.scripts or not getattr(self.robot, "custom_scripts_available", False):
            self.custom_mode = bool(getattr(self.robot, "custom_scripts_available", False))
        self.scripts = {script.id: script for script in scripts}
        self.filter_scripts()

    def filter_scripts(self) -> None:
        self.sudo.value = False
        self.source_switch.selected = ["files" if self.custom_mode else "builtin"]
        self.selector.label = "Файл Python" if self.custom_mode else "Сценарий"
        scripts = [s for s in self.scripts.values() if s.command_line == self.custom_mode]
        self.selector.options = [ft.DropdownOption(key=s.id, text=s.name) for s in scripts]
        if not any(s.id == self.selector.value for s in scripts):
            self.selector.value = scripts[0].id if scripts else None

    async def reload_scripts(self, event: ft.ControlEvent) -> None:
        robot = self.robot
        if robot is None or self.reload_scripts_button.disabled:
            return

        async def reload() -> None:
            scripts = await robot.catalog()
            if robot is self.robot:
                self.update_catalog(scripts)
                await self.restore_arguments()

        await self.command(reload)

    def configuration_key(self, robot: RobotConnection, script: Script) -> str:
        if self.ssh_target:
            return self.ssh_configuration_key(script.id)
        return f"robolab.configuration.v1.{robot.url}.{script.id}"

    def ssh_configuration_key(self, script_id: str) -> str:
        target = self.ssh_target
        return f"robolab.configuration.v1.ssh://{target.username}@{target.host}:{target.port}.{script_id}"

    async def configure(self, event: ft.ControlEvent) -> None:
        robot = self.robot
        script = self.scripts.get(self.selector.value or "")
        if robot is None or script is None or self.parameters_button.disabled:
            return
        key = self.configuration_key(robot, script)
        self.pending = True
        self.set_error("")
        self.refresh()
        try:
            parameters, presets = await asyncio.gather(
                self.configurations.current(key, script), self.configurations.preset_names(key)
            )
        except (RuntimeError, TimeoutError) as exc:
            self.set_error(str(exc) or "Не удалось прочитать настройки.")
            return
        finally:
            self.pending = False
            self.refresh()
        if robot is self.robot and not self.parameters_button.disabled:

            def applied(values):
                if script.command_line and self.argument_key == key:
                    self.arguments.value = str(values["arguments"])
                    self.argument_edits[key] = self.arguments.value
                    self.refresh()

            if script.command_line and key == self.argument_key:
                parameters = {"arguments": self.arguments.value or ""}
            ParameterDialog(
                self.page, script, key, self.configurations, parameters, presets, applied
            ).show()

    async def start(self, event: ft.ControlEvent) -> None:
        robot = self.robot
        script = self.scripts.get(self.selector.value or "")
        if self.closed or not self.page_available or robot is None or script is None:
            return
        if self.start_button.disabled:
            return
        generation = self.lease_generation
        sudo = bool(script.command_line and self.sudo.visible and self.sudo.value)
        self.sudo.value = False

        async def launch() -> None:
            if self.manual.owned is not None or self.manual.lock.locked():
                await self.manual.command("stop", quiet=True)
            parameters = {}
            if script.command_line and self.argument_key == self.configuration_key(robot, script):
                try:
                    parameters = script.configuration({"arguments": self.arguments.value or ""})
                except ValueError as exc:
                    raise RobotError(str(exc)) from exc
            elif script.parameters or script.command_line:
                try:
                    parameters = await self.configurations.current(
                        self.configuration_key(robot, script), script
                    )
                except (RuntimeError, TimeoutError) as exc:
                    raise RobotError(str(exc) or "Не удалось прочитать настройки.") from exc
            if sudo:
                command = shlex.join(
                    ["sudo", "-n", "python3", "-u", script.name, *script.arguments(parameters)]
                )
                if not await confirm(
                    self.page,
                    "Запуск от root",
                    ft.Column(
                        [
                            ft.Text(script.description, size=13),
                            ft.Text(command, font_family="monospace", selectable=True),
                            ft.Text(
                                "Файл и его импорты получат полный доступ к Raspberry Pi.",
                                color=AMBER,
                            ),
                        ],
                        tight=True,
                    ),
                    "Запустить",
                    danger=True,
                ):
                    return
            camera = self.camera
            if (
                script.requires_heartbeat
                and camera is not None
                and robot is self.robot
                and generation == self.lease_generation
            ):
                await camera.pause_for_run()
            if robot is not self.robot or generation != self.lease_generation:
                return
            if script.command_line:
                self.journal.set_mode("full")
            sent_at = asyncio.get_running_loop().time()
            previous = self.current
            started = await robot.start(
                script.id,
                parameters,
                requires_heartbeat=script.requires_heartbeat,
                **({"sudo": True} if sudo else {}),
            )
            if script.command_line and robot is self.robot:
                args = ["python3", "-u", script.name, *script.arguments(parameters)]
                self.last_command = (
                    started.id,
                    shlex.join((["sudo", "-n"] if sudo else []) + args),
                )
            if robot is self.robot and generation != self.lease_generation:
                if started.status == "running":
                    await robot.stop(started.id)
                return
            if robot is self.robot and self.current is previous:
                self.show_frame(EventFrame(run=started, logs=[], safety=self.safety))
            if (
                robot is not self.robot
                or not script.requires_heartbeat
                or started.status != "running"
                or started.lease is None
                or (robot.kind == "yahboom" and (self.safety is None or self.safety.latched))
            ):
                return
            current = self.current
            if current is not None and (
                (current.id == started.id and current.status != "running")
                or current.started_at > started.started_at
            ):
                return
            if current is None or current.id != started.id:
                self.camera_hold = started.id
            self.leased_run = started.id
            self.heartbeat_task = asyncio.create_task(
                self.keep_lease(robot, started.id, started.lease, sent_at + LEASE_TIMEOUT)
            )

        self.starting_script = robot
        try:
            await self.command(launch)
        finally:
            if self.starting_script is robot:
                self.starting_script = None
                self.refresh()

    def script_active(self) -> bool:
        run = self.current
        return (self.starting_script is not None and self.starting_script is self.robot) or (
            run is not None
            and run.script_id != MANUAL_SCRIPT_ID
            and run.status in ("running", "stopping")
        )

    async def stop_script_by_voice(self) -> bool:
        robot = self.robot
        if robot is None or not self.connected or not self.script_active():
            return False
        self.drop_lease()
        await self.safety_command(robot, robot.safety_stop)
        return True

    async def keep_lease(
        self, robot: RobotConnection, run_id: UUID, lease: UUID, expires_at: float
    ) -> None:
        loop = asyncio.get_running_loop()
        try:
            while (sent_at := loop.time()) < expires_at:
                try:
                    async with asyncio.timeout(min(HEARTBEAT_PERIOD, expires_at - sent_at)):
                        await robot.heartbeat(run_id, lease)
                except TimeoutError:
                    pass
                except RobotError as exc:
                    if not exc.retryable:
                        return
                else:
                    if loop.time() >= expires_at:
                        return
                    expires_at = sent_at + LEASE_TIMEOUT
                next_send = min(sent_at + HEARTBEAT_PERIOD, expires_at)
                await asyncio.sleep(max(0, next_send - loop.time()))
        finally:
            if self.heartbeat_task is asyncio.current_task():
                self.heartbeat_task = None
                self.leased_run = None
                self.refresh()

    def drop_lease(self) -> None:
        self.lease_generation += 1
        task, self.heartbeat_task = self.heartbeat_task, None
        self.leased_run = None
        if task is not None:
            task.cancel()

    async def stop(self, event: ft.ControlEvent) -> None:
        robot, current = self.robot, self.current
        if robot is None or self.stop_button.disabled:
            return
        if self.starting_script is robot or (current and current.id == self.leased_run):
            self.drop_lease()
        if current is None or current.status != "running":
            return
        self.stop_requested = True
        self.refresh()
        try:
            if self.manual.owned is not None and self.manual.owned[1].id == current.id:
                await self.manual.command("stop")
            else:
                await robot.stop(current.id)
        except RobotError as exc:
            if self.robot is robot:
                self.set_error(f"Остановка не подтверждена. {exc}")
        finally:
            self.stop_requested = False
            self.refresh()

    async def emergency_stop(self, event: ft.ControlEvent) -> None:
        robot = self.robot
        if robot is not None and not self.emergency_button.disabled:
            self.drop_lease()
            self.manual.cancel_heartbeat()
            await asyncio.gather(
                self.safety_command(robot, robot.safety_stop), self.manual.deactivate()
            )

    async def request_poweroff(self, event: ft.ControlEvent) -> None:
        robot, session, target = self.robot, self.ssh_session, self.ssh_target
        if robot is None or session is None or target is None or self.poweroff_button.disabled:
            return
        if not self.poweroff_button.visible:
            return
        if self.files is not None and self.files.sending:
            self.set_error("Завершите или отмените передачу файла перед выключением.")
            self.refresh()
            return

        def active() -> bool:
            return (
                self.robot is robot
                and self.ssh_session is session
                and self.page_available
                and not self.closed
            )

        password = ft.TextField(label="Пароль sudo, если требуется", password=True)
        self.poweroff_dialog = True
        self.refresh()
        try:
            accepted = await confirm(
                self.page,
                "Выключить Raspberry Pi?",
                ft.Column(
                    [
                        ft.Text(f"{target.username}@{target.host}"),
                        ft.Text("RoboLab остановит запуск и проверит отключение приводов."),
                        password,
                    ],
                    tight=True,
                ),
                "Выключить",
                danger=True,
            )
            if not accepted or not active():
                return
            if self.pending or self.safety_pending is not None:
                self.set_error("Дождитесь завершения текущей команды.")
                return
            self.poweroff_pending = True
            self.drop_lease()
            self.set_error("")
            self.refresh()
            try:
                sent = await safe_poweroff(robot, session, password.value or "", active)
            except PoweroffUnconfirmed:
                await self.disconnect()
                self.connection_status.value = "Связь потеряна. Проверьте, выключился ли Pi."
            except (RobotError, SshError) as exc:
                if active():
                    self.set_error(str(exc))
            else:
                if sent:
                    await self.disconnect()
                    self.connection_status.value = "Отправлена команда выключения Pi"
        finally:
            password.value = ""
            self.poweroff_dialog = self.poweroff_pending = False
            self.refresh()

    async def reset_safety(self, event: ft.ControlEvent) -> None:
        robot = self.robot
        if robot is not None and not self.reset_button.disabled:
            await self.safety_command(robot, robot.safety_reset)

    async def safety_command(
        self, robot: RobotConnection, action: Callable[[], Awaitable[SafetyState]]
    ) -> None:
        self.safety_pending = robot
        self.set_error("")
        self.refresh()
        state = None
        try:
            state = await action()
        except RobotError as exc:
            if robot is self.robot:
                self.set_error(str(exc))
        finally:
            if self.safety_pending is robot:
                self.safety_pending = None
            if robot is self.robot:
                self.safety = state
                self.event_generation += 1
                self.refresh()

    async def command(self, action: Callable[[], Awaitable[None]]) -> None:
        robot = self.robot
        self.pending = True
        self.set_error("")
        self.refresh()
        try:
            await action()
        except RobotError as exc:
            if robot is self.robot:
                self.set_error(str(exc))
        finally:
            self.pending = False
            self.refresh()

    async def reconnect_page(self, event: ft.ControlEvent) -> None:
        self.page_available = True
        self.refresh()

    async def disconnect_page(self, event: ft.ControlEvent) -> None:
        self.page_available = False
        await self.manual.deactivate()
        if self.ssh_session is not None or self.ssh_task is not None:
            await self.disconnect()
            return
        self.drop_lease()
        task = self.close_observability()
        files_task = self.close_files()
        camera_task = self.close_camera()
        for pending in (task, files_task, camera_task):
            if pending is not None:
                with suppress(asyncio.CancelledError):
                    await pending

    async def close(self, event: ft.ControlEvent) -> None:
        self.closed = True
        await self.disconnect()

    def manual_robot(self) -> RobotConnection | None:
        robot = self.robot
        current = self.current
        if (
            self.closed
            or not self.page_available
            or not self.connected
            or self.disconnecting
            or self.files_open
            or self.observability is not None
            or self.pending
            or self.poweroff_dialog
            or self.poweroff_pending
            or robot is None
            or not getattr(robot, "manual_available", False)
            or (
                robot.kind == "yahboom"
                and (self.safety is None or self.safety.latched or self.safety_pending is robot)
            )
            or (
                current is not None
                and current.script_id != MANUAL_SCRIPT_ID
                and current.status in ("running", "stopping")
            )
        ):
            return None
        return robot

    async def manual_lifecycle(self, event: ft.AppLifecycleStateChangeEvent) -> None:
        if event.state in (
            ft.AppLifecycleState.HIDE,
            ft.AppLifecycleState.PAUSE,
            ft.AppLifecycleState.DETACH,
        ):
            await self.manual.deactivate()

    def refresh_camera(self, hardware_run_active: bool) -> None:
        robot = self.robot
        available = self.connected and robot is not None and robot.camera_available
        if available and self.camera is None:
            self.camera = CameraPanel(self.page, robot, self.camera_picker, self.camera_closed)
            self.camera.set_compact(self.compact)
            self.camera_slot.content = self.camera.content
        self.camera_slot.visible = available and self.camera is not None and not self.camera.closed

        if self.camera_slot.visible:
            self.camera.set_run_active(hardware_run_active)

    def close_camera(self) -> asyncio.Task[None] | None:
        camera = self.camera
        if camera is None:
            return None
        task = camera.task
        camera.close(update=self.page_available and not self.closed)
        return task

    def camera_closed(self, camera: CameraPanel) -> None:
        if self.camera is camera:
            self.camera = None
            self.camera_slot.content = None
            self.refresh()

    def observability_robot(self) -> RobotConnection | None:
        robot = self.robot
        if (
            not self.closed
            and self.page_available
            and self.connected
            and robot is not None
            and robot.observability_available
        ):
            return robot
        return None

    async def open_telemetry(self, event: ft.ControlEvent) -> None:
        robot = self.observability_robot()
        if robot is not None and not self.telemetry_button.disabled:
            if not self.script_active():
                await self.manual.deactivate()
            self.show_observability("Телеметрия", TelemetryPanel(robot, self.drawer))
            await self.to_top()

    async def open_experiments(self, event: ft.ControlEvent) -> None:
        robot = self.observability_robot()
        if robot is not None and not self.experiments_button.disabled:
            if not self.script_active():
                await self.manual.deactivate()
            self.show_observability(
                "История",
                ExperimentsPanel(
                    self.page, robot, self.camera_picker, self.workspace, self.history_selection
                ),
            )
            await self.to_top()

    async def forward_scroll(self, event: ft.ScrollEvent) -> None:
        if event.scroll_delta.y:
            await self.workspace.scroll_to(delta=event.scroll_delta.y)

    async def to_top(self) -> None:
        if self.workspace.parent is not None:
            await self.workspace.scroll_to(offset=0)

    def show_observability(self, title: str, panel: TelemetryPanel | ExperimentsPanel) -> None:
        self.close_observability()
        self.files_open = False
        self.observability = panel
        self.observability_content.controls = [
            ft.Row(
                [
                    ft.Text(title, size=17, weight=ft.FontWeight.W_600),
                    ft.TextButton("Закрыть", on_click=self.dismiss_observability),
                ],
                alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                wrap=True,
            ),
            panel.content,
        ]
        self.observability_card.visible = True
        self.refresh()
        panel.start()

    def close_observability(self) -> asyncio.Task[None] | None:
        panel, self.observability = self.observability, None
        if panel is None:
            return None
        self.observability_card.visible = False
        self.observability_content.controls.clear()
        return panel.close()

    async def dismiss_observability(self, event: ft.ControlEvent) -> None:
        task = self.close_observability()
        self.refresh()
        await self.to_top()
        if task is not None:
            with suppress(asyncio.CancelledError):
                await task

    async def show_run(self, event: ft.ControlEvent) -> None:
        self.files_open = False
        await self.to_top()
        task = self.close_observability()
        self.refresh()
        if task is not None:
            with suppress(asyncio.CancelledError):
                await task

    async def launch_file(self, folder: str, name: str) -> None:
        session = self.ssh_session
        if session is None or session.closed or not self.files_open or self.disconnecting:
            return
        if self.script_active() or self.pending or self.agent_task or self.poweroff_pending:
            raise RobotError("Дождитесь завершения текущей операции.")
        path = folder.rstrip("/") + "/" + name
        script_id = "uploaded-" + hashlib.sha256(path.encode()).hexdigest()
        args = ft.TextField(label="Аргументы", hint_text="--speed 25", value="", autofocus=False)
        sudo = ft.Switch(
            label="Запустить с sudo",
            value=False,
            disabled=bool(
                self.robot and not session.manages_agent and not self.robot.sudo_available
            ),
        )
        if self.ssh_target:
            key = self.ssh_configuration_key(script_id)
            args.value = self.argument_edits.get(key, "")
        accepted = await confirm(
            self.page,
            "Запуск Python",
            ft.Column(
                [
                    ft.Row(
                        [
                            ft.Icon(ft.Icons.CODE, color=TEAL),
                            ft.Text(name, weight=ft.FontWeight.W_700, expand=True),
                        ]
                    ),
                    ft.Text(folder, size=13, color=MUTED, selectable=True),
                    args,
                    sudo,
                ],
                width=460,
                tight=True,
                spacing=14,
            ),
            "Запустить",
        )
        if not accepted or session is not self.ssh_session or not self.files_open or session.closed:
            return
        if self.script_active() or self.pending or self.agent_task or self.disconnecting:
            raise RobotError("Дождитесь завершения текущей операции.")
        try:
            shlex.split(args.value or "")
        except ValueError as exc:
            raise RobotError("Проверьте кавычки и экранирование в аргументах.") from exc
        self.agent_task = asyncio.current_task()
        self.refresh()
        try:
            robot = self.robot
            if robot is None:
                self.connection_status.value = "SSH · подготовка запуска…"
                self.refresh()
                address, token = await session.prepare_agent(None, experiments_dir=folder)
                if self.ssh_session is not session or session.closed:
                    return
                robot = RobotConnection(address, token)
                self.connect_agent(robot)
                await asyncio.wait_for(self.first_frame.wait(), timeout=20)
            if robot is not self.robot or session is not self.ssh_session or not self.connected:
                raise RobotError("Нет связи с агентом.")
            if session.manages_agent and script_id not in self.scripts:
                await session.select_folder(folder)
            catalog = await robot.catalog()
            if robot is not self.robot or session is not self.ssh_session or not self.files_open:
                return
            script = next(
                (
                    item
                    for item in catalog
                    if item.id == script_id and item.command_line and item.name == name
                ),
                None,
            )
            if script is None:
                raise RobotError(
                    "Файл недоступен в каталоге агента. Проверьте папку и обновите список."
                )
            if sudo.value and not robot.sudo_available:
                raise RobotError("Агент не поддерживает sudo. Запуск отменён.")
            script.configuration({"arguments": args.value or ""})
            await self.show_run(None)
            if (
                robot is not self.robot
                or not self.connected
                or self.script_active()
                or self.pending
            ):
                return
            self.custom_mode = True
            self.selector.value = script.id
            self.update_catalog(catalog)
            self.argument_key = self.configuration_key(robot, script)
            self.arguments.value = args.value or ""
            self.argument_edits[self.argument_key] = self.arguments.value
            self.sudo.value = bool(sudo.value)
            self.refresh()
            if (
                self.start_button.disabled
                or self.selector.value != script.id
                or (sudo.value and not self.sudo.visible)
            ):
                self.sudo.value = False
                self.set_error("Запуск заблокирован. Проверьте состояние робота.")
                return
            await self.start(None)
        except TimeoutError as exc:
            raise RobotError("Агент не ответил вовремя. Скрипт не запущен.") from exc
        except (SshError, ValueError) as exc:
            raise RobotError(str(exc)) from exc
        finally:
            if self.agent_task is asyncio.current_task():
                self.agent_task = None
                if session is self.ssh_session and self.robot is None:
                    self.connection_status.value = "SSH · подключено"
                self.refresh()

    async def open_files(self, event: ft.ControlEvent) -> None:
        if self.closed or not self.page_available:
            return
        session, robot = self.ssh_session, self.robot
        if session is not None and not session.closed:
            files = session.files
        elif self.connected and robot is not None and robot.files_available:
            files = robot
        else:
            return
        if not self.script_active():
            await self.manual.deactivate()
        self.close_observability()
        self.files_open = True
        await self.to_top()
        if self.files is None:
            self.files = FilePanel(
                self.page,
                files,
                self.camera_picker,
                self.show_run,
                self.compact,
                use_folder=self.use_folder if session and self.robot is None else None,
                launch=self.launch_file if session else None,
            )
            self.files_view.content = self.files.content
            self.refresh()
            self.files.start()
        else:
            self.refresh()

    def close_files(self) -> asyncio.Task[None] | None:
        panel, self.files = self.files, None
        self.files_open = False
        self.files_view.content = None
        return panel.close() if panel is not None else None


async def main(page: ft.Page) -> None:
    Dashboard(page).mount()


def run() -> None:
    parser = argparse.ArgumentParser(prog="robolab-client")
    parser.add_argument("--web", action="store_true")
    parser.add_argument("--port", type=int, default=8550)
    args = parser.parse_args()
    if args.web:
        ft.run(main, view=ft.AppView.WEB_BROWSER, host="127.0.0.1", port=args.port)
    else:
        ft.run(main)


if __name__ == "__main__":
    run()
