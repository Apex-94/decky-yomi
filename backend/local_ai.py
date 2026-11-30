"""Optional local AI utilities for capture region clustering, ONNX sense reranking, and SLM context explanation."""
from __future__ import annotations

import gc
import json
import os
from pathlib import Path, PurePosixPath
import platform
import re
import shutil
import ssl
import subprocess
import tarfile
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request

try:
    from compression import zstd as _zstd_mod
except ImportError:
    _zstd_mod = None


DEFAULT_RERANKER_REPO = "sirasagi62/ruri-v3-30m-ONNX"

_SYSTEM_CA_BUNDLES = (
    "/etc/ssl/certs/ca-certificates.crt",
    "/etc/pki/tls/certs/ca-bundle.crt",
    "/etc/ssl/cert.pem",
    "/etc/ssl/ca-bundle.pem",
    "/etc/ca-certificates/extracted/tls-ca-bundle.pem",
)


def find_ca_bundle() -> str | None:
    """Locate a readable CA certificate bundle for frozen/embedded Python runtimes."""
    env_ca = os.environ.get("SSL_CERT_FILE", "").strip()
    if env_ca and os.path.isfile(env_ca):
        return env_ca

    try:
        import certifi
        certifi_ca = certifi.where()
        if certifi_ca and os.path.isfile(certifi_ca):
            return certifi_ca
    except ImportError:
        pass

    for candidate in _SYSTEM_CA_BUNDLES:
        if os.path.isfile(candidate):
            return candidate
    return None


def build_ssl_context() -> ssl.SSLContext:
    """Create a verified SSLContext using certifi or system CA roots."""
    cafile = find_ca_bundle()
    if cafile:
        return ssl.create_default_context(cafile=cafile)
    return ssl.create_default_context()


def clamp_threads(value, default: int = 2) -> int:
    try:
        n = int(value)
    except (TypeError, ValueError):
        n = default
    cpu_max = max(1, min(4, os.cpu_count() or 4))
    return max(1, min(cpu_max, n))


def select_dialogue_region(
    text_boxes: list[dict],
    img_w: int,
    img_h: int,
) -> dict | None:
    """Cluster detected text boxes into a dialogue crop region, filtering tiny corner HUD fragments."""
    if not text_boxes or img_w <= 0 or img_h <= 0:
        return None

    valid = []
    for tb in text_boxes:
        bbox = tb.get("bbox") or []
        if len(bbox) != 4:
            continue
        x1, y1, x2, y2 = [float(v) for v in bbox]
        bw, bh = x2 - x1, y2 - y1
        if bw <= 4 or bh <= 4:
            continue
        valid.append((x1, y1, x2, y2, bw, bh, float(tb.get("conf", 1.0))))

    if not valid:
        return None

    # Discard tiny isolated corner HUD counters/prompts when substantive text boxes exist
    dialogue = [
        b for b in valid
        if not (
            b[5] < img_h * 0.022
            and b[4] < img_w * 0.14
            and (b[1] < img_h * 0.15 or b[0] > img_w * 0.82 or b[2] < img_w * 0.18)
        )
    ]
    candidates = dialogue or valid

    # Group spatially proximate lines (e.g. multi-line VN box vs distant top menu labels)
    # Cluster boxes whose vertical gap is <= 12% of screen height.
    sorted_boxes = sorted(candidates, key=lambda b: b[1])
    clusters: list[list[tuple]] = []
    for box in sorted_boxes:
        placed = False
        for cluster in clusters:
            c_y2 = max(b[3] for b in cluster)
            c_x1 = min(b[0] for b in cluster)
            c_x2 = max(b[2] for b in cluster)
            v_gap = box[1] - c_y2
            h_close = min(box[2], c_x2) + img_w * 0.18 >= max(box[0], c_x1)
            if v_gap <= img_h * 0.12 and h_close:
                cluster.append(box)
                placed = True
                break
        if not placed:
            clusters.append([box])

    def cluster_score(cluster: list[tuple]) -> tuple:
        area = sum(b[4] * b[5] for b in cluster)
        avg_y = sum((b[1] + b[3]) * 0.5 for b in cluster) / len(cluster)
        # Prefer clusters with substantial text area and bias mildly toward lower/center dialogue boxes
        in_dialogue_band = 1 if avg_y >= img_h * 0.35 else 0
        return (in_dialogue_band, area, len(cluster))

    best_cluster = max(clusters, key=cluster_score)
    x1 = min(b[0] for b in best_cluster)
    y1 = min(b[1] for b in best_cluster)
    x2 = max(b[2] for b in best_cluster)
    y2 = max(b[3] for b in best_cluster)

    pad_x = img_w * 0.02
    pad_y = img_h * 0.02
    rx = max(0.0, (x1 - pad_x) / img_w * 100.0)
    ry = max(0.0, (y1 - pad_y) / img_h * 100.0)
    rx2 = min(100.0, (x2 + pad_x) / img_w * 100.0)
    ry2 = min(100.0, (y2 + pad_y) / img_h * 100.0)

    return {
        "x": round(rx, 1),
        "y": round(ry, 1),
        "w": round(max(5.0, rx2 - rx), 1),
        "h": round(max(5.0, ry2 - ry), 1),
        "unit": "percent",
    }


