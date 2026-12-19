import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import flet as ft
import pytest

from client.main import Dashboard
from client.ssh import SshError, SshTarget


def test_agent_setup_failure_keeps_ssh_files_available(monkeypatch):
    async def check():
        disconnected = asyncio.Event()
        session = SimpleNamespace(
            closed=False,
            files=object(),
            wait_closed=disconnected.wait,
            prepare_agent=AsyncMock(side_effect=SshError("Не удалось подготовить агент.")),
            close_agent=AsyncMock(),
            close=AsyncMock(),
        )
        target = SshTarget("robot.local", 22, "pi")
        page = SimpleNamespace(
            web=False,
            width=1100,
            height=720,
            services=[],
            update=Mock(),
            add=Mock(),
            run_task=Mock(),
            platform=ft.PagePlatform.LINUX,
        )
        dashboard = Dashboard(page)
        dashboard.mount()
        assert dashboard.connection_view.visible
        assert not dashboard.workspace_home.visible
        assert not dashboard.mobile_navigation.visible
        login = SimpleNamespace(connect=AsyncMock(return_value=(target, session)))
        monkeypatch.setattr("client.main.confirm", AsyncMock(return_value=True))
        panel = SimpleNamespace(content=ft.Container(), start=Mock(), close=Mock(return_value=None))
        file_panel = Mock(return_value=panel)
        monkeypatch.setattr("client.main.FilePanel", file_panel)

        try:
            await dashboard.connect_ssh(login)
            assert dashboard.robot is None
            assert dashboard.connection_status.value == "SSH · подключено"
            assert dashboard.files_button.visible
            assert dashboard.workspace_home.visible
            assert not dashboard.connection_view.visible
            assert dashboard.desktop_navigation.visible
            page.width = 390
            await dashboard.resize(None)
            assert dashboard.mobile_navigation.visible
            assert not dashboard.desktop_navigation.visible
            await dashboard.open_files(None)
            assert file_panel.call_args.args[1] is session.files
            assert dashboard.files_view.visible and not dashboard.run_view.visible

            await dashboard.prepare_agent(None)
            assert dashboard.error.value == "Не удалось подготовить агент."
            assert dashboard.ssh_session is session
            assert dashboard.files is panel
            assert not dashboard.agent_button.disabled
        finally:
            await dashboard.disconnect()

        session.close.assert_awaited_once()

    asyncio.run(check())


def test_ready_camera_and_journal_share_run_view_and_pause_for_physical_run():
    from datetime import UTC, datetime
    from uuid import uuid4

    from common.protocol import EventFrame, RunStarted, SafetyState, Script

    async def check():
        robot = SimpleNamespace(
            kind="yahboom",
            camera_available=True,
            files_available=False,
            observability_available=False,
            start=AsyncMock(),
        )
        page = SimpleNamespace(
            web=False,
            width=390,
            height=844,
            services=[],
            update=Mock(),
            add=Mock(),
            run_task=Mock(),
            platform=ft.PagePlatform.LINUX,
        )
        dashboard = Dashboard(page)
        dashboard.mount()
        dashboard.robot, dashboard.connected = robot, True
        dashboard.safety = SafetyState()
        script = Script(
            id="distance", name="Дальномер", description="Стендовый запуск", requires_heartbeat=True
        )
        dashboard.scripts = {script.id: script}
        dashboard.selector.value = script.id
        dashboard.refresh()
        camera = dashboard.camera
        assert dashboard.camera_slot.visible
        assert dashboard.camera_slot in dashboard.pilot.controls
        assert dashboard.journal_slot in dashboard.work.controls
        assert dashboard.journal_slot.content is dashboard.journal.content

        start = RunStarted(
            id=uuid4(),
            script_id=script.id,
            status="running",
            pid=None,
            started_at=datetime.now(UTC),
            elapsed_seconds=0,
            exit_code=None,
            lease=uuid4(),
        )
        camera.pause_for_run = AsyncMock()

        async def start_after_camera(*args, **kwargs):
            camera.pause_for_run.assert_awaited_once()
            return start

        robot.start.side_effect = start_after_camera
        try:
            await dashboard.start(None)
            assert camera.start_button.disabled
            dashboard.show_frame(EventFrame(run=start, logs=[], safety=dashboard.safety))
            dashboard.refresh()
            assert not dashboard.selector.visible
            assert dashboard.journal.summary.controls
            assert camera.start_button.disabled
        finally:
            await dashboard.disconnect()

    asyncio.run(check())


