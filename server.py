"""Loopback-only PDF translation library."""
import hashlib
import json
import os
import re
import shutil
import sys
import webbrowser
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from time import time
from threading import Lock
from unicodedata import normalize
from urllib.parse import parse_qs, unquote, urlsplit

import pymupdf

from app_paths import LIBRARY, ROOT, model_path, model_ready, prepare_library
from pdf_layout import boundary_regions, compose_page, extract_layout, needs_translation_retry, region_key
from tools.build_alignment import build_alignment

HOST = "127.0.0.1"
PORT = 8790
ORIGIN = f"http://{HOST}:{PORT}"
LAYOUT_VERSION = 6
JOBS = ThreadPoolExecutor(max_workers=1)
LOCK = Lock()
GLOSSARY = {
    "depth pruning": "深さ方向の枝刈り",
    "structured pruning": "構造化枝刈り",
    "unstructured pruning": "非構造化枝刈り",
    "pruning": "枝刈り",
    "healing steps": "性能回復処理",
    "healing": "性能回復",
    "calibration dataset": "較正データセット",
    "computational overhead": "計算オーバーヘッド",
}
GLOSSARY_PATTERN = re.compile(
    r"\b(?:" + "|".join(map(re.escape, GLOSSARY)) + r")\b", re.IGNORECASE
)


@lru_cache(maxsize=1)
def load_model():
    os.environ["HF_HUB_OFFLINE"] = "1"
    from mlx_lm import load
    model = model_path()
    if not model_ready(model):
        raise RuntimeError("モデルがありません。セットアップを実行してください。")
    return load(str(model), trust_remote_code=True,
                tokenizer_config={"trust_remote_code": True})


def generate_translation(source):
    if not re.search(r"[A-Za-z]{2}", source):
        return source
    terms = dict.fromkeys(GLOSSARY_PATTERN.findall(source))
    acronyms = dict.fromkeys(re.findall(r"\b[A-Z][A-Z0-9]{1,11}\b", source))
    glossary = [{"source": term, "target": GLOSSARY[term.lower()]} for term in terms]
    glossary.extend({"source": acronym, "target": acronym} for acronym in acronyms)
    if sys.platform == "win32":
        from windows_runtime import translate as translate_windows
        response = translate_windows(source, glossary)
    else:
        response = generate_mlx_translation(source, glossary)
    return re.split(r"<\|plamo:(?:tag|bos)\|>", response, maxsplit=1)[0].strip()


def generate_mlx_translation(source, glossary):
    from mlx_lm import stream_generate

    model, tokenizer = load_model()
    prompt = tokenizer.apply_chat_template(
        [{"role": "user", "content": source}],
        source_lang="en", target_lang="ja", form="plain", glossary=glossary,
        add_generation_prompt=True, tokenize=False,
    )
    response = ""
    finish_reason = None
    for piece in stream_generate(model, tokenizer, prompt=prompt, max_tokens=1024):
        response += piece.text
        finish_reason = piece.finish_reason
    return "" if finish_reason == "length" else response


def translate(source):
    target = generate_translation(source)
    if not needs_translation_retry(source, target):
        return target
    # Retry at clause boundaries first. A shorter input can recover an empty,
    # truncated or echoed model response without saving an incomplete output.
    cuts = [match.end() for match in re.finditer(r"[,;:]\s+", source)
            if .25 * len(source) <= match.end() <= .75 * len(source)]
    if not cuts and len(source) >= 90:
        cuts = [match.end() for match in re.finditer(r"\s+(?:and|but|while|which|because|where)\s+", source, re.I)
                if .25 * len(source) <= match.end() <= .75 * len(source)]
    if not cuts and len(source) >= 160:
        cuts = [match.end() for match in re.finditer(r"\s+", source)
                if .35 * len(source) <= match.end() <= .65 * len(source)]
    if cuts:
        cut = min(cuts, key=lambda index: abs(index - len(source) / 2))
        parts = [source[:cut].strip(), source[cut:].strip()]
        translated = [generate_translation(part) for part in parts]
        if all(not needs_translation_retry(part, output) for part, output in zip(parts, translated)):
            combined = " ".join(translated)
            if not needs_translation_retry(source, combined):
                return combined
    elif source and source[-1].isalpha():
        target = generate_translation(source + ".")
        if not needs_translation_retry(source, target):
            return target
    # Preserve the entire source when recovery fails. The layout records it as untranslated.
    return source