def boxes_to_ocr_crops(img, text_boxes: list[dict], max_boxes: int = 12) -> list:
    """Convert detector bounding boxes into ordered, padded PIL crops for sequence OCR."""
    if not text_boxes:
        return []
    w, h = img.size
    boxes = []
    for tb in text_boxes:
        bbox = tb.get("bbox") or []
        if len(bbox) != 4:
            continue
        x1, y1, x2, y2 = [int(v) for v in bbox]
        if x2 <= x1 or y2 <= y1:
            continue
        is_vert = (y2 - y1) > (x2 - x1) * 1.15
        boxes.append((x1, y1, x2, y2, is_vert))

    if not boxes:
        return []

    # Order vertical columns right-to-left, horizontal lines top-to-bottom
    if all(b[4] for b in boxes):
        boxes.sort(key=lambda b: (-b[0], b[1]))
    else:
        boxes.sort(key=lambda b: (b[1] // 24, b[0]))

    crops = []
    for x1, y1, x2, y2, is_vert in boxes[:max_boxes]:
        pad = 6
        cx1, cy1 = max(0, x1 - pad), max(0, y1 - pad)
        cx2, cy2 = min(w, x2 + pad), min(h, y2 + pad)
        crop = img.crop((cx1, cy1, cx2, cy2))
        cw, ch = crop.size
        if not is_vert and cw > ch * 3.8:
            chunk_w = max(220, int(ch * 3.5))
            step = max(110, int(chunk_w * 0.85))
            pos = 0
            while pos < cw:
                end = min(cw, pos + chunk_w)
                crops.append(crop.crop((pos, 0, end, ch)))
                if end >= cw:
                    break
                pos += step
        else:
            crops.append(crop)
    return crops


class OnnxSenseReranker:
    """Lightweight ONNX bi-encoder reranker with margin abstention for dictionary senses."""

    def __init__(self, models_dir: str | Path, threads: int = 2):
        self.models_dir = Path(models_dir)
        self.threads = clamp_threads(threads)
        self.session = None
        self.tokenizer = None
        self.model_id = ""
        self.last_used = 0.0

    def model_dir(self, model_id: str = DEFAULT_RERANKER_REPO) -> Path:
        slug = model_id.replace("/", "__")
        return self.models_dir / "local_ai" / slug

    def find_local_files(self, model_id: str = DEFAULT_RERANKER_REPO) -> tuple[Path | None, Path | None]:
        base = self.model_dir(model_id)
        if not base.exists():
            return None, None
        tok = base / "tokenizer.json"
        if not tok.is_file():
            return None, None
        for candidate in ("model_quantized.onnx", "model_int8.onnx", "model.onnx", "onnx/model_quantized.onnx", "onnx/model.onnx"):
            path = base / candidate
            if path.is_file():
                return path, tok
        found = sorted(base.rglob("*.onnx"))
        return (found[0], tok) if found else (None, None)

    def is_downloaded(self, model_id: str = DEFAULT_RERANKER_REPO) -> bool:
        onnx_path, tok_path = self.find_local_files(model_id)
        return onnx_path is not None and tok_path is not None

    def load(self, model_id: str = DEFAULT_RERANKER_REPO, threads: int | None = None) -> bool:
        if threads is not None:
            self.threads = clamp_threads(threads)
        if self.session is not None and self.tokenizer is not None and self.model_id == model_id:
            self.last_used = time.monotonic()
            return True
        onnx_path, tok_path = self.find_local_files(model_id)
        if not onnx_path or not tok_path:
            return False

        import onnxruntime as ort
        from tokenizers import Tokenizer

        opts = ort.SessionOptions()
        opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        opts.intra_op_num_threads = self.threads
        opts.inter_op_num_threads = 1
        opts.add_session_config_entry("session.intra_op.allow_spinning", "0")
        opts.add_session_config_entry("session.inter_op.allow_spinning", "0")

        self.session = ort.InferenceSession(str(onnx_path), sess_options=opts, providers=["CPUExecutionProvider"])
        self.tokenizer = Tokenizer.from_file(str(tok_path))
        self.tokenizer.enable_padding()
        self.tokenizer.enable_truncation(max_length=192)
        self.model_id = model_id
        self.last_used = time.monotonic()
        return True

    def unload(self):
        if self.session is not None or self.tokenizer is not None:
            self.session = None
            self.tokenizer = None
            self.model_id = ""
            gc.collect()

    def encode(self, texts: list[str]) -> np.ndarray:
        if self.session is None or self.tokenizer is None:
            raise RuntimeError("ONNX sense reranker is not loaded")
        import numpy as np
        self.last_used = time.monotonic()
        encodings = self.tokenizer.encode_batch(texts)
        input_ids = np.array([e.ids for e in encodings], dtype=np.int64)
        attention_mask = np.array([e.attention_mask for e in encodings], dtype=np.int64)

        input_names = {inp.name for inp in self.session.get_inputs()}
        feed = {"input_ids": input_ids, "attention_mask": attention_mask}
        if "token_type_ids" in input_names:
            feed["token_type_ids"] = np.zeros_like(input_ids, dtype=np.int64)

        outputs = self.session.run(None, feed)
        hidden = outputs[0]
        if hidden.ndim == 2:
            emb = hidden
        else:
            mask = np.expand_dims(attention_mask, -1).astype(np.float32)
            emb = (hidden * mask).sum(axis=1) / np.clip(mask.sum(axis=1), 1e-9, None)
        norms = np.linalg.norm(emb, axis=1, keepdims=True)
        return emb / np.clip(norms, 1e-9, None)

    def rerank_entries(
        self,
        sentence: str,
        surface: str,
        entries: list[dict],
        min_margin: float = 0.03,
    ) -> tuple[list[dict], dict]:
        """Score existing verified dictionary entries and reorder only if margin exceeds min_margin."""
        if not entries or len(entries) < 2:
            return entries, {"reranked": False, "abstained": True, "reason": "single_or_empty"}

        is_ruri = "ruri" in (self.model_id or "").lower()
        q_prefix = "検索クエリ: " if is_ruri else ""
        d_prefix = "検索文書: " if is_ruri else ""

        query_text = f"{q_prefix}文脈: {sentence} | 対象語: {surface}"
        doc_texts = []
        for entry in entries:
            head = entry.get("headword") or (entry.get("kanji") or [""])[0] or (entry.get("kana") or [""])[0]
            read = entry.get("reading") or (entry.get("kana") or [""])[0]
            senses_summary = "; ".join(
                f"[{', '.join(s.get('pos', [])[:2])}] {', '.join(s.get('glosses', [])[:3])}"
                for s in (entry.get("senses") or [])[:2]
            )
            doc_texts.append(f"{d_prefix}{head} ({read}): {senses_summary}")

        vectors = self.encode([query_text, *doc_texts])
        q_vec = vectors[0]
        d_vecs = vectors[1:]
        scores = (d_vecs @ q_vec).tolist()

        ranked = sorted(range(len(entries)), key=lambda i: scores[i], reverse=True)
        top_idx = ranked[0]
        second_score = scores[ranked[1]]
        margin = float(scores[top_idx] - second_score)

        if margin < min_margin or top_idx == 0:
            return entries, {
                "reranked": False,
                "abstained": top_idx != 0,
                "margin": round(margin, 4),
                "top_score": round(float(scores[top_idx]), 4),
            }

        reordered = [entries[i] for i in ranked]
        return reordered, {
            "reranked": True,
            "abstained": False,
            "margin": round(margin, 4),
            "top_score": round(float(scores[top_idx]), 4),
        }

    def download_model(self, model_id: str = DEFAULT_RERANKER_REPO) -> dict:
        """Download ONNX reranker weights & tokenizer into models/local_ai/<slug>."""
        from huggingface_hub import hf_hub_download

        target = self.model_dir(model_id)
        target.mkdir(parents=True, exist_ok=True)
        downloaded = []
        tok_path = hf_hub_download(repo_id=model_id, filename="tokenizer.json", local_dir=str(target))
        downloaded.append(tok_path)

        last_err = None
        for candidate in ("onnx/model_quantized.onnx", "model_quantized.onnx", "model_int8.onnx", "onnx/model.onnx", "model.onnx"):
            try:
                path = hf_hub_download(repo_id=model_id, filename=candidate, local_dir=str(target))
                downloaded.append(path)
                last_err = None
                break
            except Exception as err:
                last_err = err
        if last_err is not None:
            raise RuntimeError(f"Could not download ONNX model from {model_id}: {last_err}")

        return {"downloaded": True, "model_id": model_id, "dir": str(target), "files": downloaded}


class LocalSlmExplainer:
    """On-demand contextual grammar nuance explainer using a local loopback SLM endpoint."""

    @staticmethod
    def _validate_loopback_endpoint(endpoint: str) -> str:
        parsed = urllib.parse.urlparse((endpoint or "").strip())
        if parsed.scheme not in ("http", "https") or parsed.hostname not in ("127.0.0.1", "localhost", "::1"):
            raise ValueError("Local SLM endpoint must use http(s)://127.0.0.1 or localhost")
        return endpoint.rstrip("/")

    @staticmethod
    def build_prompt(
        sentence: str,
        surface: str,
        reading: str = "",
        headword: str = "",
        glosses: list[str] | None = None,
        grammar: dict | None = None,
    ) -> str:
        facts = [
            f"Sentence: {sentence}",
            f"Target expression: {surface}" + (f" ({reading})" if reading else ""),
        ]
        if headword:
            facts.append(f"Dictionary base: {headword}")
        if glosses:
            facts.append(f"Verified meanings: {'; '.join(glosses[:3])}")
        if grammar:
            if grammar.get("summary"):
                facts.append(f"Morphology chain: {grammar['summary']}")
            if grammar.get("notes"):
                facts.append(f"Grammar facts: {' '.join(grammar['notes'])}")
            if grammar.get("ambiguity"):
                facts.append(f"Possible ambiguity: {grammar['ambiguity']}")

        facts.append(
            "Explain in 1-2 concise English sentences how the target expression functions in this specific sentence. "
            "Rely strictly on the facts above and do not invent dictionary meanings."
        )
        return "\n".join(facts)

    def explain(
        self,
        sentence: str,
        surface: str,
        reading: str = "",
        headword: str = "",
        glosses: list[str] | None = None,
        grammar: dict | None = None,
        endpoint: str = "",
        model_name: str = "",
        timeout_s: float = 12.0,
    ) -> dict:
        prompt = self.build_prompt(sentence, surface, reading, headword, glosses, grammar)
        endpoint = (endpoint or "").strip()
        if not endpoint:
            fallback = " ".join((grammar or {}).get("notes") or []) or (grammar or {}).get("ambiguity", "")
            return {
                "explained": bool(fallback),
                "text": fallback or "Configure a local loopback SLM endpoint in Settings for AI nuance explanations.",
                "source": "deterministic",
            }

        base = self._validate_loopback_endpoint(endpoint)
        is_ollama = base.endswith(":11434") or "/api/generate" in base
        url = base if ("/v1/" in base or "/api/" in base) else (
            f"{base}/api/generate" if is_ollama else f"{base}/v1/chat/completions"
        )

        if "/api/generate" in url:
            body = {
                "model": model_name or "qwen3:0.6b",
                "prompt": f"/no_think\n{prompt}",
                "think": False,
                "stream": False,
                "options": {"temperature": 0.1, "num_predict": 140},
            }
        else:
            body = {
                "model": model_name or "local-model",
                "messages": [
                    {"role": "system", "content": "/no_think You are a concise Japanese grammar assistant."},
                    {"role": "user", "content": prompt},
                ],
                "temperature": 0.1,
                "max_tokens": 140,
            }

        req = urllib.request.Request(
            url,
            data=json.dumps(body).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            urlopen_kwargs: dict = {"timeout": timeout_s}
            if url.startswith("https://"):
                urlopen_kwargs["context"] = build_ssl_context()
            with urllib.request.urlopen(req, **urlopen_kwargs) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            if "response" in data:
                text = (data.get("response") or "").strip()
            else:
                text = (
                    ((data.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
                ).strip()
            text = re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL).strip()
            if not text:
                raise ValueError("Empty response from local SLM")
            return {"explained": True, "text": text, "source": "slm"}
        except (urllib.error.URLError, TimeoutError, ValueError, OSError) as err:
            fallback = " ".join((grammar or {}).get("notes") or [])
            return {
                "explained": False,
                "text": fallback or "",
                "source": "deterministic",
                "error": f"Local SLM unavailable: {err}",
            }


def _open_tar_zst(archive_path: Path):
    """Open a .tar.zst archive using Python 3.14 stdlib zstd or external zstd fallback."""
    if _zstd_mod is not None:
        raw_fh = _zstd_mod.open(archive_path, "rb")
        return raw_fh, None, tarfile.open(fileobj=raw_fh, mode="r|")
    zstd_bin = shutil.which("zstd") or "/home/linuxbrew/.linuxbrew/bin/zstd"
    if not Path(zstd_bin).is_file():
        raise RuntimeError("Neither Python 3.14 compression.zstd nor zstd binary is available")
    proc = subprocess.Popen([zstd_bin, "-dc", str(archive_path)], stdout=subprocess.PIPE)
    return proc.stdout, proc, tarfile.open(fileobj=proc.stdout, mode="r|")


def _is_skipped_gpu_path(posix_rel: str) -> bool:
    parts = PurePosixPath(posix_rel.lstrip("./")).parts
    return any(p.startswith(("cuda", "rocm", "mlx")) for p in parts)


class OllamaManager:
    """In-UI portable installer and loopback process manager for local Ollama SLM inference."""

    def __init__(self, settings_dir: str | Path, endpoint: str = "http://127.0.0.1:11434"):
        self.settings_dir = Path(settings_dir)
        self.runtime_dir = self.settings_dir / "ollama"
        self.models_dir = self.settings_dir / "ollama_models"
        self.log_path = self.settings_dir / "ollama.log"
        base = LocalSlmExplainer._validate_loopback_endpoint(endpoint or "http://127.0.0.1:11434")
        parsed = urllib.parse.urlparse(base)
        self.base_url = f"{parsed.scheme}://{parsed.netloc}"
        self.host_port = parsed.netloc
        self.process: subprocess.Popen | None = None
        self.busy_message: str = ""

    def find_binary(self) -> str | None:
        candidates = [
            self.runtime_dir / "bin" / "ollama",
            shutil.which("ollama") or "",
            "/home/linuxbrew/.linuxbrew/bin/ollama",
            str(Path.home() / ".local" / "bin" / "ollama"),
            "/usr/local/bin/ollama",
            "/usr/bin/ollama",
        ]
        for cand in candidates:
            if cand and Path(cand).is_file() and os.access(cand, os.X_OK):
                return str(cand)
        return None

    def _http_json(self, path: str, body: dict | None = None, timeout_s: float = 2.0) -> dict:
        data = json.dumps(body).encode("utf-8") if body is not None else None
        headers = {"Content-Type": "application/json"} if body is not None else {}
        req = urllib.request.Request(
            f"{self.base_url}{path}",
            data=data,
            headers=headers,
            method="POST" if body is not None else "GET",
        )
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            raw = resp.read().decode("utf-8")
        return json.loads(raw) if raw else {}

    def is_running(self) -> bool:
        try:
            self._http_json("/api/tags", timeout_s=0.8)
            return True
        except (urllib.error.URLError, TimeoutError, OSError, ValueError):
            return False

    def status(self) -> dict:
        binary = self.find_binary()
        installed_models: list[str] = []
        loaded_models: list[str] = []
        running = False
        try:
            tags = self._http_json("/api/tags", timeout_s=0.8)
            running = True
            installed_models = [m["name"] for m in (tags.get("models") or []) if m.get("name")]
        except (urllib.error.URLError, TimeoutError, OSError, ValueError):
            running = False

        if running:
            try:
                ps = self._http_json("/api/ps", timeout_s=0.8)
                loaded_models = [m["name"] for m in (ps.get("models") or []) if m.get("name")]
            except (urllib.error.URLError, TimeoutError, OSError, ValueError):
                loaded_models = []

        managed = self.process is not None and self.process.poll() is None
        return {
            "installed": binary is not None,
            "binary_path": binary or "",
            "running": running,
            "managed": managed,
            "installed_models": installed_models,
            "loaded_models": loaded_models,
            "busy_message": self.busy_message,
            "endpoint": f"{self.base_url}/api/generate",
        }

    def install_runtime(self, arch: str | None = None, download_url: str | None = None) -> dict:
        machine = (arch or platform.machine()).lower()
        if machine in ("aarch64", "arm64"):
            arch_tag = "arm64"
        elif machine in ("x86_64", "amd64"):
            arch_tag = "amd64"
        else:
            return {"installed": False, "error": f"Unsupported architecture: {machine}", **self.status()}

        url = download_url or f"https://github.com/ollama/ollama/releases/latest/download/ollama-linux-{arch_tag}.tar.zst"
        self.settings_dir.mkdir(parents=True, exist_ok=True)
        self.runtime_dir.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(prefix="ollama_", suffix=".tar.zst", dir=str(self.settings_dir))
        os.close(fd)
        tmp_archive = Path(tmp_name)
        raw_fh = None
        zstd_proc = None
        try:
            self.busy_message = f"Downloading Ollama ({arch_tag})..."
            req = urllib.request.Request(url, headers={"User-Agent": "DeckyYomi/3.0"})
            urlopen_kwargs: dict = {"timeout": 180.0}
            if urllib.parse.urlparse(url).scheme == "https":
                urlopen_kwargs["context"] = build_ssl_context()
            with urllib.request.urlopen(req, **urlopen_kwargs) as resp, open(tmp_archive, "wb") as out_f:
                shutil.copyfileobj(resp, out_f, length=1024 * 1024)

            self.busy_message = "Extracting Ollama runtime (CPU files)..."
            raw_fh, zstd_proc, tar = _open_tar_zst(tmp_archive)
            with tar:
                base_resolved = self.runtime_dir.resolve()
                for member in tar:
                    rel = member.name.lstrip("./")
                    if not rel or _is_skipped_gpu_path(rel):
                        continue
                    dest = (base_resolved / rel).resolve()
                    if base_resolved != dest and base_resolved not in dest.parents:
                        continue
                    if member.isdir():
                        dest.mkdir(parents=True, exist_ok=True)
                    elif member.issym():
                        dest.parent.mkdir(parents=True, exist_ok=True)
                        if dest.exists() or dest.is_symlink():
                            dest.unlink()
                        dest.symlink_to(member.linkname)
                    elif member.isreg():
                        dest.parent.mkdir(parents=True, exist_ok=True)
                        src = tar.extractfile(member)
                        if src is not None:
                            with src, open(dest, "wb") as dst_f:
                                shutil.copyfileobj(src, dst_f)
                        os.chmod(dest, member.mode & 0o777 or 0o644)

            bin_path = self.runtime_dir / "bin" / "ollama"
            if bin_path.exists():
                os.chmod(bin_path, 0o755)
            else:
                raise RuntimeError("Ollama archive did not contain bin/ollama")
            return {"installed": True, **self.status()}
        except Exception as err:
            return {"installed": False, "error": str(err), **self.status()}
        finally:
            self.busy_message = ""
            if raw_fh is not None:
                raw_fh.close()
            if zstd_proc is not None:
                zstd_proc.wait(timeout=5.0)
            try:
                tmp_archive.unlink(missing_ok=True)
            except OSError:
                pass

    def start(self, threads: int = 2, idle_seconds: int = 120, wait_s: float = 10.0) -> dict:
        if self.is_running():
            return {"started": True, **self.status()}

        binary = self.find_binary()
        if not binary:
            return {
                "started": False,
                "error": "Ollama binary not found. Click Install Local Ollama first.",
                **self.status(),
            }

        self.settings_dir.mkdir(parents=True, exist_ok=True)
        self.models_dir.mkdir(parents=True, exist_ok=True)
        env = os.environ.copy()
        threads_str = str(clamp_threads(threads))
        keep_alive = f"{max(10, int(idle_seconds))}s" if int(idle_seconds or 0) > 0 else "-1"
        env["OLLAMA_HOST"] = self.host_port
        env["OLLAMA_NUM_PARALLEL"] = "1"
        env["OLLAMA_MAX_LOADED_MODELS"] = "1"
        env["OLLAMA_KEEP_ALIVE"] = keep_alive
        env["OLLAMA_NUM_THREAD"] = threads_str
        env["GOMAXPROCS"] = threads_str

        portable_bin = str(self.runtime_dir / "bin" / "ollama")
        if binary == portable_bin or not (Path.home() / ".ollama" / "models").exists():
            env["OLLAMA_MODELS"] = str(self.models_dir)

        lib_dir = self.runtime_dir / "lib" / "ollama"
        if lib_dir.is_dir():
            prev_ld = env.get("LD_LIBRARY_PATH", "")
            env["LD_LIBRARY_PATH"] = f"{lib_dir}:{prev_ld}" if prev_ld else str(lib_dir)

        existing_ca = env.get("SSL_CERT_FILE", "").strip()
        if existing_ca and not os.path.isfile(existing_ca):
            env.pop("SSL_CERT_FILE", None)
        if not env.get("SSL_CERT_FILE"):
            cafile = find_ca_bundle()
            if cafile:
                env["SSL_CERT_FILE"] = cafile

        self.busy_message = "Starting local Ollama server..."
        try:
            with open(self.log_path, "ab") as log_f:
                self.process = subprocess.Popen(
                    [binary, "serve"],
                    env=env,
                    stdout=log_f,
                    stderr=subprocess.STDOUT,
                    start_new_session=True,
                )
            deadline = time.monotonic() + wait_s
            while time.monotonic() < deadline:
                if self.is_running():
                    return {"started": True, **self.status()}
                if self.process.poll() is not None:
                    return {
                        "started": False,
                        "error": f"Ollama exited immediately (rc={self.process.returncode})",
                        **self.status(),
                    }
                time.sleep(0.25)
            return {
                "started": False,
                "error": "Timed out waiting for local Ollama server on 127.0.0.1:11434",
                **self.status(),
            }
        finally:
            self.busy_message = ""

    def start_and_load_model(
        self,
        model_name: str = "qwen3:0.6b",
        threads: int = 2,
        idle_seconds: int = 120,
    ) -> dict:
        target_model = (model_name or "qwen3:0.6b").strip()
        started = self.start(threads=threads, idle_seconds=idle_seconds)
        if not started.get("started"):
            return {"success": False, **started}

        installed = started.get("installed_models") or []
        has_model = any(m == target_model or m.split(":")[0] == target_model for m in installed)
        keep_alive = f"{max(10, int(idle_seconds))}s" if int(idle_seconds or 0) > 0 else "-1"
        try:
            if not has_model:
                self.busy_message = f"Pulling {target_model}..."
                self._http_json("/api/pull", {"model": target_model, "stream": False}, timeout_s=600.0)
            self.busy_message = f"Loading {target_model} into memory..."
            self._http_json(
                "/api/generate",
                {"model": target_model, "prompt": "", "keep_alive": keep_alive},
                timeout_s=120.0,
            )
            return {"success": True, **self.status()}
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as err:
            return {"success": False, "error": str(err), **self.status()}
        finally:
            self.busy_message = ""

    def unload_model(self, model_name: str = "") -> dict:
        if not self.is_running():
            return {"unloaded": False, **self.status()}
        targets = [model_name] if model_name else list(self.status().get("loaded_models") or [])
        for name in targets:
            if not name:
                continue
            try:
                self._http_json("/api/generate", {"model": name, "prompt": "", "keep_alive": 0}, timeout_s=5.0)
            except (urllib.error.URLError, TimeoutError, OSError, ValueError):
                pass
        return {"unloaded": True, **self.status()}

    def stop(self) -> dict:
        if self.process is not None and self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=4.0)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=2.0)
            self.process = None
        elif self.is_running():
            self.unload_model()
        return {"stopped": True, **self.status()}
