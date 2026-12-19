import asyncio
import json
import sys
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
import pytest

from agent.main import create_app

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="Uploaded experiments use Linux")

TOKEN = "local-uploaded-experiment-token-of-32-characters"
AUTH = {"Authorization": f"Bearer {TOKEN}"}


@asynccontextmanager
async def session(folder: Path, *, allow_sudo=False):
    app = create_app(TOKEN, experiments_dir=folder, allow_sudo=allow_sudo)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test", headers=AUTH
        ) as api:
            yield api


async def wait_result(api, run_id):
    async with asyncio.timeout(10):
        while True:
            response = await api.get(f"/history/{run_id}")
            if response.status_code == 200:
                details = response.json()
                if details["run"]["finished_at"] is not None:
                    return details
            await asyncio.sleep(0.02)


def test_uploaded_python_uses_cli_arguments_and_its_own_directory(tmp_path):
    folder = tmp_path / "Эксперименты"
    folder.mkdir()
    script = folder / "пробный скрипт.py"
    script.write_text(
        "import json, pathlib, sys\n"
        "pathlib.Path('result.json').write_text(json.dumps({"
        "'directory': str(pathlib.Path.cwd()), 'file': __file__, 'argv': sys.argv[1:]}))\n",
        encoding="utf-8",
    )
    (folder / "notes.txt").write_text("outside the catalog")
    (folder / "empty.py").mkdir()
    (folder / "alias.py").symlink_to(script)
    outside = tmp_path / "elsewhere.py"
    outside.write_text("raise AssertionError('outside selection')")
    (folder / "outside.py").symlink_to(outside)

    async def check():
        async with session(folder) as api:
            assert (await api.get("/health")).json()["custom_scripts_available"] is True
            assert (await api.get("/scripts", headers={"Authorization": ""})).status_code == 401
            response = await api.get("/scripts")
            assert response.status_code == 200
            custom = [entry for entry in response.json() if entry["command_line"]]
            assert [entry["name"] for entry in custom] == [script.name]
            identifier = custom[0]["id"]
            assert (await api.get("/scripts")).json() == response.json()
            assert identifier not in (script.name, str(script))

            for invalid in ("../elsewhere.py", str(outside), "outside.py"):
                rejected = await api.post("/runs", json={"script_id": invalid})
                assert rejected.status_code == 404
            for invalid in ({"arguments": '"unfinished'}, {"arguments": 1}, {"extra": "x"}):
                rejected = await api.post(
                    "/runs",
                    json={"script_id": identifier, "supports_lease": True, "parameters": invalid},
                )
                assert rejected.status_code == 422

            arguments = '--mode "slow drive" "" "$(echo no)" ";" ">" "marker.txt"'
            accepted = await api.post(
                "/runs",
                json={
                    "script_id": identifier,
                    "supports_lease": True,
                    "parameters": {"arguments": arguments},
                },
            )
            assert accepted.status_code == 201, accepted.text
            details = await wait_result(api, accepted.json()["id"])
            assert details["run"]["status"] == "succeeded"
            assert details["run"]["parameters"] == {"arguments": arguments}

    asyncio.run(check())
    assert json.loads((folder / "result.json").read_text()) == {
        "directory": str(folder),
        "file": str(script),
        "argv": ["--mode", "slow drive", "", "$(echo no)", ";", ">", "marker.txt"],
    }
    assert not (folder / "marker.txt").exists()


@pytest.fixture
def fake_sudo(tmp_path, monkeypatch):
    command = tmp_path / "sudo"
    command.write_text('#!/bin/sh\n[ "$1 $2 $3" = "-n -k --" ] || exit 10\nshift 3\nexec "$@"\n')
    command.chmod(0o700)
    monkeypatch.setattr("agent.supervisor.SUDO", str(command))
    return command