def sentences(text):
    start = 0
    for match in re.finditer(r'[.!?](?:[”"’)]*)(?=\s|$)', text):
        if re.search(r'\b(?:Fig|Eq|Sec|Dr|Prof|al|vs|e\.g|i\.e|[A-Z])$', text[:match.start()]):
            continue
        if re.match(r"^\s*\d+\.$", text[start:match.end()]):
            continue
        yield text[start:match.end()].strip()
        start = match.end()
    if text[start:].strip():
        yield text[start:].strip()


def units(lines):
    if not re.search(r"[A-Za-z]{3}", lines):
        yield lines, True
        return
    joined = re.sub(r"(?<=[a-z])-\n(?=[a-z])", "-", lines)
    joined = re.sub(r"\s*\n\s*", " ", joined)
    for sentence in sentences(joined):
        while len(sentence) > 1600:
            cut = sentence.rfind(" ", 0, 1600)
            cut = cut if cut > 0 else 1600
            yield sentence[:cut], False
            sentence = sentence[cut:].strip()
        if sentence:
            yield sentence, False


def continuation_sources(tail, head):
    if not tail or not head or abs(tail[1] - head[1]) > .6:
        return None
    tail_key, head_key = region_key(tail[0]), region_key(head[0])
    left, right = list(units(tail_key[1])), list(units(head_key[1]))
    if not left or not right:
        return None
    first, second = left[-1][0], right[0][0]
    # Require an unfinished clause and a lowercase continuation. This avoids
    # joining a heading, running header, or a new sentence to the previous page.
    if (left[-1][1] or right[0][1] or not re.search(r"[a-zA-Z,;:–—-]$", first)
            or not re.match(r"[a-z][a-z-]*(?:\s|[,.;])", second)
            or not re.search(r'[.!?][”"’)]*$', second)):
        return None
    return tail_key, left, head_key, right


def split_continuation(text, first, second):
    ratio = len(first) / (len(first) + len(second))
    ideal = min(len(text) - 1, max(1, round(len(text) * ratio)))
    safe = []
    depth = 0
    for index, character in enumerate(text[:-1], 1):
        if character in "(（[［「『":
            depth += 1
        elif character in ")）]］」』":
            depth = max(0, depth - 1)
        pair = text[index-1:index+1]
        if depth == 0 and not (pair.isascii() and pair.isalnum()) and text[index] not in "、。，．？！)]」』）":
            safe.append(index)
    clauses = {match.end() for match in re.finditer(
        r"[、，；：。！？]|――|するために|について|によって|に対して|における|として", text)}
    preferred = [index for index in safe if index in clauses and abs(index - ideal) <= max(3, len(text) * .30)]
    index = min(preferred or safe or [ideal], key=lambda value: abs(value - ideal))
    return text[:index].rstrip(), text[index:].lstrip()


def resolve_boundary(tail, head, cache_path):
    sources = continuation_sources(tail, head)
    if not sources:
        return None
    tail_key, left, head_key, right = sources
    first, second = left[-1][0], right[0][0]
    source = normalize("NFKC", first + ("" if first.endswith("-") else " ") + second)
    cached = read_json(cache_path) if cache_path.exists() else {}
    if cached.get("source") != source or needs_translation_retry(source, cached.get("target", "")):
        cached = {"source": source, "target": translate(source)}
        write_json(cache_path, cached)
    target = cached["target"]
    if not re.search(r"[ぁ-んァ-ヶ一-龯]", target):
        return None
    before, after = split_continuation(target, first, second)
    if not before or not after:
        return None
    return ((tail_key, left, -1, (first, before)),
            (head_key, right, 0, (second, after)))


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path, content):
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(content, ensure_ascii=False), encoding="utf-8")
    temp.replace(path)


