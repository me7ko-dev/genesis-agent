"""The real `genesis serve` protocol stack with a stand-in agent, for
tests/interop.test.ts: the TypeScript client against the Python server.

Prints one JSON line {"port": N, "url": pairing URL} and serves until killed.
"""
from __future__ import annotations

import json
import sys
import tempfile
import threading
from collections import deque
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from genesis_agent import remote_server as rs

KEY = bytes(range(32))


def main() -> None:
    session: rs.RemoteSession
    workspace = Path(tempfile.mkdtemp(prefix="genesis-fake-"))
    # One saved conversation of this folder, for /resume (2026-10-15).
    from genesis_agent import chat_commands, session_index
    history = Path(tempfile.mkdtemp(prefix="genesis-fake-history-"))
    saved = history / "session_20261015_120000.json"
    saved.write_text(json.dumps([{"role": "system", "content": "s"},
                                 {"role": "user", "content": "стар въпрос"},
                                 {"role": "assistant", "content": "стар отговор"}],
                                ensure_ascii=False), encoding="utf-8")
    session_index.record(history, workspace, saved)
    conversations = chat_commands.Conversations(history_dir=history, new_file=lambda: None)
    state = {"messages": deque([{"role": "system", "content": "s"}], maxlen=200)}

    stream_next = threading.Event()

    def runner(text: str, ui, images=None) -> None:
        # Pictures from the phone (2026-10-15): say what arrived, as the model would see it.
        if images:
            from genesis_agent import vision
            ui.assistant("Видях: " + ", ".join(
                f"{vision.image_ref(p).get('name')} {vision.image_ref(p).get('mime')}" for p in images)
                + f" — {text}")
            return
        # The chat's own commands (/plan …) the way `genesis serve` runs them.
        state["messages"], prompt = rs.phone_command(
            text, ui, session, messages=state["messages"], workspace=workspace,
            conversations=conversations)
        if prompt is None:
            return
        if text == "тест-поток":
            for fragment in ("Първият модел", "Вторият модел"):
                ui.delta(fragment, start=True)
                if not stream_next.wait(10):
                    return
                stream_next.clear()
            ui.assistant("Вторият модел завърши.")
            return
        if text == "агент":
            from genesis_agent import agents
            agents._say("↳ reviewer: чета diff-а")
            ui.assistant("Под-агентът свърши.")
            return
        if text == "много":
            # Дълъг ход с кирилски изход: повече от един отговор (_REPLY_BYTES).
            for i in range(200):
                ui.tool("RUN_CMD", f"ред {i} " + "изход " * 700)
            ui.assistant("Готово с много.")
            return
        if text == "опасно":
            allowed = session.confirm("rm -rf build", ["изтрива папка"], timeout=10)
            ui.info(f"allowed={allowed}")
            return
        if text == "сесия":
            # Командата може да се запомни — картата носи третия бутон
            # (sandbox._decide го решава; тук — направо, 2026-10-15).
            allowed = session.confirm("pip install requests", ["инсталиране на пакети"],
                                      timeout=10, session_rule="pip install requests")
            ui.info(f"allowed={allowed}")
            return
        with ui.thinking("Genesis мисли..."):
            pass
        ui.tool("RUN_CMD", "$ echo " + text + "\n" + text)
        ui.assistant(f"Получих: **{text}** ✅\n\n```python\nprint({text!r})\n```")

    session = rs.RemoteSession(runner, state=rs.phone_state)
    rs.show_agent_progress(session)
    web = Path(sys.argv[sys.argv.index("--web") + 1]) if "--web" in sys.argv else None
    # The voice ops with stand-ins for Whisper and edge-tts (2026-10-15);
    # `--no-voice` is a server without them, like one without the voice extras.
    voice = "--no-voice" not in sys.argv

    def stt(audio: bytes, mime: str, language: str) -> str:
        if audio.startswith(b"FAIL"):
            from genesis_agent.voice import VoiceError
            raise VoiceError("няма ключ за Groq")
        return f"чух {len(audio)} байта {mime} {language}"

    def tts(text: str, name: str | None) -> tuple[bytes, str]:
        return b"ID3" + text.encode("utf-8"), "audio/mpeg"

    server = rs.RemoteServer(KEY, session, name="тест-компютър",
                             status=lambda: {"model": "fake/model", "workspace": "/w"},
                             web_root=web, voice=voice,
                             stt=stt if voice else None, tts=tts if voice else None)
    host = sys.argv[sys.argv.index("--host") + 1] if "--host" in sys.argv else "127.0.0.1"
    httpd = server.make_http(host, 0)
    port = httpd.server_address[1]
    print(json.dumps({"port": port, "url": rs.pairing_url(host, port, KEY, "тест-компютър")}),
          flush=True)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    for line in sys.stdin:  # докато тестът не затвори stdin
        if line.strip() == "stream-next":
            stream_next.set()


if __name__ == "__main__":
    main()
