"""Regression tests proving direct Telegram user replies remain active with
TELEGRAM_NON_REPLY_ENABLED off.
"""
from __future__ import annotations

import asyncio
import importlib.util
import sqlite3
import sys
import types
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import security_config


def test_telegram_bot_direct_user_replies_remain_active(monkeypatch):
    monkeypatch.delenv("TELEGRAM_NON_REPLY_ENABLED", raising=False)

    tb_source = (ROOT / "telegram_bot.py").read_text(encoding="utf-8")
    assert "allow_telegram_non_reply" not in tb_source
    assert "telegram_non_reply_enabled" not in tb_source
    assert "TELEGRAM_NON_REPLY_ENABLED" not in tb_source

    import ast

    tree = ast.parse(tb_source)
    fn_node = next(
        node
        for node in tree.body
        if isinstance(node, ast.AsyncFunctionDef) and node.name == "_reply_instance_private"
    )
    ns = {"Update": object}
    exec(compile(ast.Module(body=[fn_node], type_ignores=[]), "telegram_bot.py", "exec"), ns)
    replies = []

    class _FakeMessage:
        async def reply_text(self, text):
            replies.append(text)

    asyncio.run(ns["_reply_instance_private"](SimpleNamespace(message=_FakeMessage())))
    assert len(replies) == 1


def _import_telegram_bot_for_test():
    """Import real telegram_bot module with minimal offline SDK stubs."""
    import contextlib
    import os

    os.environ.setdefault("TELEGRAM_BOT_TOKEN", "test-token-not-a-real-secret")

    class _StubClient:
        def __init__(self, *args, **kwargs):
            pass

    missing = object()
    saved_attrs = []
    created_modules = []

    def _ensure_attr(mod_name: str, attr: str, value) -> None:
        mod = sys.modules.get(mod_name)
        if mod is None:
            mod = types.ModuleType(mod_name)
            sys.modules[mod_name] = mod
            created_modules.append(mod_name)
        if not hasattr(mod, attr):
            saved_attrs.append((mod, attr, missing))
            setattr(mod, attr, value)

    _ensure_attr("telegram", "Update", type("Update", (), {}))
    _ensure_attr("telegram", "BotCommand", type("BotCommand", (), {}))
    for name, value in {
        "Application": type("Application", (), {}),
        "CommandHandler": type("CommandHandler", (), {}),
        "MessageHandler": type("MessageHandler", (), {}),
        "ContextTypes": types.SimpleNamespace(DEFAULT_TYPE=object()),
        "filters": types.SimpleNamespace(VOICE=object(), AUDIO=object()),
    }.items():
        _ensure_attr("telegram.ext", name, value)

    @contextlib.contextmanager
    def _sdk_stubs():
        try:
            for mod_name, attr in (("openai", "OpenAI"), ("anthropic", "Anthropic")):
                mod = sys.modules.get(mod_name)
                if mod is None:
                    mod = types.ModuleType(mod_name)
                    sys.modules[mod_name] = mod
                    created_modules.append(mod_name)
                saved_attrs.append((mod, attr, getattr(mod, attr, missing)))
                setattr(mod, attr, _StubClient)
            yield
        finally:
            for mod, attr, prev in reversed(saved_attrs):
                if prev is missing:
                    delattr(mod, attr)
                else:
                    setattr(mod, attr, prev)
            for mod_name in created_modules:
                sys.modules.pop(mod_name, None)

    with _sdk_stubs():
        import telegram_bot

    return telegram_bot