def test_compact_workspace_cards_size_to_content_and_robot_actions_share_a_panel():
    page = SimpleNamespace(
        web=False,
        width=360,
        height=800,
        services=[],
        update=Mock(),
        add=Mock(),
        run_task=Mock(),
        platform=ft.PagePlatform.ANDROID,
    )
    dashboard = Dashboard(page)
    dashboard.mount()
    assert dashboard.agent_button.height is None
    assert dashboard.emergency_strip.content.controls == [
        dashboard.live_run,
        dashboard.stop_button,
        dashboard.emergency_button,
    ]
    microphone = dashboard.manual.microphone
    assert dashboard.manual.microphone_controls.controls[0] is microphone
    assert microphone.width == microphone.height == 64
    assert isinstance(microphone.style.shape, ft.CircleBorder)
    assert microphone.tooltip == "Включить голос"
    buttons = dashboard.manual.buttons
    assert buttons["left"].left < buttons["stop"].left < buttons["right"].left
    assert buttons["forward"].top < buttons["stop"].top < buttons["backward"].top
    assert all(b in dashboard.manual.direction_pad.controls for b in buttons.values())


@pytest.mark.parametrize("sudo", [False, True])
def test_uploaded_script_arguments_are_saved_and_used_per_script(sudo, monkeypatch):
    from datetime import UTC, datetime
    from uuid import uuid4

    from client.configuration import ConfigurationStore, ParameterDialog
    from common.protocol import RunStarted, SafetyState, Script

    async def check():
        page = SimpleNamespace(
            web=False,
            width=360,
            height=800,
            services=[],
            update=Mock(),
            add=Mock(),
            run_task=Mock(),
            show_dialog=Mock(),
            pop_dialog=Mock(),
            platform=ft.PagePlatform.ANDROID,
        )
        dashboard = Dashboard(page)
        dashboard.mount()
        robot = SimpleNamespace(
            url="http://robot",
            kind="mock",
            observability_available=False,
            files_available=False,
            camera_available=False,
            custom_scripts_available=True,
            heartbeat=AsyncMock(),
            stop=AsyncMock(),
            safety_stop=AsyncMock(return_value=SafetyState()),
            start=AsyncMock(),
        )
        dashboard.robot, dashboard.connected = robot, True
        first = Script(
            id="uploaded-a", name="a.py", description="", command_line=True, requires_heartbeat=True
        )
        second = Script(id="uploaded-b", name="b.py", description="", command_line=True)
        robot.start.return_value = RunStarted(
            id=uuid4(),
            lease=uuid4(),
            script_id=first.id,
            status="running",
            pid=None,
            started_at=datetime.now(UTC),
            elapsed_seconds=0,
            exit_code=None,
        )
        builtin = Script(id="demo", name="Демо", description="")
        dashboard.update_catalog([builtin, first, second])
        assert [o.text for o in dashboard.selector.options] == ["a.py", "b.py"]
        robot.sudo_available = True
        dashboard.refresh()
        assert dashboard.sudo.visible and not dashboard.sudo.value
        dashboard.sudo.value = True
        dashboard.source_switch.selected = ["builtin"]
        await dashboard.change_source(None)
        assert dashboard.selector.value == "demo"
        assert not dashboard.sudo.visible and not dashboard.sudo.value
        dashboard.source_switch.selected = ["files"]
        await dashboard.change_source(None)
        dashboard.update_catalog([builtin])
        dashboard.refresh()
        assert dashboard.selector.value is None and dashboard.start_button.disabled
        dashboard.update_catalog([builtin, first, second])
        dashboard.refresh()
        assert dashboard.reload_scripts_button.visible
        assert not dashboard.parameters_button.disabled

        data = {}

        async def save(key, value):
            data[key] = value
            return True

        store = ConfigurationStore()
        store.preferences = SimpleNamespace(get=AsyncMock(side_effect=data.get), set=save)
        dashboard.configurations = store
        key = dashboard.configuration_key(robot, first)
        dialog = ParameterDialog(page, first, key, store, {}, set())
        dialog.show()
        dialog.command_line.value = '--label "Мой эксперимент"'
        await dialog.changed(None)
        await dialog.apply(None)
        page.pop_dialog.assert_called_once()
        await dashboard.restore_arguments()
        assert dashboard.arguments.value == '--label "Мой эксперимент"'
        if sudo:
            dashboard.arguments.value = '--label "Свой запуск"'
            await dashboard.edit_arguments(None)

        confirm = AsyncMock(side_effect=[False, True])
        monkeypatch.setattr("client.main.confirm", confirm)
        if sudo:
            dashboard.sudo.value = True
            await dashboard.start(None)
            robot.start.assert_not_awaited()
            assert not dashboard.sudo.value
            dashboard.sudo.value = True
        await dashboard.start(None)
        assert not dashboard.sudo.value
        assert dashboard.journal.terminal.visible
        assert confirm.await_count == (2 if sudo else 0)
        assert dashboard.current is not None and dashboard.current.id == robot.start.return_value.id
        robot.start.assert_awaited_once_with(
            first.id,
            {"arguments": '--label "Свой запуск"' if sudo else '--label "Мой эксперимент"'},
            requires_heartbeat=True,
            **({"sudo": True} if sudo else {}),
        )
        assert dashboard.heartbeat_task is not None
        dashboard.pending = True
        dashboard.refresh()
        assert dashboard.emergency_button.visible and not dashboard.emergency_button.disabled
        assert not dashboard.stop_button.disabled
        await dashboard.stop(None)
        robot.stop.assert_awaited_once_with(dashboard.current.id)
        assert not dashboard.manual.buttons["stop"].disabled
        await dashboard.manual.press(SimpleNamespace(control=dashboard.manual.buttons["stop"]))
        robot.safety_stop.assert_awaited_once()
        assert await store.current(dashboard.configuration_key(robot, second), second) == {
            "arguments": ""
        }

    asyncio.run(check())


