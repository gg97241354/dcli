"""Own the loopback-only llama.cpp process for AI admin."""

import ctypes
from ctypes import wintypes
import json
import os
from pathlib import Path
import re
from secrets import token_urlsafe
import socket
import subprocess
import sys
from tempfile import NamedTemporaryFile
from threading import Event, Lock, Thread
from time import monotonic

import requests

from .errors import DCInsideError
from .moderation_login import _dpapi
from .review_service import CollectionBusy, collection_lock

LOCAL_MODEL = "gemma4-e2b-qat"
SLOTS = 2
VRAM_RESERVE_MIB = 768
MODEL_FILE = "gemma4-e2b-it-qat.gguf"
PROJECTOR_FILE = "gemma4-e2b-it-qat.mmproj.gguf"


class ChildJob:
    """Have Windows terminate the model when the owning CLI process exits."""

    def __init__(self):
        class Limits(ctypes.Structure):
            _fields_ = [
                ("process_time", ctypes.c_int64), ("job_time", ctypes.c_int64),
                ("flags", wintypes.DWORD), ("min_working_set", ctypes.c_size_t),
                ("max_working_set", ctypes.c_size_t), ("process_limit", wintypes.DWORD),
                ("affinity", ctypes.c_size_t), ("priority", wintypes.DWORD),
                ("scheduling", wintypes.DWORD),
            ]

        class ExtendedLimits(ctypes.Structure):
            _fields_ = [
                ("basic", Limits), ("io_counters", ctypes.c_uint64 * 6),
                ("memory_limits", ctypes.c_size_t * 4),
            ]

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
        kernel.CreateJobObjectW.restype = wintypes.HANDLE
        kernel.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
        kernel.SetInformationJobObject.restype = wintypes.BOOL
        kernel.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        kernel.AssignProcessToJobObject.restype = wintypes.BOOL
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel.CloseHandle.restype = wintypes.BOOL
        self.kernel = kernel
        self.handle = kernel.CreateJobObjectW(None, None)
        if not self.handle:
            raise ctypes.WinError(ctypes.get_last_error())
        limits = ExtendedLimits()
        limits.basic.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not kernel.SetInformationJobObject(self.handle, 9, ctypes.byref(limits), ctypes.sizeof(limits)):
            error = ctypes.WinError(ctypes.get_last_error())
            self.close()
            raise error

    def attach(self, process):
        # Popen holds the Windows process handle until the Popen object is released.
        if not self.kernel.AssignProcessToJobObject(self.handle, int(process._handle)):
            raise ctypes.WinError(ctypes.get_last_error())

    def close(self):
        if self.handle:
            self.kernel.CloseHandle(self.handle)
            self.handle = None


