"""A4: the runtime and its schedulers do not depend on ``TELEGRAM_BOT_TOKEN``.

The real ``lifespan`` and scheduler code of ``main.py`` are executed (extracted
by AST, as ``main`` itself cannot be imported without the web stack), with a
real SQLite database and the real instance schedulers. Only the leaves are
replaced: the phase run, the WILL pulse engine, the other jobs and Telegram.
"""
from __future__ import annotations

import ast
import asyncio
import logging
import os
import sys
import types
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import List

import pytest

import consciousness_loop
import will_pressure
from instance_config import AGENT_INSTANCE
from tests.m2_transport_identity_support import _db, _register

ROOT = Path(__file__).resolve().parents[1]
FUNCTIONS = ("setup_bot_commands", "_start_telegram_bot", "_start_background_schedulers",
             "_stop_background_schedulers", "lifespan")
PILOT = "a4_pilot"


class _Jobs:
    """Every other background job: records start and cancellation."""

    def __init__(self):
        self.started, self.cancelled = [], []

    def job(self, name):
        async def run(*_args):
            self.started.append(name)
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                self.cancelled.append(name)
                raise
        return run


def _module(monkeypatch, name, **attributes):
    module = types.ModuleType(name)
    module.__dict__.update(attributes)
    monkeypatch.setitem(sys.modules, name, module)


def _load_lifespan(namespace):
    path = ROOT / "main.py"
    tree = ast.parse(path.read_text(encoding="utf-8"))
    nodes = [node for node in tree.body
             if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
             and node.name in FUNCTIONS]
    assert sorted(node.name for node in nodes) == sorted(FUNCTIONS)
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(path), "exec"), namespace)
    return namespace["lifespan"]


@pytest.fixture
def runtime(tmp_path, monkeypatch):
    db = _db(tmp_path)
    db.register_agent_instance(instance_id=AGENT_INSTANCE, display_name="Legacy")
    db.register_agent_instance(instance_id=PILOT, display_name="Pilot")
    db.update_agent_instance_consciousness_loop(PILOT, True)
    db.update_agent_instance_proactivity(PILOT, True)
    relation = _register(db, "alice", instance=PILOT)
    db.conn.execute("UPDATE agent_relations SET role='admin' WHERE relation_id=?", (relation,))
    db.conn.commit()

    seen = SimpleNamespace(db=db, loop=[], pulses=[], migrations=[], tasks=[], jobs=_Jobs())

    def sync_loop(manager, trigger_source="consciousness_loop", notify_admin=False):
        seen.loop.append((manager.agent_instance, trigger_source))
        return {"action": "phase_transition", "cycle_id": "c1", "current_phase": "dream"}

    def run_pulse(engine, user_id, *_args, **kwargs):
        seen.pulses.append((kwargs["agent_instance"], user_id))
        return {"status": "no_pressure"}

    monkeypatch.setattr(consciousness_loop.ConsciousnessLoopManager, "sync_loop", sync_loop)
    monkeypatch.setattr(will_pressure.WillPressureEngine, "run_pulse", run_pulse)
    monkeypatch.setattr(will_pressure.WillPressureEngine, "reconcile_pending_deliveries",
                        lambda engine, *_a, **_k: {})
    monkeypatch.setattr("engines.will_pulse_scheduler_instances.proactive_messages_enabled",
                        lambda: True)

    bot_state = SimpleNamespace(db=db)
    jobs = seen.jobs
    _module(monkeypatch, "telegram_bot", bot_state=bot_state, handle_message=object())
    _module(monkeypatch, "database_migrations",
            run_migrations_on_startup=lambda: seen.migrations.append(True) or True)
    _module(monkeypatch, "agent_identity_consolidation_job",
            identity_consolidation_scheduler=jobs.job("identity"))
    _module(monkeypatch, "jung_memory_consolidation",
            memory_consolidation_scheduler=jobs.job("memory"))
    _module(monkeypatch, "work.retention",
            attachment_retention_scheduler=jobs.job("retention"))
    _module(monkeypatch, "jung_proactive_advanced", ProactiveAdvancedSystem=lambda _db: object())

    # Each scheduler skips its warm-up, runs one round and then sleeps for good.
    sleeps = {}

    async def sleep(_seconds):
        task = asyncio.current_task()
        sleeps[task] = sleeps.get(task, 0) + 1
        if sleeps[task] > 1:
            await asyncio.Event().wait()

    def create_task(coroutine):
        task = asyncio.create_task(coroutine)
        seen.tasks.append(task)
        return task

    seen.namespace = {
        "__name__": "a4_main", "asyncio": SimpleNamespace(
            sleep=sleep, create_task=create_task, gather=asyncio.gather, Task=asyncio.Task,
            current_task=asyncio.current_task, to_thread=asyncio.to_thread),
        "os": os, "List": List, "FastAPI": object, "asynccontextmanager": asynccontextmanager,
        "logger": logging.getLogger("a4-lifespan"), "bot_state": bot_state,
        "proactive_messages_enabled": lambda: True,
        "get_setting_value": lambda *_args: 3,
    }
    return seen