def reader_lines(page):
    matrix = page.rotation_matrix
    lines = []
    for block in page.get_text("dict", flags=pymupdf.TEXTFLAGS_DICT & ~pymupdf.TEXT_PRESERVE_IMAGES)["blocks"]:
        for line in block["lines"]:
            text = "".join(span["text"] for span in line["spans"])
            if not text.strip():
                continue
            direction = pymupdf.Point(line["dir"]) * matrix - pymupdf.Point(0, 0) * matrix
            lines.append({"text": text, "box": list(pymupdf.Rect(line["bbox"]) * matrix),
                          "dir": list(direction), "size": max(span["size"] for span in line["spans"])})
    return lines


def write_reader(folder):
    data = {"pages": [], "regions": []}
    with pymupdf.open(folder / "original.pdf") as source, pymupdf.open(folder / "japanese.pdf") as translated:
        for index, (original, japanese) in enumerate(zip(source, translated), 1):
            width, height = original.rect.width, original.rect.height
            layout = read_json(folder / f"{index}-layout.json")
            data["pages"].append({"width": width, "height": height, "en": reader_lines(original),
                                  "ja": reader_lines(japanese), "skipped": layout["skipped"],
                                  "hasText": layout["text"]})
            for number, region in enumerate(layout["regions"]):
                x, y, w, h = region["box"]
                box = [x * width, y * height, (x + w) * width, (y + h) * height]
                jx, jy, jw, jh = region.get("ja_box", region["box"])
                target_box = [jx * width, jy * height, (jx + jw) * width, (jy + jh) * height]
                data["regions"].append({"id": f"{index}-{number}", "page": index, "en": box, "ja": target_box})
    write_json(folder / "reader.json", {"data": data, "alignment": build_alignment(data)})


def rebuild_reader(folder):
    with LOCK:
        if not (folder / "state.json").is_file():
            return
        try:
            write_reader(folder)
        except Exception as error:
            print(f"Reader preparation failed for {folder.name}: {error}", flush=True)


def run_job(folder):
    path = folder / "state.json"
    state = read_json(path)
    try:
        state.update(status="running", error="")
        write_json(path, state)
        with pymupdf.open(folder / "original.pdf") as document:
            if not document.is_pdf or document.needs_pass:
                raise ValueError("パスワードで保護されていないPDFを追加してください。")
            if not len(document):
                raise ValueError("ページのあるPDFを選択してください。")
            state["pages"] = len(document)
            write_json(path, state)
            skipped = sum(read_json(folder / f"{n}-layout.json")["skipped"]
                          for n in range(1, state["done"] + 1))
            start = state["done"]

            @lru_cache(maxsize=3)
            def page_layout(index):
                page = document[index]
                layout = extract_layout(page)
                return layout, boundary_regions(page, layout)

            @lru_cache(maxsize=2)
            def boundary(index):
                if index < 0 or index + 1 >= len(document):
                    return None
                return resolve_boundary(page_layout(index)[1][1], page_layout(index + 1)[1][0],
                                        folder / f"{index + 1}-continuation.json")

            for index in range(start, len(document)):
                continuations = {}
                for edge, side in ((boundary(index - 1), 1), (boundary(index), 0)):
                    if edge:
                        key, requests, position, replacement = edge[side]
                        continuations.setdefault(key, requests.copy())[position] = replacement
                number = index + 1
                legacy = folder / f"{number}.json"
                cached = {item["en"]: item["ja"] for item in read_json(legacy)} if legacy.exists() else {}

                def resolve(source, verbatim):
                    if source not in cached or (not verbatim and needs_translation_retry(source, cached[source])):
                        cached[source] = source if verbatim else translate(source)
                        write_json(legacy, [{"en": en, "ja": ja} for en, ja in cached.items()])
                    return {"en": source, "ja": cached[source]}

                with pymupdf.open() as translated:
                    translated.insert_pdf(document, from_page=index, to_page=index)
                    layout = compose_page(translated[0], resolve, units,
                                          layout=page_layout(index)[0], continuations=continuations)
                    temp = folder / f"{number}-ja.tmp"
                    translated.save(temp, garbage=4, deflate=True)
                    temp.replace(folder / f"{number}-ja.pdf")
                write_json(folder / f"{number}-layout.json", layout)
                skipped += layout["skipped"]
                state["done"] = number
                write_json(path, state)
            with pymupdf.open() as translated:
                for index in range(len(document)):
                    with pymupdf.open(folder / f"{index + 1}-ja.pdf") as page_pdf:
                        translated.insert_pdf(page_pdf)
                translated.set_metadata(document.metadata)
                translated.set_toc(document.get_toc())
                temp = folder / "japanese.tmp"
                translated.save(temp, garbage=4, deflate=True)
                temp.replace(folder / "japanese.pdf")
        write_reader(folder)
        state.update(status="complete", skipped=skipped)
    except Exception as error:
        state.update(status="failed", error=str(error))
    write_json(path, state)