@pytest.mark.parametrize("sudo", [False, True])
def test_stop_interrupts_the_uploaded_script_and_its_child(tmp_path, sudo, fake_sudo):
    child = (
        "import signal, time\n"
        "from pathlib import Path\n"
        "def stop(*_):\n"
        "    Path('child-stopped').touch()\n"
        "    raise SystemExit(0)\n"
        "signal.signal(signal.SIGINT, stop)\n"
        "Path('child-ready').touch()\n"
        "time.sleep(60)\n"
    )
    (tmp_path / "with_child.py").write_text(
        "import subprocess, sys\n"
        "from pathlib import Path\n"
        f"child = subprocess.Popen([sys.executable, '-c', {child!r}])\n"
        "try:\n"
        "    child.wait()\n"
        "except KeyboardInterrupt:\n"
        "    child.wait(timeout=3)\n"
        "    Path('parent-stopped').touch()\n",
        encoding="utf-8",
    )

    async def check():
        async with session(tmp_path, allow_sudo=sudo) as api:
            catalog = (await api.get("/scripts")).json()
            identifier = next(script["id"] for script in catalog if script["command_line"])
            response = await api.post(
                "/runs", json={"script_id": identifier, "supports_lease": True, "sudo": sudo}
            )
            assert response.status_code == 201, response.text
            run_id = response.json()["id"]
            async with asyncio.timeout(10):
                while not (tmp_path / "child-ready").exists():
                    await asyncio.sleep(0.02)
            stopped = await api.post(f"/runs/{run_id}/stop")
            assert stopped.status_code == 200, stopped.text
            details = await wait_result(api, run_id)
            assert details["run"]["status"] == "stopped"
            assert (tmp_path / "child-stopped").exists()
            assert (tmp_path / "parent-stopped").exists()
            assert details["telemetry"]

    asyncio.run(check())


def test_sudo_requires_ssh_opt_in_and_custom_script(tmp_path, fake_sudo):
    (tmp_path / "run me.py").write_text(
        "import sys, pathlib\npathlib.Path('args').write_text(repr(sys.argv[1:]))\n"
    )

    async def check():
        async with session(tmp_path) as api:
            scripts = (await api.get("/scripts")).json()
            identifier = next(s["id"] for s in scripts if s["command_line"])
            builtin = next(s["id"] for s in scripts if not s["command_line"])
            data = {"script_id": identifier, "supports_lease": True, "sudo": True}
            assert (await api.post("/runs", json=data)).status_code == 403
        async with session(tmp_path, allow_sudo=True) as api:
            assert (await api.get("/health")).json()["sudo_available"]
            for invalid, status in [({"script_id": builtin}, 403), ({"sudo": "true"}, 422)]:
                assert (await api.post("/runs", json=data | invalid)).status_code == status
            data["parameters"] = {"arguments": '"two words" "" ";echo"'}
            result = await api.post("/runs", json=data)
            details = await wait_result(api, result.json()["id"])
            assert details["run"]["status"] == "succeeded"
            assert (tmp_path / "args").read_text() == "['two words', '', ';echo']"
            fake_sudo.write_text("#!/bin/sh\nexit 1\n")
            result = await api.post("/runs", json=data)
            details = await wait_result(api, result.json()["id"])
            assert details["run"]["status"] == "failed"
            assert "sudo" in str(details)

    asyncio.run(check())


@pytest.mark.parametrize("sudo", [False, True])
def test_custom_watchdog_renews_then_stops(tmp_path, monkeypatch, sudo, fake_sudo):
    monkeypatch.setattr("agent.supervisor.HEARTBEAT_TIMEOUT", 0.6)
    (tmp_path / "loop.py").write_text("import time; time.sleep(30)")

    async def check():
        async with session(tmp_path, allow_sudo=True) as api:
            script = next(s for s in (await api.get("/scripts")).json() if s["command_line"])
            request = {"script_id": script["id"], "supports_lease": True, "sudo": sudo}
            run = (await api.post("/runs", json=request)).json()
            for _ in range(4):
                await asyncio.sleep(0.2)
                response = await api.post(
                    f"/runs/{run['id']}/heartbeat", json={"lease": run["lease"]}
                )
                assert response.status_code == 204
            details = await wait_result(api, run["id"])
            assert details["run"]["status"] == "stopped"
            assert "Потеряна связь" in str(details)

    asyncio.run(check())
