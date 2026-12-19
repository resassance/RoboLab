from datetime import UTC, datetime, timedelta
from uuid import uuid4

from client.experiments import TelemetryPanel, history_chart
from common.protocol import MetricSample, SystemTelemetry


def test_telemetry_shows_equal_metric_cards_and_all_live_charts():
    panel = TelemetryPanel(None)
    sample = SystemTelemetry(
        timestamp=datetime(2026, 11, 24, tzinfo=UTC),
        robot="yahboom",
        cpu_percent=15,
        ram_used_bytes=5 * 2**30,
        ram_total_bytes=16 * 2**30,
        network_operational=True,
        run_id=uuid4(),
        metrics={"distance": 12.5, "angle": 40},
    )

    panel.samples.append(sample)
    panel.render(sample)

    assert len(panel.readings.controls) == 4
    assert len({card.height for card in panel.readings.controls}) == 1
    assert all(card.col == panel.readings.controls[0].col for card in panel.readings.controls)
    assert len(panel.chart_grid.controls) == 7
    assert panel.plots["ram_used_bytes"].points == [(sample.timestamp, 5120)]
    assert panel.plots["temperature_c"].range.value == "Для графика пока нет данных."
    assert panel.plots["metric:distance"].points == [(sample.timestamp, 12.5)]
    assert panel.plots["metric:angle"].points == [(sample.timestamp, 40)]


def test_telemetry_chart_history_is_reused_without_mixing_experiments():
    panel = TelemetryPanel(None)
    now = datetime(2026, 11, 24, tzinfo=UTC)
    sample = SystemTelemetry(
        timestamp=now, robot="mock", run_id=uuid4(), metrics={"speed": 2, "angle": 4}
    )
    panel.samples.append(sample)
    panel.render(sample)
    speed_plot = panel.plots["metric:speed"]

    next_sample = sample.model_copy(update={"timestamp": now + timedelta(seconds=1)})
    panel.samples.append(next_sample)
    panel.render(next_sample)
    assert panel.plots["metric:speed"] is speed_plot
    assert speed_plot.points == [(now, 2), (next_sample.timestamp, 2)]

    other_run = next_sample.model_copy(
        update={
            "timestamp": now + timedelta(seconds=2),
            "run_id": uuid4(),
            "metrics": {"speed": 7},
        }
    )
    panel.samples.append(other_run)
    panel.render(other_run)
    assert "metric:angle" not in panel.plots
    assert panel.plots["metric:speed"].points == [
        (now, None),
        (next_sample.timestamp, None),
        (other_run.timestamp, 7),
    ]


def test_experiment_history_exposes_every_series_on_one_page():
    now = datetime(2026, 11, 24, tzinfo=UTC)
    graph = history_chart(
        [
            MetricSample(timestamp=now, name="speed", value=2),
            MetricSample(timestamp=now, name="angle", value=4),
        ]
    )
    assert [card.content.controls[0].value for card in graph.controls] == ["angle", "speed"]


def test_drawer_uses_live_samples_and_adapts_to_mobile():
    from client.experiments import TelemetryDrawer

    drawer = TelemetryDrawer(False)
    sample = SystemTelemetry(
        timestamp=datetime.now(UTC), robot="mock", cpu_percent=25, temperature_c=46
    )
    drawer.render(sample)
    drawer.layout(False)
    assert drawer.grid.visible and "25" in drawer.values[0].value
    drawer.layout(True)
    drawer.render(sample)
    assert not drawer.grid.visible and "46" in drawer.summary.value
    assert all(not line.visible for line in drawer.lines)


def test_period_and_marker_persist_when_panel_reopens():
    import asyncio
    from types import SimpleNamespace

    from client.experiments import TelemetryDrawer

    source = TelemetryDrawer(True)
    now = datetime.now(UTC)
    for offset in (0, 50, 55, 70):
        source.render(
            SystemTelemetry(
                timestamp=now + timedelta(seconds=offset), robot="mock", cpu_percent=offset
            )
        )
    panel = TelemetryPanel(None, source)
    panel.start()
    assert len(panel.plots["cpu_percent"].points) == 3
    asyncio.run(source.select_period(SimpleNamespace(control=SimpleNamespace(data=15))))
    assert [v for _, v in panel.plots["cpu_percent"].points] == [55, 70]
    asyncio.run(source.mark_now(None))
    panel.close()
    source.render(
        SystemTelemetry(timestamp=now + timedelta(seconds=75), robot="mock", cpu_percent=75)
    )
    panel = TelemetryPanel(None, source)
    panel.start()
    assert [v for _, v in panel.plots["cpu_percent"].points] == [70, 75]
    assert panel.ranges[-1].bgcolor != panel.ranges[0].bgcolor
    assert not hasattr(source, "period")
    asyncio.run(source.select_period(SimpleNamespace(control=SimpleNamespace(data=3600))))
    assert len(source.window()) == 5