def test_voice_stop_stays_enabled_and_uses_safety_stop_during_script_start():
    from datetime import UTC, datetime
    from uuid import uuid4

    from common.protocol import RunStarted, SafetyState, Script

    async def check():
        spawned = asyncio.Event()
        reply = asyncio.Event()
        run = RunStarted(
            id=uuid4(),
            script_id="distance",
            status="running",
            pid=None,
            started_at=datetime.now(UTC),
            elapsed_seconds=0,
            exit_code=None,
            lease=uuid4(),
        )

        async def start(*args, **kwargs):
            spawned.set()
            await reply.wait()
            return run

        robot = SimpleNamespace(
            kind="yahboom",
            manual_available=True,
            observability_available=False,
            files_available=False,
            camera_available=False,
            start=start,
            stop=AsyncMock(),
            safety_stop=AsyncMock(
                return_value=SafetyState(latched=True, motor_disable_confirmed=True)
            ),
            heartbeat=AsyncMock(),
            start_manual=AsyncMock(),
        )
        page = SimpleNamespace(
            web=False,
            width=390,
            height=844,
            services=[],
            update=Mock(),
            add=Mock(),
            run_task=Mock(),
            platform=ft.PagePlatform.LINUX,
        )
        dashboard = Dashboard(page)
        dashboard.mount()
        dashboard.robot, dashboard.connected, dashboard.safety = robot, True, SafetyState()
        dashboard.update_catalog(
            [Script(id=run.script_id, name="Дальномер", description="", requires_heartbeat=True)]
        )
        dashboard.refresh()
        dashboard.manual.voice_requested = True
        dashboard.manual.close_microphone = AsyncMock()

        launching = asyncio.create_task(dashboard.start(None))
        try:
            await asyncio.wait_for(spawned.wait(), timeout=2)
            assert dashboard.manual.voice_requested
            dashboard.manual.close_microphone.assert_not_awaited()
            await dashboard.manual.on_phrase("вперёд")
            robot.start_manual.assert_not_awaited()
            await dashboard.manual.on_phrase("стоп")
            robot.safety_stop.assert_awaited_once_with()
            assert dashboard.safety.motor_disable_confirmed is True
        finally:
            reply.set()
            await launching
            await dashboard.disconnect()
        robot.heartbeat.assert_not_awaited()

    asyncio.run(check())


