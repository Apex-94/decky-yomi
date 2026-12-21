"""Optional AI utilities for capture region clustering and contextual grammar explanation."""
from __future__ import annotations

import ipaddress
import json
import os
from pathlib import Path
import re
import ssl
import urllib.error
import urllib.parse
import urllib.request

_THINK_TAG_RE = re.compile(r"<think>.*?</think>", re.DOTALL)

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


def load_secret_api_key(data_dir: str | Path) -> str:
    """Read API key from DECKY_YOMI_API_KEY env var or owner-only secrets.json."""
    env_key = os.environ.get("DECKY_YOMI_API_KEY", "").strip()
    if env_key:
        return env_key
    if not data_dir:
        return ""
    path = Path(data_dir) / "secrets.json"
    if not path.is_file():
        return ""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return str(data.get("ai_slm_api_key") or "").strip()
    except Exception:
        return ""


def save_secret_api_key(data_dir: str | Path, api_key: str) -> None:
    """Persist or clear API key in owner-only (0600) secrets.json, never in config.json."""
    if not data_dir:
        return
    base = Path(data_dir)
    base.mkdir(parents=True, exist_ok=True)
    path = base / "secrets.json"
    cleaned = (api_key or "").strip()
    if not cleaned:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass
        return
    payload = json.dumps({"ai_slm_api_key": cleaned}, indent=2) + "\n"
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(fd, payload.encode("utf-8"))
    finally:
        os.close(fd)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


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


