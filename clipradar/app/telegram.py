"""Envío de clips a Telegram con un bot propio (sin servicios de terceros)."""
from __future__ import annotations

import json
import os
import threading
import urllib.error
import urllib.request
import uuid
from pathlib import Path

from . import ff
from .config import DATA_DIR

API = os.environ.get("CLIPRADAR_TELEGRAM_API", "https://api.telegram.org").rstrip("/")
CONFIG = DATA_DIR / "telegram.json"
MAX_BYTES = 49 * 1024 * 1024  # límite de Telegram para bots: 50 MB
_lock = threading.Lock()


def load() -> dict:
    try:
        d = json.loads(CONFIG.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        d = {}
    return {"token": str(d.get("token", "")).strip(), "chat_id": str(d.get("chat_id", "")).strip(),
            "auto_send": bool(d.get("auto_send", False))}


def public() -> dict:
    c = load()  # el token nunca sale del servidor
    return {"configured": bool(c["token"] and c["chat_id"]), "has_token": bool(c["token"]),
            "chat_id": c["chat_id"], "auto_send": c["auto_send"]}


def save(token: str | None, chat_id: str | None, auto_send: bool | None) -> dict:
    with _lock:
        c = load()
        if token:
            c["token"] = token.strip()
        if chat_id is not None:
            c["chat_id"] = chat_id.strip()
        if auto_send is not None:
            c["auto_send"] = bool(auto_send)
        tmp = CONFIG.with_suffix(".tmp")
        tmp.write_text(json.dumps(c), encoding="utf-8")
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        tmp.replace(CONFIG)
    return public()


def _multipart(fields: dict, file_field: str | None = None, path: Path | None = None) -> tuple[bytes, str]:
    boundary = uuid.uuid4().hex
    out = bytearray()
    for k, v in fields.items():
        out += f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode("utf-8")
    if file_field and path:
        out += (f'--{boundary}\r\nContent-Disposition: form-data; name="{file_field}"; filename="clip.mp4"\r\n'
                "Content-Type: video/mp4\r\n\r\n").encode("utf-8")
        out += path.read_bytes() + b"\r\n"
    out += f"--{boundary}--\r\n".encode("utf-8")
    return bytes(out), f"multipart/form-data; boundary={boundary}"


def call(token: str, method: str, fields: dict | None = None, file_field: str | None = None,
         path: Path | None = None, timeout: float = 300) -> dict:
    body, ctype = _multipart(fields or {}, file_field, path)
    req = urllib.request.Request(f"{API}/bot{token}/{method}", data=body, headers={"Content-Type": ctype})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            data = json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        try:
            data = json.loads(exc.read().decode("utf-8"))
        except Exception:
            data = {"ok": False, "description": f"HTTP {exc.code}"}
    except (urllib.error.URLError, OSError) as exc:
        raise RuntimeError(f"No se pudo conectar con Telegram: {getattr(exc, 'reason', exc)}") from None
    if not data.get("ok"):
        desc = str(data.get("description", "error desconocido"))
        hint = {"Unauthorized": " (el token del bot es incorrecto)",
                "chat not found": " (el Chat ID es incorrecto, o aún no le escribiste «hola» a tu bot)"}
        raise RuntimeError("Telegram: " + desc + next((h for k, h in hint.items() if k in desc), ""))
    return data["result"]


def _need() -> tuple[str, str]:
    c = load()
    if not c["token"]:
        raise RuntimeError("Falta el token del bot de Telegram")
    return c["token"], c["chat_id"]


def test() -> str:
    token, chat = _need()
    if not chat:
        raise RuntimeError("Falta el Chat ID")
    me = call(token, "getMe")
    call(token, "sendMessage", {"chat_id": chat, "text": "✅ ClipRadar conectado. Aquí llegarán tus clips."})
    return me.get("username", "")


def detect_chat() -> list[dict]:
    """Chats que le han escrito al bot (para descubrir el Chat ID sin buscarlo a mano)."""
    token, _ = _need()
    seen: dict[str, dict] = {}
    for u in call(token, "getUpdates", {"limit": 50}):
        m = u.get("message") or u.get("channel_post") or u.get("my_chat_member") or {}
        ch = m.get("chat") or {}
        if ch.get("id") is not None:
            seen[str(ch["id"])] = {"id": str(ch["id"]), "name": ch.get("title") or ch.get("first_name") or ch.get("username") or ""}
    return list(seen.values())


def send_video(path: Path, caption: str) -> None:
    token, chat = _need()
    if not chat:
        raise RuntimeError("Falta el Chat ID")
    size = path.stat().st_size
    if size > MAX_BYTES:
        raise RuntimeError(f"El clip pesa {size // 1048576} MB y Telegram solo acepta 50 MB a los bots")
    info = ff.probe(path)
    fields = {"chat_id": chat, "caption": caption[:1000], "supports_streaming": "true"}
    if info.get("width"):
        fields.update(width=info["width"], height=info["height"], duration=int(info["duration"]))
    call(token, "sendVideo", fields, "video", path)


def caption_for(clip: dict) -> str:
    return f"{clip.get('emoji', '')} {clip.get('title', '')}".strip()
