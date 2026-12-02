"""Paths for a checkout and its per-user application data."""
import json
import os
from pathlib import Path
import re
import shutil
import sys
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parent
MODEL_REPO = "pfnet/plamo-3-translate-2b-MLX-4bit"
MODEL_REVISION = "b715145bec63f0dfe877699adbef182439b2047a"
MODEL_NAME = MODEL_REPO.rsplit("/", 1)[1]
LEGACY_LIBRARY = ROOT / ".papers"
LEGACY_MODEL = ROOT / ".models" / MODEL_NAME


def data_dir():
    if override := os.environ.get("PAPER_VIEWER_DATA_DIR"):
        return Path(override).expanduser().resolve()
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "PaperViewer"
    if sys.platform == "win32":
        local = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
        return local / "PaperViewer"
    base = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share")
    return base / "paper-viewer"


DATA_DIR = data_dir()
LIBRARY = DATA_DIR / "papers"
MODEL_DIR = DATA_DIR / "models" / MODEL_NAME


def model_ready(path):
    index = path / "model.safetensors.index.json"
    try:
        shards = set(json.loads(index.read_text(encoding="utf-8"))["weight_map"].values())
        return (bool(shards)
                and all((path / name).is_file() for name in shards)
                and all((path / name).is_file() for name in ("config.json", "tokenizer_config.json", "tokenizer.jsonl")))
    except (OSError, ValueError, KeyError, TypeError):
        return False


def model_path():
    if model_ready(MODEL_DIR):
        return MODEL_DIR
    return LEGACY_MODEL if model_ready(LEGACY_MODEL) else MODEL_DIR


def prepare_library(library=LIBRARY, legacy=None):
    """Import direct paper records once, publishing the complete copy atomically."""
    if library.is_dir():
        return
    library.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if legacy is None and not os.environ.get("PAPER_VIEWER_DATA_DIR"):
        legacy = LEGACY_LIBRARY
    if legacy is None or not legacy.is_dir():
        library.mkdir(mode=0o700, exist_ok=True)
        return
    with TemporaryDirectory(prefix=".import-", dir=library.parent) as temp:
        staging = Path(temp) / "papers"
        staging.mkdir(mode=0o700)
        for paper in legacy.iterdir():
            state_path = paper / "state.json"
            if not re.fullmatch(r"[a-f0-9]{64}", paper.name) or not state_path.is_file():
                continue
            target = staging / paper.name
            shutil.copytree(paper, target, ignore=shutil.ignore_patterns("*.tmp", ".DS_Store"))
            state = json.loads(state_path.read_text(encoding="utf-8"))
            if "addedAt" not in state:
                original = paper / "original.pdf"
                stat = (original if original.is_file() else state_path).stat()
                state["addedAt"] = getattr(stat, "st_birthtime", stat.st_mtime) * 1000
                (target / "state.json").write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
        staging.rename(library)


if __name__ == "__main__":
    commands = {"model-ready": lambda: sys.exit(0 if model_ready(model_path()) else 1),
                "model-dir": lambda: print(MODEL_DIR),
                "model-repo": lambda: print(MODEL_REPO),
                "model-revision": lambda: print(MODEL_REVISION)}
    commands[sys.argv[1]]()