class LocalSlmExplainer:
    """On-demand contextual grammar nuance explainer using a local or OpenAI-compatible HTTPS endpoint."""

    @staticmethod
    def _validate_endpoint(endpoint: str) -> str:
        parsed = urllib.parse.urlparse((endpoint or "").strip())
        host = (parsed.hostname or "").strip().lower()
        if parsed.scheme == "https" and host:
            return endpoint.strip().rstrip("/")
        if parsed.scheme == "http" and host:
            if host in ("127.0.0.1", "localhost", "::1") or host.endswith(".local"):
                return endpoint.strip().rstrip("/")
            try:
                ip = ipaddress.ip_address(host)
                if ip.is_loopback or ip.is_private:
                    return endpoint.strip().rstrip("/")
            except ValueError:
                pass
        raise ValueError("AI endpoint must use https:// (or http:// for localhost / private LAN)")

    @staticmethod
    def _resolve_chat_url(base: str) -> tuple[str, bool]:
        """Return (request_url, is_ollama_generate)."""
        if "/api/generate" in base:
            return base, True
        if base.endswith(":11434"):
            return f"{base}/api/generate", True
        if base.endswith("/chat/completions"):
            return base, False
        if base.endswith("/v1") or base.endswith("/openai"):
            return f"{base}/chat/completions", False
        return f"{base}/v1/chat/completions", False

    @staticmethod
    def _resolve_models_url(base: str) -> tuple[str, bool]:
        """Return (models_url, is_ollama_tags)."""
        if "/api/generate" in base:
            return base.split("/api/generate", 1)[0] + "/api/tags", True
        if base.endswith(":11434"):
            return f"{base}/api/tags", True
        if base.endswith("/chat/completions"):
            return base[: -len("/chat/completions")] + "/models", False
        if base.endswith("/v1") or base.endswith("/openai"):
            return f"{base}/models", False
        return f"{base}/v1/models", False

    def list_models(
        self,
        endpoint: str = "",
        api_key: str = "",
        timeout_s: float = 10.0,
    ) -> dict:
        """Fetch available model IDs from an OpenAI-compatible or Ollama endpoint."""
        endpoint = (endpoint or "").strip()
        if not endpoint:
            return {"ok": False, "models": [], "error": "Enter an AI Endpoint URL first."}
        try:
            base = self._validate_endpoint(endpoint)
        except ValueError as err:
            return {"ok": False, "models": [], "error": str(err)}

        url, is_ollama = self._resolve_models_url(base)
        headers = {"User-Agent": "DeckyYomi/3.0"}
        if (api_key or "").strip():
            headers["Authorization"] = f"Bearer {api_key.strip()}"

        req = urllib.request.Request(url, headers=headers, method="GET")
        try:
            urlopen_kwargs: dict = {"timeout": timeout_s}
            if url.startswith("https://"):
                urlopen_kwargs["context"] = build_ssl_context()
            with urllib.request.urlopen(req, **urlopen_kwargs) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            if is_ollama:
                models = [m["name"] for m in (data.get("models") or []) if m.get("name")]
            else:
                models = [m["id"] for m in (data.get("data") or []) if m.get("id")]
            return {"ok": True, "models": sorted(set(models))}
        except (urllib.error.URLError, TimeoutError, ValueError, OSError) as err:
            return {"ok": False, "models": [], "error": f"Could not list models: {err}"}

    @staticmethod
    def build_prompt(
        sentence: str,
        surface: str,
        reading: str = "",
        headword: str = "",
        glosses: list[str] | None = None,
        grammar: dict | None = None,
        history: list[str] | None = None,
        mode: str = "word",
    ) -> str:
        facts = []
        if history:
            facts.append("Previous dialogue:\n" + "\n".join(f"- {line}" for line in history[-4:]))
        facts.append(f"Current sentence: {sentence}")

        if mode == "sentence":
            facts.append(
                "Provide a detailed, structured English breakdown of the entire current sentence from start to end using these sections:\n"
                "1. Meaning: natural translation in context of the previous dialogue.\n"
                "2. Breakdown: bullet list covering every word, particle, conjugation, and clause in order from the beginning to the end of the sentence, explaining how each connects.\n"
                "3. Nuance: speaker tone, register/politeness, and any implied subject or context.\n"
                "Do not skip words or stop before the end of the sentence. Never use romaji. Always write any Japanese words in Japanese script with furigana in parentheses, e.g. 微風(そよかぜ)."
            )
            return "\n".join(facts)

        facts.append(f"Target expression: {surface}" + (f" ({reading})" if reading else ""))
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
            "Rely strictly on the facts above and do not invent dictionary meanings. "
            "Never use romaji. Always write Japanese words in Japanese script with furigana in parentheses, e.g. 微風(そよかぜ)."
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
        api_key: str = "",
        history: list[str] | None = None,
        mode: str = "word",
    ) -> dict:
        prompt = self.build_prompt(
            sentence, surface, reading, headword, glosses, grammar, history=history, mode=mode
        )
        endpoint = (endpoint or "").strip()
        if not endpoint:
            fallback = " ".join((grammar or {}).get("notes") or []) or (grammar or {}).get("ambiguity", "")
            return {
                "explained": bool(fallback),
                "text": fallback or "Configure an AI endpoint in Settings for contextual explanations.",
                "source": "deterministic",
            }

        base = self._validate_endpoint(endpoint)
        url, is_ollama = self._resolve_chat_url(base)

        if is_ollama:
            body = {
                "model": model_name or "qwen3:0.6b",
                "prompt": f"/no_think\n{prompt}",
                "think": False,
                "stream": False,
                "options": {"temperature": 0.1, "num_predict": 900 if mode == "sentence" else 180},
            }
        else:
            body = {
                "model": model_name or "gemini-2.5-flash",
                "messages": [
                    {"role": "system", "content": "You are a concise Japanese grammar assistant."},
                    {"role": "user", "content": prompt},
                ],
                "temperature": 0.1,
                "max_tokens": 900 if mode == "sentence" else 180,
            }

        headers = {
            "Content-Type": "application/json",
            "User-Agent": "DeckyYomi/3.0",
        }
        if (api_key or "").strip():
            headers["Authorization"] = f"Bearer {api_key.strip()}"

        req = urllib.request.Request(
            url,
            data=json.dumps(body).encode("utf-8"),
            headers=headers,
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
            text = _THINK_TAG_RE.sub("", text).strip()
            if not text:
                raise ValueError("Empty response from AI endpoint")
            return {"explained": True, "text": text, "source": "slm"}
        except (urllib.error.URLError, TimeoutError, ValueError, OSError) as err:
            fallback = " ".join((grammar or {}).get("notes") or [])
            return {
                "explained": False,
                "text": fallback or "",
                "source": "deterministic",
                "error": f"AI endpoint unavailable: {err}",
            }