class EmbeddedLlama:
    def __init__(self, directory=None):
        self.directory = Path(directory or os.environ.get("DCINSIDE_AI_RUNTIME") or (
            Path(sys.executable).parent / "dcinside-ai-runtime"
            if getattr(sys, "frozen", False)
            else Path(os.environ.get("LOCALAPPDATA", Path.home())) / "DCInsideCLI" / "ai-runtime"
        ))
        self.key = token_urlsafe(32)
        with socket.socket() as address:
            address.bind(("127.0.0.1", 0))
            self.port = address.getsockname()[1]
        self.api = f"http://127.0.0.1:{self.port}/v1"
        self.process = None
        self.job = None
        self.lock = Lock()
        self.stop = Event()
        self.gpu_ready = Event()
        self.full_offload = False
        self.vision_offload = False
        self.cpu_weights = False
        self.context = None

    def command(self, context):
        return [
            str(self.directory / "llama-server.exe"), "--host", "127.0.0.1", "--port", str(self.port),
            "--api-key", self.key, "--model", str(self.directory / MODEL_FILE),
            "--mmproj", str(self.directory / PROJECTOR_FILE), "--alias", LOCAL_MODEL,
            "--device", "CUDA0", "--gpu-layers", "all", "--fit", "off", "--mmproj-offload",
            "--override-tensor", r"(?:per_layer_)?token_embd\.weight=CUDA0", "--lazy-mode", "off",
            "--parallel", str(SLOTS), "--ctx-size", str(context), "--flash-attn", "on",
            "--batch-size", "1024", "--ubatch-size", "256", "--image-max-tokens", "560",
            "--reasoning", "off", "--reasoning-budget", "0", "--cache-ram", "0", "--verbosity", "4",
        ]

    def read_startup(self, stream):
        with stream:
            for line in stream:
                if self.gpu_ready.is_set():
                    continue
                match = re.search(r"offloaded (\d+)/(\d+) layers to GPU", line)
                if match and int(match[1]) == int(match[2]) > 0:
                    self.full_offload = True
                cpu = re.search(r"CPU(?:_Mapped)? model buffer size\s*=\s*([\d.]+)", line)
                if cpu and float(cpu[1]) > 0:
                    self.cpu_weights = True
                if re.search(r"(?:CLIP |mtmd_backends: )using CUDA\d+ backend", line, re.IGNORECASE):
                    self.vision_offload = True
                if self.full_offload and self.vision_offload and not self.cpu_weights:
                    self.gpu_ready.set()

    def start(self):
        if os.name != "nt":
            raise DCInsideError("내장 GPU 모델은 Windows용입니다.")
        missing = [name for name in ("llama-server.exe", MODEL_FILE, PROJECTOR_FILE)
                   if not (self.directory / name).is_file()]
        if missing:
            raise DCInsideError("내장 모델 파일을 찾을 수 없습니다. " + ", ".join(missing))
        env = {key: value for key, value in os.environ.items() if not key.upper().startswith(
            ("LLAMA_ARG_", "LLAMA_API_", "CUDA_VISIBLE_DEVICES", "GGML_CUDA_ENABLE_UNIFIED_MEMORY"))}
        subprocess_flags = subprocess.CREATE_NO_WINDOW
        try:
            query = subprocess.run(["nvidia-smi", "--id=0", "--query-gpu=memory.free",
                                    "--format=csv,noheader,nounits"], check=True, capture_output=True,
                                   timeout=5, text=True, creationflags=subprocess_flags, env=env)
            free = int(query.stdout.strip())
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            raise DCInsideError("NVIDIA GPU의 여유 VRAM을 확인할 수 없습니다.") from exc
        weights_mib = sum((self.directory / name).stat().st_size for name in (MODEL_FILE, PROJECTOR_FILE)) >> 20
        available = free - VRAM_RESERVE_MIB - weights_mib
        if available < 768:
            raise DCInsideError(f"GPU 여유 VRAM {free:,} MiB · 내장 모델을 전부 올리기에 부족합니다.")
        contexts = (8192, 4096) if available >= 1400 else (4096,)
        with requests.Session() as session:
            session.trust_env = False
            session.headers["Authorization"] = "Bearer " + self.key
            for context in contexts:
                with self.lock:
                    if self.stop.is_set():
                        return
                    self.gpu_ready.clear()
                    self.full_offload = self.vision_offload = self.cpu_weights = False
                    process = job = None
                    try:
                        job = ChildJob()
                        process = subprocess.Popen(
                            self.command(context), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.PIPE, encoding="utf-8", errors="replace",
                            creationflags=subprocess_flags, cwd=self.directory, env=env,
                        )
                        job.attach(process)
                    except OSError as exc:
                        if process is not None:
                            process.kill()
                            process.wait()
                            process.stderr.close()
                        if job is not None:
                            job.close()
                        raise DCInsideError("내장 llama.cpp를 시작하거나 Windows 종료 관리에 연결하지 못했습니다.") from exc
                    self.process = process
                    self.job = job
                reader = Thread(target=self.read_startup, args=(process.stderr,), daemon=True)
                reader.start()
                deadline = monotonic() + 90
                while not self.stop.wait(0.15) and process.poll() is None and monotonic() < deadline:
                    if self.cpu_weights:
                        break
                    if not self.gpu_ready.is_set():
                        continue
                    try:
                        response = session.get(self.api.removesuffix("/v1") + "/health", timeout=(1, 1),
                                               allow_redirects=False)
                        if response.status_code == 200 and response.json().get("status") == "ok":
                            self.context = context
                            return
                    except (ValueError, requests.RequestException):
                        continue
                self.stop_process()
                reader.join()
        if not self.stop.is_set():
            raise DCInsideError("Gemma 4 본체와 이미지 모델을 모두 GPU에 올리지 못했습니다.")

    def stop_process(self):
        with self.lock:
            try:
                if self.job is not None:
                    self.job.close()
                if self.process is not None:
                    try:
                        self.process.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        self.process.kill()
                        self.process.wait()
            finally:
                self.job = self.process = None

    def close(self):
        self.stop.set()
        self.stop_process()


class SharedLlama(EmbeddedLlama):
    """Reuse the active model within this Windows account."""

    def start(self):
        if os.name != "nt":
            return super().start()
        path = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "DCInsideCLI" / "ai-loopback.dpapi"
        deadline = monotonic() + 185
        while not self.stop.is_set():
            try:
                with collection_lock(path, "ai-runtime"):
                    if self.stop.is_set() or self.reuse(path):
                        return
                    super().start()
                    with self.lock:
                        if self.stop.is_set():
                            return
                        encrypted = _dpapi(json.dumps({"port": self.port, "key": self.key}).encode("utf-8"))
                        temporary = None
                        try:
                            with NamedTemporaryFile(dir=path.parent, delete=False) as out:
                                temporary = Path(out.name)
                                out.write(encrypted)
                            temporary.replace(path)
                        except OSError as exc:
                            raise DCInsideError("로컬 모델 공유 정보를 저장하지 못했습니다.") from exc
                        finally:
                            if temporary is not None:
                                temporary.unlink(missing_ok=True)
                    return
            except CollectionBusy:
                if monotonic() >= deadline:
                    raise DCInsideError("다른 창에서 로컬 모델을 준비하는 데 시간이 초과되었습니다.")
                self.stop.wait(0.25)

    def reuse(self, path):
        try:
            with path.open("rb") as file:
                raw = file.read(4097)
            if len(raw) > 4096:
                return False
            info = json.loads(_dpapi(raw, decrypt=True))
            port, key = info["port"], info["key"]
            if type(port) is not int or not 1024 <= port <= 65535 or not re.fullmatch(r"[A-Za-z0-9_-]{43}", key):
                return False
            api = f"http://127.0.0.1:{port}/v1"
            with requests.Session() as session:
                session.trust_env = False
                response = session.get(api + "/models", headers={"Authorization": f"Bearer {key}"},
                                       allow_redirects=False, timeout=(0.75, 1.5))
                if response.status_code != 200 or not any(
                    item.get("id") == LOCAL_MODEL for item in response.json().get("data", [])
                ):
                    return False
            self.port, self.key, self.api = port, key, api
            return True
        except (OSError, DCInsideError, ValueError, KeyError, AttributeError, TypeError, requests.RequestException):
            return False