async def _until(condition):
    for _ in range(1000):
        if condition():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("schedulers did not run")


def _run(seen, app):
    lifespan = _load_lifespan(seen.namespace)

    async def scenario():
        async with lifespan(app):
            await _until(lambda: len(seen.loop) >= 2 and seen.pulses
                         and len(seen.jobs.started) == 3)
            # "run" is the fake Telegram polling call, which returns; no job may.
            assert not [task for task in seen.tasks
                        if task.done() and task.get_coro().__name__ != "run"]
        return [task for task in seen.tasks if not task.done()]

    return asyncio.run(asyncio.wait_for(scenario(), 30))


def _assert_ran_and_stopped(seen, pending):
    assert seen.migrations == [True]
    assert sorted(seen.loop) == sorted(
        [(AGENT_INSTANCE, "scheduled_trigger"), (PILOT, "scheduled_trigger")])
    assert seen.pulses == [(PILOT, "alice")]
    assert pending == [] and len(seen.tasks) >= 9
    assert sorted(seen.jobs.cancelled) == ["identity", "memory", "retention"]
    names = {task.get_coro().__name__ for task in seen.tasks}
    assert {"consciousness_loop_scheduler", "will_pulse_scheduler",
            "knowledge_unit_index_scheduler", "extraction_retry_scheduler",
            "maturation_drain_scheduler", "world_consciousness_scheduler"} <= names
    leases = seen.db.conn.execute(
        "SELECT owner_token FROM consciousness_loop_scheduler_leases").fetchall()
    assert leases and all(row["owner_token"] is None for row in leases)


def _quiet_jobs(monkeypatch):
    world = SimpleNamespace(get_world_state=lambda _force: {})
    _module(monkeypatch, "world_consciousness", world_consciousness=world)
    _module(monkeypatch, "work.extraction_retry", run_extraction_retry=lambda _db: {})
    _module(monkeypatch, "engines.maturation_drain", run_maturation_drain=lambda _db: {})
    _module(monkeypatch, "core.db.knowledge_unit_index",
            run_knowledge_unit_index_drain=lambda _db: {})


def test_schedulers_start_run_and_stop_without_telegram_token(runtime, monkeypatch, caplog):
    _quiet_jobs(monkeypatch)
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    app = SimpleNamespace(state=SimpleNamespace())

    with caplog.at_level(logging.INFO):
        pending = _run(runtime, app)  # "Application" is absent: no bot is ever built

    _assert_ran_and_stopped(runtime, pending)
    assert app.state.telegram_app is None
    warning = next(r for r in caplog.records if "TELEGRAM_BOT_TOKEN ausente" in r.message)
    assert warning.levelno == logging.WARNING
    assert "Job de background encerrou com erro" not in caplog.text


def test_with_token_the_bot_still_starts_first_and_is_stopped(runtime, monkeypatch):
    _quiet_jobs(monkeypatch)
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "synthetic-token")
    events = []

    def step(name):
        async def run(*_args):
            events.append((name, len(runtime.tasks)))
        return run

    application = SimpleNamespace(
        add_handler=lambda _handler: None, initialize=step("initialize"), start=step("start"),
        stop=step("stop"), shutdown=step("shutdown"),
        updater=SimpleNamespace(start_polling=step("polling"), stop=step("updater_stop")),
        bot=SimpleNamespace(set_my_commands=step("commands")))

    class Builder:
        def __getattr__(self, name):
            return lambda *_args: application if name == "build" else self

    class Filter:
        def __getattr__(self, _name):
            return self

        def __and__(self, _other):
            return self

        __or__ = __and__

        def __invert__(self):
            return self

    handler = lambda *_args: object()
    _module(monkeypatch, "telegram", BotCommand=lambda name, _text: SimpleNamespace(command=name))
    runtime.namespace.update(
        Application=SimpleNamespace(builder=Builder), CommandHandler=handler,
        MessageHandler=handler, filters=Filter(),
        **{f"{name}_command": object() for name in
           ("start", "stats", "minha_jornada", "reset", "meu_perfil", "job")})
    app = SimpleNamespace(state=SimpleNamespace())

    pending = _run(runtime, app)

    assert app.state.telegram_app is application
    names = [name for name, _ in events]
    assert names[:2] == ["initialize", "start"] and "polling" in names
    assert dict(events)["initialize"] == 0  # bot first, schedulers after it
    assert names[-3:] == ["updater_stop", "stop", "shutdown"]
    assert pending == [] and runtime.loop and runtime.pulses


def test_importing_the_bot_module_without_token_does_not_raise():
    tree = ast.parse((ROOT / "telegram_bot.py").read_text(encoding="utf-8"))
    guards = [node for node in tree.body
              if isinstance(node, ast.If) and "TELEGRAM_BOT_TOKEN" in ast.dump(node.test)]
    assert guards
    assert not [child for node in guards for child in ast.walk(node)
                if isinstance(child, ast.Raise)]