def test_hidden_drawer_keeps_polling_without_a_tab_and_survives_error(monkeypatch):
    import asyncio
    from contextlib import nullcontext
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from client.connection import RobotError
    from client.experiments import TelemetryDrawer

    now = datetime.now(UTC)
    first = SystemTelemetry(timestamp=now, robot="mock", cpu_percent=11)
    last = first.model_copy(update={"timestamp": now + timedelta(seconds=2), "cpu_percent": 17})
    robot = SimpleNamespace(
        http_client=lambda: nullcontext(None),
        telemetry=AsyncMock(side_effect=[first, RobotError("offline"), last]),
    )
    drawer = TelemetryDrawer(True)

    async def tick(delay):
        if robot.telemetry.await_count == 3:
            raise asyncio.CancelledError

    monkeypatch.setattr(asyncio, "sleep", tick)

    async def check():
        try:
            await drawer.poll(robot)
        except asyncio.CancelledError:
            pass

    asyncio.run(check())
    assert list(drawer.samples) == [first, last] and not drawer.error
    panel = TelemetryPanel(robot, drawer)
    panel.start()
    assert len(panel.plots["cpu_percent"].points) == 2


def test_history_range_and_relative_comparison():
    from client.experiments import ComparisonPlot, HistoryRange, relative_series, run_summary
    from common.protocol import Experiment, ExperimentDetails

    now = datetime.now(UTC)
    run = Experiment(
        id=uuid4(),
        script_name="test.py",
        script_id="a",
        started_at=now,
        status="succeeded",
        elapsed_seconds=61,
    )
    details = ExperimentDetails(
        run=run,
        telemetry=[
            MetricSample(
                name="ram_used_bytes", timestamp=now + timedelta(seconds=i), value=(i + 1) * 2**20
            )
            for i in (0, 10, 60)
        ],
    )
    view = HistoryRange(details)
    view.slider.start_value = 5
    view.slider.end_value = 20
    view.render()
    card = view.charts.controls[1].controls[0].content.controls
    assert card[0].value == "Занято ОЗУ, МиБ"
    assert "11–11 МиБ" in card[2].value
    data = relative_series(details)
    assert data["Занято ОЗУ, МиБ"] == [(0, 1), (10, 11), (60, 61)]
    assert run_summary(details)["Пик ОЗУ"] == "61.0 МиБ"
    plot = ComparisonPlot([data, {}, data])
    assert len(plot.legend.controls) == 3 and "нет данных" in plot.legend.controls[1].value


def test_selection_across_pages_and_comparison(monkeypatch):
    import asyncio
    from unittest.mock import AsyncMock, Mock

    import flet as ft

    from client.experiments import ExperimentsPanel
    from common.protocol import Experiment, ExperimentDetails

    monkeypatch.setattr(ft.Control, "update", lambda self: None)
    runs = [
        Experiment(
            id=uuid4(),
            script_id="a",
            script_name=f"run{i}.py",
            started_at=datetime.now(UTC),
            elapsed_seconds=i,
            status="succeeded",
        )
        for i in range(4)
    ]
    robot = Mock()
    robot.experiment = AsyncMock(side_effect=[ExperimentDetails(run=r) for r in runs])
    panel = ExperimentsPanel(None, robot, None)
    for page in (runs[:2], runs[2:]):
        panel.page_items = page
        panel.render_list()
        asyncio.run(panel.select_page(None))
    assert len(panel.selected) == 4 and not panel.compare_button.disabled
    asyncio.run(panel.load_comparison())
    assert robot.experiment.await_count == 4
    assert panel.body.controls[1].value.endswith("4")


def test_downsampling_preserves_extrema_and_endpoints():
    from client.experiments import extrema

    points = [(i, 2) for i in range(3600)]
    points[84] = (84, -2)
    points[278] = (278, 100)
    result = extrema(points)
    assert len(result) <= 202
    assert {points[i] for i in (0, 84, 278, 3599)}.issubset(result)
