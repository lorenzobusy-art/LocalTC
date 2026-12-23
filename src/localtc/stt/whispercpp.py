"""Whisper on a graphics card that isn't NVIDIA's (AMD, Intel): whisper.cpp's ``whisper-server``, built with Vulkan.

faster-whisper reaches a graphics card only through CUDA, so on any other card Whisper shared the CPU with the sim. The
server is a program of its own, started on a port of this PC only and kept loaded; a call is one HTTP request. It's
installed from the app (``localtc.components``) into LocalTC's ``whispercpp`` folder, and used only when it's there.
It reads whisper.cpp's own model files (ggml), here the compressed ones, about a third of the size on the card.
"""

import atexit
import ctypes
import json
import logging
import os
import socket
import subprocess
import sys
import time
import urllib.request
import uuid
import wave
from io import BytesIO
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

SERVER_NAME = "whisper-server.exe" if sys.platform == "win32" else "whisper-server"
GGML_REPO = "ggerganov/whisper.cpp"
GGML_MODELS = ("tiny", "tiny.en", "base", "base.en", "small", "small.en", "medium", "medium.en", "large-v3",
               "large-v3-turbo")
START_TIMEOUT_S = 180.0  # a model loading onto the card (or from a slow disk) this long at most
FIRST_CALL_TIMEOUT_S = 60.0  # the card's first words, its shaders compiled
CALL_TIMEOUT_S = 20.0  # a radio call that takes longer is given up on (and heard again on the CPU)
PROMPT_CHARS = 800  # the server keeps the end of the prompt, about 200 tokens of it
KEEP_SERVERS = 2  # the radio's model and, for a copilot talked to in another language, its own
_BELOW_NORMAL = 0x00004000


def default_dir(models_dir: Path) -> Path:
    """LocalTC's ``whispercpp`` folder, beside its ``models`` folder."""
    return models_dir.parent / "whispercpp"


def find_server(folder: Path) -> Path | None:
    path = folder / SERVER_NAME
    return path if path.is_file() else None


def model_file(model: str) -> str:
    """whisper.cpp's compressed file of a model: q5_0 is published for medium and large ones, q5_1 for the others."""
    return f"ggml-{model}-{'q5_0' if model.startswith(('medium', 'large')) else 'q5_1'}.bin"


def download_model(model: str, models_dir: Path, endpoints: tuple[str, ...]) -> Path:
    """Fetch the model's file into the local folder (once); each of ``endpoints`` is tried in turn."""
    import huggingface_hub

    target = models_dir / model_file(model)
    if target.exists():
        return target
    models_dir.mkdir(parents=True, exist_ok=True)
    error: Exception | None = None
    for endpoint in endpoints:
        log.info("Downloading Whisper %s for the graphics card to %s (from %s)", model, target, endpoint)
        try:
            return Path(huggingface_hub.hf_hub_download(GGML_REPO, target.name, local_dir=str(models_dir),
                                                        endpoint=endpoint))
        except Exception as exc:  # no network, the host blocked, ...
            log.warning("Whisper %s not downloaded from %s: %s", model, endpoint, str(exc).splitlines()[0])
            error = exc
    assert error is not None
    raise error


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


_JOB: Any = None


def _end_with_the_app(proc: subprocess.Popen) -> None:
    """Windows: the server in a job that closes with this process, so an app closed by force (no ``atexit``) doesn't
    leave it running with the model on the card."""
    global _JOB
    if sys.platform != "win32":
        return
    from ctypes import wintypes

    class Basic(ctypes.Structure):
        _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                    ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                    ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                    ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD),
                    ("SchedulingClass", wintypes.DWORD)]

    class Extended(ctypes.Structure):
        _fields_ = [("BasicLimitInformation", Basic), ("IoInfo", ctypes.c_uint64 * 6),
                    ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
                    ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t)]

    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateJobObjectW.restype = ctypes.c_void_p
        kernel32.SetInformationJobObject.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
        kernel32.AssignProcessToJobObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        if _JOB is None:
            job = kernel32.CreateJobObjectW(None, None)
            info = Extended()
            info.BasicLimitInformation.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            if not job or not kernel32.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info)):
                return
            _JOB = job  # held open until this process ends
        kernel32.AssignProcessToJobObject(_JOB, int(proc._handle))  # type: ignore[attr-defined]
    except (OSError, AttributeError) as exc:  # a precaution: never in the way of hearing the pilot
        log.debug("Couldn't tie whisper-server to the app: %s", exc)


