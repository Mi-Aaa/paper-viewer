"""Install the Windows CPU runtime and use it for local PLaMo inference."""
import atexit
import hashlib
import json
import os
from pathlib import Path
import platform
import secrets
import shutil
import socket
import struct
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic, sleep
from urllib.error import HTTPError, URLError
from urllib.request import ProxyHandler, Request, build_opener, urlopen
from zipfile import ZipFile

from app_paths import DATA_DIR

RELEASE = "b12921"
RUNTIME_ZIP = f"llama-{RELEASE}-bin-win-cpu-x64.zip"
RUNTIME_SHA256 = "808655544475b6902463826516d6a7095e1c6f5cf10f13407dc73396006a5687"
RUNTIME_DIR = DATA_DIR / "runtime" / RELEASE
GGUF_REPO = "pfnet/plamo-3-translate-2b-GGUF"
GGUF_REVISION = "caf0267797e8a4ae418e7d8c480746be2ea6040c"
GGUF_FILE = "plamo-3-translate-2b-Q4_K_M.gguf"
GGUF_SHA256 = "1ffd9073afcc70e35ccc942428aa2b73d7aa2b9ea779bf504b775369e0276c13"
GGUF_SIZE = 1807203040
GGUF_PATH = DATA_DIR / "models" / GGUF_FILE
STOPPING = Event()
STOP = ["<|plamo:tag|>", "<|plamo:bos|>"]


def runtime_executable(directory=RUNTIME_DIR):
    for name in ("llama-server.exe", "llama-serve.exe", "llama.exe"):
        executable = next(directory.rglob(name), None)
        if executable and executable.is_file():
            return executable
    return None


def verify_sha256(path, expected):
    with path.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != expected:
            raise RuntimeError(f"SHA-256 verification failed: {path.name}")


def model_available():
    return GGUF_PATH.is_file() and GGUF_PATH.stat().st_size == GGUF_SIZE


def setup():
    if (sys.platform != "win32" or struct.calcsize("P") != 8
            or platform.machine().lower() not in {"amd64", "x86_64"}):
        raise RuntimeError("Windows setup requires 64-bit Python on an Intel/AMD Windows PC.")
    if not runtime_executable():
        print("Downloading llama.cpp CPU runtime...", flush=True)
        RUNTIME_DIR.parent.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=RUNTIME_DIR.parent) as temp:
            archive = Path(temp) / RUNTIME_ZIP
            staging = Path(temp) / "runtime"
            url = f"https://github.com/ggml-org/llama.cpp/releases/download/{RELEASE}/{RUNTIME_ZIP}"
            with urlopen(url, timeout=60) as response, archive.open("wb") as output:
                shutil.copyfileobj(response, output)
            verify_sha256(archive, RUNTIME_SHA256)
            with ZipFile(archive) as zipped:
                zipped.extractall(staging)
            if not runtime_executable(staging):
                raise RuntimeError("The llama.cpp executable was missing from the download.")
            staging.rename(RUNTIME_DIR)
    if not model_available():
        from huggingface_hub import hf_hub_download

        print("Downloading PLaMo 3 Translate 2B (about 1.8 GB)...", flush=True)
        model = Path(hf_hub_download(GGUF_REPO, GGUF_FILE, revision=GGUF_REVISION,
                                    local_dir=GGUF_PATH.parent))
        try:
            verify_sha256(model, GGUF_SHA256)
        except RuntimeError:
            model.unlink()
            raise


def pfml3_prompt(source, glossary):
    # Escape the marker prefix in PDF text so it remains input, not a new field.
    def literal(text):
        return text.replace("<|plamo:", "< |plamo:")

    prompt = "<|plamo:tag|>dataset<|plamo:msg|>translation"
    if glossary:
        prompt += "<|plamo:tag|>glossary"
        for item in glossary:
            prompt += f"<|plamo:index|>{literal(item['source'])}<|plamo:item|>{literal(item['target'])}"
    return (prompt + f"<|plamo:tag|>input<|plamo:key|>lang<|plamo:val|>en<|plamo:msg|>{literal(source)}"
            "<|plamo:tag|>output<|plamo:key|>lang<|plamo:val|>ja"
            "<|plamo:key|>form<|plamo:val|>plain<|plamo:msg|>")


class LocalTranslator:
    def __init__(self, executable, model):
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        self.url = f"http://127.0.0.1:{port}"
        self.key = secrets.token_hex(24)
        self.client = build_opener(ProxyHandler({}))
        command = [str(executable)]
        if executable.stem == "llama":
            command.append("serve")
        command += ["--model", str(model), "--host", "127.0.0.1", "--port", str(port),
                    "--api-key", self.key, "--n-gpu-layers", "0", "--ctx-size", "4096",
                    "--parallel", "1", "--no-webui"]
        self.process = subprocess.Popen(command, cwd=executable.parent, stdin=subprocess.DEVNULL,
                                        creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))
        try:
            deadline = monotonic() + 120
            while not STOPPING.is_set() and self.process.poll() is None and monotonic() < deadline:
                try:
                    self.request("/health", timeout=2)
                    break
                except (URLError, HTTPError, TimeoutError):
                    sleep(.25)
            else:
                raise RuntimeError("翻訳エンジンを起動できませんでした。ターミナルの表示を確認してください。")
        except BaseException:
            self.close()
            raise
        atexit.register(self.close)

    def request(self, path, data=None, timeout=300):
        body = json.dumps(data).encode("utf-8") if data is not None else None
        headers = {"Authorization": f"Bearer {self.key}", "Content-Type": "application/json"}
        with self.client.open(Request(self.url + path, data=body, headers=headers), timeout=timeout) as response:
            return json.load(response)

    def translate(self, source, glossary):
        result = self.request("/v1/completions", {
            "prompt": pfml3_prompt(source, glossary),
            "temperature": 0, "max_tokens": 1024, "stop": STOP,
        })
        choice = result["choices"][0]
        return "" if choice["finish_reason"] == "length" else choice["text"]

    def close(self):
        if self.process.poll() is not None:
            return
        self.process.terminate()
        try:
            self.process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait()


translator = None


def require_installation():
    executable = runtime_executable()
    if not executable or not model_available():
        raise RuntimeError("Run setup-windows.bat to install the local translation model and runtime.")
    return executable


def stop():
    STOPPING.set()
    if translator is not None:
        translator.close()


def translate(source, glossary):
    global translator
    if STOPPING.is_set():
        raise RuntimeError("翻訳エンジンを停止しました。")
    if translator is None or translator.process.poll() is not None:
        translator = LocalTranslator(require_installation(), GGUF_PATH)
    return translator.translate(source, glossary)


if __name__ == "__main__":
    if sys.argv[1:] == ["--check"]:
        require_installation()
    else:
        setup()