def normalized_label(value):
    return " ".join(normalize("NFKC", value).casefold().split())


@lru_cache(maxsize=512)
def paper_metadata(pdf):
    try:
        with pymupdf.open(pdf) as document:
            metadata = document.metadata or {}
    except (OSError, RuntimeError, ValueError):
        return ()
    title = normalized_label(metadata.get("title") or "")
    author = normalized_label(metadata.get("author") or "")
    return (title, author) if title and author else ()


def paper_identity(folder, paper):
    filename = normalized_label(paper["name"]).removesuffix(".pdf").strip()
    return paper_metadata(folder / "original.pdf") or (filename,)


def delete_paper(key):
    with LOCK:
        folder = LIBRARY / key
        state_path = folder / "state.json"
        if folder.is_symlink() or not state_path.is_file():
            return []
        identity = paper_identity(folder, read_json(state_path))
        records = []
        for path in LIBRARY.glob("*/state.json"):
            candidate = path.parent
            if candidate.is_symlink() or not re.fullmatch(r"[a-f0-9]{64}", candidate.name):
                continue
            paper = read_json(path)
            if paper_identity(candidate, paper) == identity:
                records.append((candidate, paper))
        if any(paper["status"] in {"queued", "running"} for _, paper in records):
            raise RuntimeError("翻訳中または待機中の論文は、処理が終わってから削除してください。")

        for candidate, _ in records:
            shutil.rmtree(candidate)
        paper_metadata.cache_clear()
        search_body.cache_clear()
        body_matches.cache_clear()
        return [candidate.name for candidate, _ in records]


def list_papers():
    papers = {}
    for item in LIBRARY.glob("*/state.json"):
        paper = read_json(item)
        filename = normalized_label(paper["name"]).removesuffix(".pdf").strip()
        if filename in {"replaceme-accuracy-sample", "replaceme-verified-sample"}:
            continue
        identity = paper_identity(item.parent, paper)
        if "addedAt" not in paper:
            original = item.parent / "original.pdf"
            stat = (original if original.is_file() else item).stat()
            paper["addedAt"] = getattr(stat, "st_birthtime", stat.st_mtime) * 1000
        paper["readerReady"] = paper["status"] == "complete" and (item.parent / "reader.json").is_file()
        priority = (paper["readerReady"], paper["status"] == "complete",
                    paper["pages"] if paper["readerReady"] else paper["done"],
                    paper["status"] in {"running", "queued"}, paper["id"])
        if identity not in papers or priority > papers[identity][0]:
            papers[identity] = (priority, paper)
    return sorted((paper for _, paper in papers.values()), key=lambda paper: normalized_label(paper["name"]))


@lru_cache(maxsize=8)
def search_body(path, revision):
    pages = read_json(path)["data"]["pages"]
    # Separate languages and pages so a term cannot match across those boundaries.
    sections = []
    for page in pages:
        for side in ("en", "ja"):
            text = " ".join(line["text"] for line in page[side])
            if side == "ja":
                text = re.sub(r"(?<=[ぁ-んァ-ヶ一-龯])\s+(?=[ぁ-んァ-ヶ一-龯])", "", text)
            sections.append(normalized_label(text))
    return "\n".join(sections)


@lru_cache(maxsize=512)
def body_matches(path, revision, terms):
    body = search_body(path, revision)
    return all(term in body for term in terms)