def test_voice_stop_can_be_enabled_while_an_uploaded_script_runs():
    from datetime import UTC, datetime
    from uuid import uuid4

    from common.protocol import RunStarted, SafetyState

    async def check():
        robot = SimpleNamespace(
            kind="yahboom",
            manual_available=False,
            observability_available=False,
            files_available=False,
            camera_available=False,
            safety_stop=AsyncMock(
                return_value=SafetyState(latched=True, motor_disable_confirmed=True)
            ),
            start_manual=AsyncMock(),
        )
        page = SimpleNamespace(
            web=False,
            width=390,
            height=844,
            services=[],
            update=Mock(),
            add=Mock(),
            run_task=Mock(),
            platform=ft.PagePlatform.LINUX,
        )
        dashboard = Dashboard(page)
        dashboard.mount()
        dashboard.robot, dashboard.connected, dashboard.safety = robot, True, SafetyState()
        dashboard.current = RunStarted(
            id=uuid4(),
            script_id="uploaded-mission",
            status="running",
            pid=None,
            started_at=datetime.now(UTC),
            elapsed_seconds=1,
            exit_code=None,
        )
        dashboard.refresh()
        dashboard.manual.voice.start = AsyncMock()

        try:
            assert dashboard.manual.microphone.visible
            assert not dashboard.manual.microphone.disabled
            await dashboard.manual.toggle_voice(None)
            await dashboard.manual.on_phrase("назад")
            robot.start_manual.assert_not_awaited()
            await dashboard.manual.on_phrase("стоп")
            robot.safety_stop.assert_awaited_once_with()
            assert dashboard.safety.latched
        finally:
            await dashboard.disconnect()

    asyncio.run(check())


def test_theme_roundtrip_keeps_script_controls_and_connection():
    from client.appearance import THEME_KEY
    from common.protocol import Script

    async def check():
        for width in (320, 390, 1280):
            page = SimpleNamespace(
                width=width,
                height=800,
                web=False,
                platform=ft.PagePlatform.LINUX,
                services=[],
                run_task=Mock(),
                add=Mock(),
                update=Mock(),
            )
            d = Dashboard(page)
            d.mount()
            assert page.theme_mode == ft.ThemeMode.LIGHT
            assert page.dark_theme.color_scheme.surface != page.theme.color_scheme.surface
            robot = SimpleNamespace(
                kind="mock",
                custom_scripts_available=True,
                sudo_available=True,
                manual_available=True,
                files_available=True,
                observability_available=True,
                camera_available=False,
            )
            d.robot = robot
            d.connected = True
            d.update_catalog(
                [Script(id="uploaded-a", name="demo.py", command_line=True, description="")]
            )
            d.arguments.value = "--speed 25"
            d.refresh()
            original = d.manual.dial.src
            prefs = SimpleNamespace(
                get=AsyncMock(return_value=True), set=AsyncMock(return_value=True)
            )
            d.configurations.preferences = prefs
            await d.restore_theme()
            assert d.manual.dial.src != original and d.drawer.dark
            assert d.theme_button.icon == ft.Icons.LIGHT_MODE_OUTLINED
            await d.toggle_theme(None)
            prefs.set.assert_awaited_once_with(THEME_KEY, False)
            await d.restore_theme()
            assert page.theme_mode == ft.ThemeMode.LIGHT
            assert d.manual.dial.src == original and not d.drawer.dark
            assert d.arguments.value == "--speed 25" and d.selector.value == "uploaded-a"
            assert (
                d.robot is robot and d.emergency_strip.visible and not d.emergency_button.disabled
            )
            await d.toggle_theme(None)
            prefs.set.assert_awaited_with(THEME_KEY, True)
            assert page.theme_mode == ft.ThemeMode.DARK

    asyncio.run(check())


