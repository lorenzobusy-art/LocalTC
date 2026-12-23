"""Whisper on a graphics card that isn't NVIDIA's, through whisper.cpp's server (a stand-in one here)."""

import subprocess
import sys
import textwrap
import zipfile

import numpy as np
import pytest

from localtc import components
from localtc.stt import whisper, whispercpp

GB = 1024**3
AUDIO = np.zeros(16000, dtype=np.float32)

FAKE = textwrap.dedent("""
    import json, os, sys
    from http.server import BaseHTTPRequestHandler, HTTPServer
    args = sys.argv[1:]
    port = int(args[args.index("--port") + 1])

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a): pass
        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            if os.environ.get("FAKE_FAIL") == "call":
                self.send_response(500); self.end_headers(); return
            body = json.dumps({"text": " Ground, ready\\n to taxi.", "segments": [
                {"text": " Ground, ready to taxi.", "avg_logprob": -0.2, "no_speech_prob": 0.01}]}).encode()
            self.send_response(200); self.send_header("Content-Length", str(len(body))); self.end_headers()
            self.wfile.write(body)

    if os.environ.get("FAKE_FAIL") == "start":
        sys.exit(3)
    HTTPServer(("127.0.0.1", port), H).serve_forever()
""")


@pytest.fixture
def pc(tmp_path, monkeypatch):
    """A PC with another card than NVIDIA's and the server installed: (models folder, the commands it was run with)."""
    fake = tmp_path / "fake.py"
    fake.write_text(FAKE, encoding="utf-8")
    folder = tmp_path / "whispercpp"
    folder.mkdir()
    (folder / whispercpp.SERVER_NAME).write_bytes(b"")
    models = tmp_path / "models"
    models.mkdir()
    for name in ("base.en", "medium.en"):
        (models / whispercpp.model_file(name)).write_bytes(b"x")
    started = []
    real = subprocess.Popen

    def popen(args, **kwargs):
        started.append(args)
        return real([sys.executable, str(fake), *args[1:]], **kwargs)

    monkeypatch.setattr(whispercpp.subprocess, "Popen", popen)
    monkeypatch.setattr(whispercpp, "default_dir", lambda _: folder)
    monkeypatch.setattr(whisper, "cuda_available", lambda: False)
    monkeypatch.setattr(whisper, "_VULKAN_FAILED", "")
    monkeypatch.delenv(whisper.BACKEND_ENV, raising=False)
    monkeypatch.delenv("FAKE_FAIL", raising=False)
    yield models, started
    whispercpp.stop_all()


def transcriber(models, **kw):
    kw.setdefault("model", "medium.en")
    return whisper.WhisperTranscriber(kw.pop("model"), models_dir=models, allow_download=False, **kw)


def test_the_compressed_file_each_model_has():
    assert whispercpp.model_file("medium.en") == "ggml-medium.en-q5_0.bin"
    assert whispercpp.model_file("large-v3") == "ggml-large-v3-q5_0.bin"
    assert whispercpp.model_file("small.en") == "ggml-small.en-q5_1.bin"
    assert whispercpp.model_file("base") == "ggml-base-q5_1.bin"


def test_a_call_is_heard_by_the_server_with_the_model_asked_for(pc):
    models, started = pc
    t = transcriber(models)
    result = t.transcribe(AUDIO, prompt="This is DP69.", hotwords="DP69")
    assert result.text == "Ground, ready to taxi." and 0 < result.confidence <= 1
    assert t.choice == whisper.Choice("medium.en", "vulkan", "q5") and t.server_pid
    assert started[0][started[0].index("-m") + 1].endswith("ggml-medium.en-q5_0.bin")


def test_a_flight_restarted_uses_the_same_server(pc):
    models, started = pc
    first, again = transcriber(models), transcriber(models)
    first.load()
    again.load()
    assert len(started) == 1 and again.server_pid == first.server_pid


def test_the_cpu_asked_for_in_the_settings_stays_the_cpu(pc):
    models, _ = pc
    assert not transcriber(models, device="cpu").vulkan


def test_nvidia_with_cuda_is_as_it_was(pc, monkeypatch):
    models, _ = pc
    monkeypatch.setattr(whisper, "cuda_available", lambda: True)
    assert not transcriber(models).vulkan
    assert not transcriber(models, device="cuda").vulkan


def test_without_the_server_installed_nothing_changes(pc, monkeypatch, tmp_path):
    models, _ = pc
    monkeypatch.setattr(whispercpp, "default_dir", lambda _: tmp_path / "none")
    t = transcriber(models)
    assert not t.vulkan and t.choice.device == "cpu"


@pytest.mark.parametrize("fail", ["start", "call"])
def test_a_server_that_fails_leaves_the_call_to_the_cpu_for_the_rest_of_the_run(pc, monkeypatch, fail):
    models, _ = pc
    monkeypatch.setenv("FAKE_FAIL", fail)
    heard = whisper.SttResult("on the CPU", 0.9, 0.0, 1.0, 1.0)
    monkeypatch.setattr(whisper.WhisperTranscriber, "_transcribe", lambda self, audio, **kw: heard)
    t = transcriber(models)
    # (the CPU's own model is loaded by _transcribe, stood in for above)
    monkeypatch.setattr(whisper, "_loaded", lambda *a: object())
    (models / "faster-whisper-medium.en").mkdir()
    (models / "faster-whisper-medium.en" / "model.bin").write_bytes(b"x")
    assert t.transcribe(AUDIO) == heard
    assert not t.vulkan and t.choice.device == "cpu" and not whispercpp._SERVERS
    assert not transcriber(models).vulkan  # not tried again


def test_the_model_loads_with_the_sims_reserve_eaten_into_but_not_without_room(pc, caplog):
    models, started = pc
    little = transcriber(models, card_memory=lambda: (int(1.2 * GB), 16 * GB))
    little.load()
    assert little.server_pid and "little left there for the sim" in caplog.text
    whispercpp.stop_all()
    none = transcriber(models, model="base.en", card_memory=lambda: (int(0.2 * GB), 16 * GB))
    assert none._vulkan_room(models / whispercpp.model_file("base.en")) is False
    assert len(started) == 1


def test_the_install_unpacks_the_programs_and_nothing_else(tmp_path, monkeypatch):
    archive = tmp_path / "a.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        for name in (whispercpp.SERVER_NAME, "ggml.dll", "../evil.exe", "sub/other.dll"):
            zf.writestr(name, b"x")
    monkeypatch.setattr(components, "_download", lambda *a: archive)
    monkeypatch.setattr(components, "whispercpp_dir", lambda: tmp_path / "out")
    assert components.install_whispercpp(lambda message, fraction: None)
    assert sorted(p.name for p in (tmp_path / "out").iterdir()) == ["ggml.dll", whispercpp.SERVER_NAME]
    assert not (tmp_path / "evil.exe").exists()


def test_another_card_is_offered_whisper_on_it(monkeypatch):
    monkeypatch.setattr(components, "whispercpp_installed", lambda: False)
    parts = {c.id: c for c in components.status(platform="win32", gpu="", card="AMD Radeon RX 6950 XT")}
    assert parts["gpu"].needed and "6950" in parts["gpu"].detail and not parts["gpu"].installed
