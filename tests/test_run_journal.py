from datetime import UTC, datetime
from uuid import uuid4

from client.run_journal import RunJournal
from common.protocol import LogLine, RunState, SafetyState

NOW = datetime(2026, 11, 24, 12, tzinfo=UTC)


def test_full_and_important_journal_use_the_same_run():
    journal = RunJournal()
    run = RunState(
        id=uuid4(),
        script_id="test",
        status="running",
        pid=None,
        started_at=NOW,
        elapsed_seconds=0,
        exit_code=None,
    )
    journal.record_run(None, run)
    journal.record_run(run, run)
    for sequence, level, message in (
        (1, "INFO", "ordinary progress"),
        (2, "WARNING", "important warning"),
    ):
        journal.record_line(
            LogLine(sequence=sequence, timestamp=NOW, source="stdout", level=level, message=message)
        )
    journal.record_run(run, run.model_copy(update={"status": "succeeded", "exit_code": 0}))
    journal.record_safety(None, SafetyState(latched=True, reason="lost link"))
    assert [item.value.rsplit("  ", 1)[-1] for item in journal.full.controls] == [
        "ordinary progress",
        "important warning",
    ]
    summary = [item.content.controls[-1].controls[-1].value for item in journal.summary.controls]
    assert summary == [
        "Запуск начат.",
        "important warning",
        "Запуск завершён.",
        "Аварийная блокировка включена. lost link",
    ]
    journal.set_mode("full")
    assert journal.terminal.visible and not journal.timeline.visible
    journal.reset()
    assert not journal.full.controls and not journal.summary.controls
    assert journal.terminal.visible


def test_manual_movement_events_are_visible_in_the_important_journal():
    journal = RunJournal()
    entries = (
        ("manual_started", "Вперёд"),
        ("progress", "Обычное сообщение"),
        ("manual_finished", "Движение завершено."),
    )
    for sequence, (event, message) in enumerate(entries, start=1):
        journal.record_line(
            LogLine(
                sequence=sequence,
                timestamp=NOW,
                source="stdout",
                level="INFO",
                event=event,
                message=message,
            )
        )

    assert [item.content.controls[-1].controls[-1].value for item in journal.summary.controls] == [
        "Вперёд",
        "Движение завершено.",
    ]
    assert [item.value.rsplit("  ", 1)[-1] for item in journal.full.controls] == [
        message for _, message in entries
    ]


def test_full_log_search_and_warning_filter_apply_to_new_lines():
    journal = RunJournal()
    journal.search.value = "датчик"
    journal.issues.selected = True
    for index, (level, message) in enumerate(
        [("INFO", "Датчик"), ("WARNING", "ДАТЧИК"), ("ERROR", "Камера")]
    ):
        journal.record_line(
            LogLine(
                sequence=index + 1, timestamp=NOW, source="stdout", level=level, message=message
            )
        )
    assert [item.visible for item in journal.full.controls] == [False, True, False]
    assert journal.counter.value == "1/3"
    journal.reset()
    assert journal.search.value == "" and not journal.issues.selected