@pytest.mark.parametrize("sudo", [False, True])
def test_run_python_from_files_uses_exact_path_and_standard_launch(sudo, monkeypatch):
    import hashlib
    from datetime import UTC, datetime
    from uuid import uuid4

    from common.protocol import RunStarted, Script

    async def check():
        page = SimpleNamespace(
            width=390,
            height=844,
            web=False,
            platform=ft.PagePlatform.ANDROID,
            services=[],
            update=Mock(),
            add=Mock(),
            run_task=Mock(),
        )
        d = Dashboard(page)
        d.mount()
        folder = "/home/pi/Мой проект"
        path = folder + "/demo.py"
        script = Script(
            id="uploaded-" + hashlib.sha256(path.encode()).hexdigest(),
            name="demo.py",
            description=folder,
            command_line=True,
            requires_heartbeat=True,
        )
        other = script.model_copy(update={"id": "uploaded-other"})
        run = RunStarted(
            id=uuid4(),
            lease=uuid4(),
            script_id=script.id,
            status="running",
            pid=None,
            started_at=datetime.now(UTC),
            elapsed_seconds=0,
            exit_code=None,
        )
        robot = SimpleNamespace(
            url="http://test",
            kind="mock",
            observability_available=False,
            files_available=False,
            camera_available=False,
            custom_scripts_available=True,
            sudo_available=True,
            catalog=AsyncMock(return_value=[other, script]),
            start=AsyncMock(return_value=run),
            heartbeat=AsyncMock(),
        )
        d.ssh_session = SimpleNamespace(
            closed=False,
            manages_agent=True,
            select_folder=AsyncMock(),
            prepare_agent=AsyncMock(return_value=("http://robot", "token")),
        )
        d.ssh_target = SshTarget("pi.local", 22, "pi")
        d.files_open = True

        def connect(agent):
            d.robot = agent
            d.connected = True
            d.first_frame.set()

        if sudo:
            connect(robot)
            d.update_catalog([other])
        else:
            monkeypatch.setattr("client.main.RobotConnection", Mock(return_value=robot))
            monkeypatch.setattr(d, "connect_agent", connect)
        d.refresh()
        args = '--label "Мой опыт"'

        async def accept(page, title, content, action, **kwargs):
            if title == "Запуск Python":
                assert not content.controls[-1].value
                content.controls[-2].value = args
                content.controls[-1].value = sudo
            else:
                assert sudo and title == "Запуск от root"
            return True

        monkeypatch.setattr("client.main.confirm", accept)
        try:
            await d.launch_file(folder, "demo.py")
            robot.start.assert_awaited_once_with(
                script.id,
                {"arguments": args},
                requires_heartbeat=True,
                **({"sudo": True} if sudo else {}),
            )
            assert not d.files_open and d.emergency_strip.visible and not d.sudo.value
            assert d.leased_run == run.id
            if not sudo:
                d.ssh_session.prepare_agent.assert_awaited_once_with(None, experiments_dir=folder)
        finally:
            d.drop_lease()

    asyncio.run(check())