def test_telegram_bot_normal_text_audio_and_document_replies_work_with_switch_off(
    tmp_path, monkeypatch
):
    """Prove normal text, audio, and document direct reply flows keep working
    with TELEGRAM_NON_REPLY_ENABLED=false (default) using simulated sends.
    """
    monkeypatch.setenv("TELEGRAM_NON_REPLY_ENABLED", "false")
    assert security_config.telegram_non_reply_enabled() is False

    telegram_bot = _import_telegram_bot_for_test()

    class _FakeChat:
        def __init__(self):
            self.actions = []

        async def send_action(self, action=None, **kwargs):
            self.actions.append(action)

    class _FakeMessage:
        def __init__(self, text="", voice=None):
            self.text = text
            self.caption = None
            self.voice = voice
            self.audio = None
            self.message_id = 10
            self.chat = _FakeChat()
            self.text_replies = []
            self.audio_replies = []
            self.document_replies = []

        async def reply_text(self, text, **kwargs):
            self.text_replies.append({"text": text, "kwargs": kwargs})

        async def reply_audio(self, audio=None, filename=None, title=None, **kwargs):
            data = audio.read() if hasattr(audio, "read") else audio
            self.audio_replies.append(
                {"data": data, "filename": filename, "title": title, "kwargs": kwargs}
            )

        async def reply_document(self, document=None, filename=None, caption=None, **kwargs):
            try:
                data = document.read() if hasattr(document, "read") else document
            finally:
                if hasattr(document, "close"):
                    document.close()
            self.document_replies.append(
                {"data": data, "filename": filename, "caption": caption, "kwargs": kwargs}
            )

    class _FakeTelegramFile:
        async def download_as_bytearray(self):
            return bytearray(b"FAKE_OGG_INPUT")

    class _FakeBot:
        async def get_file(self, file_id):
            assert file_id == "voice-1"
            return _FakeTelegramFile()

    user = SimpleNamespace(id=555001, first_name="Lucas", username="lucas")
    context = SimpleNamespace(user_data={}, bot=_FakeBot())

    fake_db = SimpleNamespace(
        conn=sqlite3.connect(":memory:"),
        get_user_conversations=lambda *_a, **_kw: [],
        conversations_to_chat_history=lambda _convs: [],
    )
    engine_calls = []

    def _fake_process_message(*, user_id, message, chat_history):
        engine_calls.append({"user_id": user_id, "message": message})
        if "por audio" in message:
            return {"response": "Resposta em audio direta."}
        return {"response": "Resposta textual direta."}

    monkeypatch.setattr(telegram_bot, "ensure_user_in_database", lambda _u: "admin-user-1")
    monkeypatch.setattr(telegram_bot, "ADMIN_IDS", {555001})
    monkeypatch.setattr(telegram_bot, "_is_admin_telegram_user", lambda _u: True)
    monkeypatch.setattr(telegram_bot.bot_state, "db", fake_db)
    monkeypatch.setattr(telegram_bot.bot_state, "proactive", None)
    monkeypatch.setattr(telegram_bot.bot_state, "total_messages_processed", 5)
    monkeypatch.setattr(
        telegram_bot.bot_state,
        "jung_engine",
        SimpleNamespace(process_message=_fake_process_message),
    )

    # 1. Normal text reply flow.
    text_update = SimpleNamespace(effective_user=user, message=_FakeMessage(text="Ola, Jung!"))
    asyncio.run(telegram_bot.handle_message(text_update, context))
    assert [r["text"] for r in text_update.message.text_replies] == ["Resposta textual direta."]
    assert engine_calls[-1]["message"] == "Ola, Jung!"

    # 2. Normal audio reply flow (voice input -> transcription -> audio reply).
    audio_events = []

    class _FakeTranscriber:
        model = "fake-asr"

        def available(self):
            return True

        def transcribe(self, raw_bytes, audio_format):
            assert raw_bytes == b"FAKE_OGG_INPUT"
            assert audio_format == "ogg"
            return SimpleNamespace(transcript="Oi por audio", model="fake-asr")

    class _FakeSpeaker:
        def available(self):
            return True

        def synthesize(self, response_text):
            assert response_text == "Resposta em audio direta."
            return SimpleNamespace(
                audio_bytes=b"FAKE_MP3_OUTPUT",
                response_format="mp3",
                model="fake-tts",
                raw_response_id="tts-1",
            )

    monkeypatch.setattr(telegram_bot, "audio_input_enabled", lambda: True)
    monkeypatch.setattr(telegram_bot, "audio_reply_enabled", lambda: True)
    monkeypatch.setattr(telegram_bot, "TelegramAudioTranscriber", _FakeTranscriber)
    monkeypatch.setattr(telegram_bot, "TelegramAudioSpeaker", _FakeSpeaker)
    monkeypatch.setattr(
        telegram_bot,
        "_record_telegram_audio_event",
        lambda *args, **kwargs: audio_events.append((args, kwargs)),
    )

    voice = SimpleNamespace(file_id="voice-1", mime_type="audio/ogg", file_size=14, duration=2)
    audio_update = SimpleNamespace(effective_user=user, message=_FakeMessage(voice=voice))
    asyncio.run(telegram_bot.handle_message(audio_update, context))
    assert [r["text"] for r in audio_update.message.text_replies] == [
        "Transcricao recebida:\n\nOi por audio"
    ]
    assert len(audio_update.message.audio_replies) == 1
    assert audio_update.message.audio_replies[0]["data"] == b"FAKE_MP3_OUTPUT"
    assert audio_update.message.audio_replies[0]["filename"] == "jungagent-response.mp3"
    assert "upload_audio" in audio_update.message.chat.actions
    assert len(audio_events) == 1

    # 3. Normal document reply flow (/meu_perfil with profile > 4096 chars).
    # Other tests in the full CI suite replace `sys.modules["user_profile_writer"]`
    # and `sys.modules["engines.participant_files"]` with stubs, so bind isolated
    # modules for the duration of this test via monkeypatch.setitem.
    profile_content = "# Perfil consolidado\n" + ("linha de perfil\n" * 300)
    assert len(profile_content) > 4096
    pf_spec = importlib.util.spec_from_file_location(
        "_kill_switch_real_participant_files",
        ROOT / "engines" / "participant_files.py",
    )
    participant_files = importlib.util.module_from_spec(pf_spec)
    pf_spec.loader.exec_module(participant_files)
    monkeypatch.setattr(
        participant_files,
        "relation_file_scope",
        lambda _db, _uid: ("jung_v1", "rel-admin"),
    )
    fake_upw = types.ModuleType("user_profile_writer")
    fake_upw.DATA_DIR = str(tmp_path)
    monkeypatch.setitem(sys.modules, "user_profile_writer", fake_upw)
    monkeypatch.setitem(sys.modules, "engines.participant_files", participant_files)
    profile_dir = participant_files.participant_dir(
        str(tmp_path),
        agent_instance="jung_v1",
        relation_id="rel-admin",
        user_id="admin-user-1",
    )
    profile_dir.mkdir(parents=True, exist_ok=True)
    (profile_dir / "profile.md").write_text(profile_content, encoding="utf-8")

    doc_update = SimpleNamespace(effective_user=user, message=_FakeMessage())
    asyncio.run(telegram_bot.meu_perfil_command(doc_update, context))
    assert len(doc_update.message.document_replies) == 1
    assert doc_update.message.document_replies[0]["filename"] == "meu_perfil.md"
    assert doc_update.message.document_replies[0]["caption"] == "Seu perfil psicológico consolidado."
    assert doc_update.message.document_replies[0]["data"] == profile_content.encode("utf-8")