def find_papers(query):
    terms = normalized_label(query).split()
    with LOCK:
        papers = list_papers()
    if not terms:
        return papers
    matches = []
    for paper in papers:
        name = normalized_label(paper["name"])
        remaining = [term for term in terms if term not in name]
        if not remaining:
            matches.append(paper)
        elif paper["readerReady"]:
            path = LIBRARY / paper["id"] / "reader.json"
            try:
                matched = body_matches(path, path.stat().st_mtime_ns, tuple(remaining))
            except (OSError, ValueError, KeyError):
                continue
            if matched:
                matches.append(paper)
    return matches


class Handler(BaseHTTPRequestHandler):
    timeout = 30

    def send_content_headers(self, content_type, length, status):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(length))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")

    def send_bytes(self, data, content_type, status=HTTPStatus.OK):
        self.send_content_headers(content_type, len(data), status)
        self.end_headers()
        self.wfile.write(data)

    def send_json(self, content, status=HTTPStatus.OK):
        self.send_bytes(json.dumps(content, ensure_ascii=False).encode(), "application/json", status)

    def trusted_host(self):
        return self.headers.get("Host") == f"{HOST}:{PORT}"

    def send_pdf(self, file):
        with file.open("rb") as source:
            size = os.fstat(source.fileno()).st_size
            start, end = 0, size - 1
            status = HTTPStatus.OK
            requested = self.headers.get("Range", "")
            bounds = re.fullmatch(r"bytes=([0-9]{0,20})-([0-9]{0,20})", requested)
            if bounds and any(bounds.groups()):
                first, last = bounds.groups()
                if first:
                    start = int(first)
                    if last:
                        end = min(int(last), end)
                else:
                    start = max(0, size - int(last))
                if start > end:
                    self.send_content_headers("application/pdf", 0, HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE)
                    self.send_header("Content-Range", f"bytes */{size}")
                    self.end_headers()
                    return
                status = HTTPStatus.PARTIAL_CONTENT
            count = end - start + 1
            self.send_content_headers("application/pdf", count, status)
            self.send_header("Accept-Ranges", "bytes")
            if status == HTTPStatus.PARTIAL_CONTENT:
                self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            self.end_headers()
            source.seek(start)
            try:
                while count:
                    chunk = source.read(min(count, 64 * 1024))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    count -= len(chunk)
            except (BrokenPipeError, ConnectionResetError):
                # PDF.js can switch from an initial full GET to range requests.
                pass

    def do_GET(self):
        if not self.trusted_host():
            self.send_error(403)
            return
        request = urlsplit(self.path)
        path = request.path
        if path == "/api/papers":
            query = parse_qs(request.query).get("q", [""])[0]
            self.send_json(find_papers(query))
            return
        match = re.fullmatch(r"/api/papers/([a-f0-9]{64})/((?:state|reader)\.json|(?:original|japanese)\.pdf|[1-9][0-9]*(?:\.jpg|-ja\.jpg|-layout\.json))", path)
        if match:
            file = LIBRARY / match[1] / match[2]
        elif path == "/index.html" and not request.query and not (ROOT / "reader-data.js").is_file():
            self.send_response(HTTPStatus.SEE_OTHER)
            self.send_header("Location", "/")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        elif path in {"/", "/library.html", "/library.js", "/library.css", "/index.html", "/pdf-pages.mjs", "/reader-data.js", "/alignment-data.js"}:
            file = ROOT / ("library.html" if path == "/" else path[1:])
        elif re.fullmatch(
            r"/vendor/pdfjs/(?:legacy/build/pdf(?:\.worker)?\.min\.mjs|"
            r"(?:cmaps|iccs|standard_fonts|wasm)/[A-Za-z0-9_.-]+)", path
        ):
            file = ROOT / path[1:]
        elif re.fullmatch(r"/assets/(?:en|ja)-[0-9]{2}\.webp", path):
            file = ROOT / path[1:]
        else:
            self.send_error(404)
            return
        if not file.is_file():
            self.send_error(404)
            return
        if file.suffix == ".pdf":
            try:
                self.send_pdf(file)
            except FileNotFoundError:
                self.send_error(404)
            return
        content_types = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8",
                         ".css": "text/css; charset=utf-8", ".json": "application/json",
                         ".mjs": "text/javascript; charset=utf-8", ".wasm": "application/wasm",
                         ".jpg": "image/jpeg", ".webp": "image/webp"}
        try:
            data = file.read_bytes()
        except FileNotFoundError:
            self.send_error(404)
            return
        self.send_bytes(data, content_types.get(file.suffix, "application/octet-stream"))

    def do_DELETE(self):
        if not self.trusted_host() or self.headers.get("Origin") != ORIGIN:
            self.send_error(403)
            return
        match = re.fullmatch(r"/api/papers/([a-f0-9]{64})", self.path)
        if not match:
            self.send_error(404)
            return
        try:
            deleted = delete_paper(match[1])
        except RuntimeError as error:
            self.send_json({"error": str(error)}, HTTPStatus.CONFLICT)
        except (OSError, ValueError) as error:
            self.log_error("Paper deletion failed: %s", error)
            self.send_json({"error": "論文データを削除できませんでした。"}, HTTPStatus.INTERNAL_SERVER_ERROR)
        else:
            self.send_json({"deleted": deleted})

    def do_POST(self):
        if self.path != "/api/papers":
            self.send_error(404)
            return
        if not self.trusted_host() or self.headers.get("Origin") != ORIGIN:
            self.send_error(403)
            return
        if self.headers.get("Content-Type") != "application/pdf":
            self.send_json({"error": "PDFを選択してください。"}, 415)
            return
        try:
            size = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            size = 0
        if size <= 0:
            self.send_json({"error": "PDFを読み込めませんでした。"}, 400)
            return
        header_size = min(1024, size)
        header = self.rfile.read(header_size)
        if len(header) != header_size or b"%PDF-" not in header:
            self.send_json({"error": "PDFを読み込めませんでした。"}, 400)
            return
        with TemporaryDirectory(prefix=".upload-", dir=LIBRARY) as temp:
            staged = Path(temp) / "original.pdf"
            digest = hashlib.sha256(header)
            remaining = size - len(header)
            with staged.open("wb") as stream:
                stream.write(header)
                while remaining:
                    chunk = self.rfile.read(min(remaining, 1024 * 1024))
                    if not chunk:
                        self.send_json({"error": "PDFを最後まで読み込めませんでした。"}, 400)
                        return
                    stream.write(chunk)
                    digest.update(chunk)
                    remaining -= len(chunk)
            self.enqueue_pdf(staged, digest.hexdigest())

    def enqueue_pdf(self, staged, key):
        folder = LIBRARY / key
        with LOCK:
            try:
                path = folder / "state.json"
                if path.exists():
                    state = read_json(path)
                else:
                    name = Path(unquote(self.headers.get("X-PDF-Name", "論文.pdf"))).name[:200]
                    state = {"id": key, "name": name, "pages": 0, "done": 0,
                             "status": "new", "addedAt": int(time() * 1000)}
                    folder.mkdir(exist_ok=True)
                    staged.replace(folder / "original.pdf")
                if (state["status"] in {"new", "failed", "interrupted"}
                        or state["status"] == "complete" and state.get("layout") != LAYOUT_VERSION):
                    if state.get("layout") != LAYOUT_VERSION:
                        state.update(layout=LAYOUT_VERSION, done=0)
                    state.update(status="queued", error="")
                    write_json(path, state)
                    JOBS.submit(run_job, folder)
            except (ValueError, RuntimeError) as error:
                self.send_json({"error": str(error)}, 400)
                return
        self.send_json(state, 202)


if __name__ == "__main__":
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    prepare_library()
    for path in sorted(LIBRARY.glob("*/state.json"), key=lambda item: read_json(item)["pages"]):
        state = read_json(path)
        if state.get("layout") != LAYOUT_VERSION and state["status"] in {"running", "queued"}:
            state.update(status="queued", layout=LAYOUT_VERSION, done=0)
            write_json(path, state)
            JOBS.submit(run_job, path.parent)
        elif state["status"] in {"running", "queued"}:
            state.update(status="interrupted", error="同じPDFを追加すると残りのページから再開します。")
            write_json(path, state)
        elif state["status"] == "complete" and not (path.parent / "reader.json").is_file():
            JOBS.submit(rebuild_reader, path.parent)
    print(ORIGIN, flush=True)
    if "--open-browser" in sys.argv:
        webbrowser.open(ORIGIN)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        if sys.platform == "win32":
            from windows_runtime import stop
            stop()