def _wav_bytes(audio, rate: int) -> bytes:
    import numpy as np

    pcm = (np.clip(np.asarray(audio, dtype=np.float32), -1.0, 1.0) * 32767).astype("<i2").tobytes()
    out = BytesIO()
    with wave.open(out, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(rate)
        wav.writeframes(pcm)
    return out.getvalue()


def _multipart(fields: dict[str, str], wav: bytes) -> tuple[bytes, str]:
    boundary = uuid.uuid4().hex
    body = bytearray()
    for name, value in fields.items():
        body += f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode()
    body += (f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="clip.wav"\r\n'
             "Content-Type: audio/wav\r\n\r\n").encode() + wav + f"\r\n--{boundary}--\r\n".encode()
    return bytes(body), f"multipart/form-data; boundary={boundary}"


class Server:
    """One ``whisper-server`` with one model."""

    def __init__(self, program: Path, model: Path, *, log_file: Path | None = None) -> None:
        self.program, self.model, self.log_file = program, model, log_file
        self.port = 0
        self._proc: subprocess.Popen | None = None
        self._answered = False

    @property
    def running(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    @property
    def pid(self) -> int:
        return self._proc.pid if self._proc is not None else 0

    def start(self, timeout_s: float = START_TIMEOUT_S) -> None:
        if self.running:
            return
        self.port = _free_port()
        # Two CPU threads: on the graphics card they only feed it, and the sim keeps its cores.
        args = [str(self.program), "-m", str(self.model), "-t", "2", "--host", "127.0.0.1", "--port", str(self.port),
                "-l", "en"]
        kwargs: dict[str, Any] = {}
        if sys.platform == "win32":
            kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW | _BELOW_NORMAL
        out: Any = subprocess.DEVNULL
        if self.log_file is not None:
            try:
                self.log_file.parent.mkdir(parents=True, exist_ok=True)
                out = open(self.log_file, "wb")  # noqa: SIM115 - handed to the server, closed here once it has it
            except OSError:
                pass
        try:
            self._proc = subprocess.Popen(args, stdout=out, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                          cwd=str(self.program.parent), **kwargs)
        finally:
            if out is not subprocess.DEVNULL:
                out.close()
        _end_with_the_app(self._proc)
        end = time.monotonic() + timeout_s
        while time.monotonic() < end:
            if self._proc.poll() is not None:
                raise RuntimeError(f"whisper-server stopped at start (code {self._proc.returncode}); see {self.log_file}")
            try:
                with socket.create_connection(("127.0.0.1", self.port), timeout=0.5):
                    return
            except OSError:
                time.sleep(0.25)
        self.stop()
        raise TimeoutError(f"whisper-server didn't answer in {timeout_s:.0f} s")

    def stop(self) -> None:
        proc, self._proc = self._proc, None
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()

    def infer(self, audio, rate: int, fields: dict[str, str]) -> dict:
        """One request; the server's JSON."""
        if not self.running:
            raise RuntimeError("whisper-server isn't running")
        body, content_type = _multipart({"response_format": "verbose_json", **fields}, _wav_bytes(audio, rate))
        request = urllib.request.Request(f"http://127.0.0.1:{self.port}/inference", data=body, method="POST",
                                         headers={"Content-Type": content_type})
        # (no proxy: a system proxy set for the web mustn't take a request to this PC)
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(request, timeout=CALL_TIMEOUT_S if self._answered else FIRST_CALL_TIMEOUT_S) as response:
            data = json.loads(response.read().decode("utf-8", errors="replace"))
        if not isinstance(data, dict) or "error" in data:
            raise RuntimeError(f"whisper-server: {data.get('error') if isinstance(data, dict) else 'no result'}")
        self._answered = True
        return data


# The servers running, by model file: a flight restarted uses the same one again rather than starting another (each
# holds its model on the card).
_SERVERS: dict[str, Server] = {}


def running(model: Path) -> Server | None:
    found = _SERVERS.get(str(model))
    return found if found is not None and found.running else None


def serve(program: Path, model: Path, *, log_file: Path | None = None) -> Server:
    """The server with this model, started if it isn't running; the oldest beyond ``KEEP_SERVERS`` stopped."""
    if (server := running(model)) is not None:
        _SERVERS[str(model)] = _SERVERS.pop(str(model))  # the newest last
        return server
    stop(model)
    while len(_SERVERS) >= KEEP_SERVERS:
        _SERVERS.pop(next(iter(_SERVERS))).stop()
    server = Server(program, model, log_file=log_file)
    server.start()
    _SERVERS[str(model)] = server
    return server


def stop(model: Path) -> None:
    if (server := _SERVERS.pop(str(model), None)) is not None:
        server.stop()


def stop_all() -> None:
    for key in list(_SERVERS):
        _SERVERS.pop(key).stop()


atexit.register(stop_all)
