"""LanChat：局域网文本与文件传输服务（FastAPI + WebSocket + mDNS）。

直接运行：
    python server.py

缓存目录固定为「启动时工作目录」下的 lanchat_cache/，与脚本所在目录无关。
"""

from __future__ import annotations

import argparse
import asyncio
import ipaddress
import json
import logging
import mimetypes
import os
import re
import socket
import sys
import uuid
from collections import defaultdict
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Literal
from urllib.parse import urlsplit

import uvicorn
from fastapi import (
    FastAPI,
    File,
    Form,
    HTTPException,
    Query,
    Request,
    UploadFile,
    WebSocket,
    WebSocketDisconnect,
)
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles

APP_NAME = "LanChat"
if getattr(sys, "frozen", False):
    # PyInstaller 打包后静态资源随包解压：单文件在 sys._MEIPASS，目录模式在 exe 同级 _internal。
    BASE_DIR = Path(getattr(sys, "_MEIPASS", Path(sys.executable).resolve().parent))
else:
    BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"

DEFAULT_HOSTNAME = "lanchat.local"
MAX_TEXT_LENGTH = 4000
MAX_NAME_LENGTH = 20
UPLOAD_CHUNK_SIZE = 1024 * 1024
MAX_WS_FRAME_BYTES = 32 * 1024

CLIENT_ID_RE = re.compile(r"^[A-Za-z0-9_-]{4,64}$")
FILE_ID_RE = re.compile(r"^[0-9a-f]{32}$")
STORED_NAME_RE = re.compile(r"^[0-9a-f]{32}(?:\.[A-Za-z0-9]{1,10})?$")
HOSTNAME_RE = re.compile(
    r"^(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+local$"
)

logger = logging.getLogger("uvicorn.error")


# ---------------------------------------------------------------------------
# 通用工具
# ---------------------------------------------------------------------------
def now_iso() -> str:
    """返回带时区的 UTC ISO-8601 时间戳，前端会转换成当地时间显示。"""
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def env_int(name: str, default: int, minimum: int = 0) -> int:
    try:
        value = int(os.getenv(name, str(default)))
    except (TypeError, ValueError):
        return default
    return max(minimum, value)


def env_optional_int(name: str) -> int | None:
    """读取可选整数环境变量；未设置、为空或非法时返回 None（表示走默认策略）。"""
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return None
    try:
        return int(raw.strip())
    except ValueError:
        return None


def env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() not in ("0", "false", "no", "off", "")


def format_size(num_bytes: int) -> str:
    value = float(num_bytes)
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024 or unit == "GB":
            return f"{int(value)} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} TB"


def format_http_url(host: str, port: int) -> str:
    """生成可直接访问的 HTTP 地址；端口为默认 80 时省略，得到单域名/单 IP 地址。"""
    return f"http://{host}" if port == 80 else f"http://{host}:{port}"


def sanitize_client_id(raw: Any) -> str:
    """客户端 ID 只允许字母、数字、下划线和连字符，不合法时重新生成。"""
    text = str(raw or "").strip()
    return text if CLIENT_ID_RE.fullmatch(text) else uuid.uuid4().hex


def clean_name(raw: Any, fallback: str = "") -> str:
    """清理设备名：去掉控制字符、压缩连续空白，并限制长度。"""
    text = re.sub(r"[\x00-\x1f\x7f]", "", str(raw or ""))
    text = re.sub(r"\s+", " ", text).strip()[:MAX_NAME_LENGTH]
    return text or fallback


def clean_filename(raw: str | None) -> str:
    """仅保留文件名本身，防止路径穿越；原始文件名不会被用于磁盘路径。"""
    name = Path((raw or "").replace("\\", "/")).name
    name = re.sub(r"[\x00-\x1f\x7f]", "", name).strip().strip(".")
    if not name:
        name = "未命名文件"
    if len(name) > 160:
        stem, suffix = os.path.splitext(name)
        suffix = suffix[:20]
        name = f"{stem[: 160 - len(suffix)]}{suffix}"
    return name


def safe_suffix(file_name: str) -> str:
    """只保留短的字母数字扩展名，用于生成安全的磁盘文件名。"""
    match = re.search(r"(\.[A-Za-z0-9]{1,10})$", file_name)
    return match.group(1).lower() if match else ""


# 常见图片/视频/音频扩展名 → MIME；Windows 注册表缺失时也能返回正确类型（保证浏览器可预览）。
EXTRA_MIME_TYPES: dict[str, str] = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".jfif": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".bmp": "image/bmp",
    ".svg": "image/svg+xml",
    ".avif": "image/avif",
    ".heic": "image/heic",
    ".heif": "image/heif",
    ".ico": "image/x-icon",
    ".mp4": "video/mp4",
    ".m4v": "video/mp4",
    ".mov": "video/quicktime",
    ".webm": "video/webm",
    ".ogv": "video/ogg",
    ".mkv": "video/x-matroska",
    ".avi": "video/x-msvideo",
    ".flv": "video/x-flv",
    ".3gp": "video/3gpp",
    ".ts": "video/mp2t",
    ".mp3": "audio/mpeg",
    ".wav": "audio/wav",
    ".ogg": "audio/ogg",
    ".oga": "audio/ogg",
    ".m4a": "audio/mp4",
    ".aac": "audio/aac",
    ".flac": "audio/flac",
    ".opus": "audio/opus",
    ".weba": "audio/webm",
    ".amr": "audio/amr",
    ".mid": "audio/midi",
    ".midi": "audio/midi",
}


def guess_mime(file_name: str) -> str:
    suffix = Path(file_name).suffix.lower()
    if suffix in EXTRA_MIME_TYPES:
        return EXTRA_MIME_TYPES[suffix]
    guessed, _ = mimetypes.guess_type(file_name)
    return guessed or "application/octet-stream"


def resolve_mime(file_name: str, provided: str | None) -> str:
    """优先采用上传声明中具体的 MIME；为空或 octet-stream 时按扩展名推断。"""
    declared = (provided or "").split(";")[0].strip().lower()
    if declared and declared not in ("application/octet-stream", "binary/octet-stream"):
        return declared
    return guess_mime(file_name)


def normalize_hostname(raw: str | None) -> str:
    """规范化 mDNS 域名，强制以 .local 结尾；不合法时回退到 lanchat.local。"""
    candidate = (raw or "").strip().lower()
    if "://" in candidate:
        candidate = (urlsplit(candidate).hostname or "").lower()
    candidate = candidate.rstrip(".")
    if not candidate:
        return DEFAULT_HOSTNAME
    if not candidate.endswith(".local"):
        candidate = f"{candidate}.local"
    if not HOSTNAME_RE.fullmatch(candidate):
        print(
            f"[提示] 域名 {raw!r} 不合法，已回退为 {DEFAULT_HOSTNAME}",
            file=sys.stderr,
            flush=True,
        )
        return DEFAULT_HOSTNAME
    return candidate


def detect_lan_ip() -> str:
    """检测本机默认出口网卡的 IPv4 地址；不需要真正发出网络包。"""
    # UDP connect 只会查询路由表，不会发送任何数据。
    for target in ("10.255.255.255", "192.168.1.1", "8.8.8.8"):
        probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            probe.connect((target, 1))
            ip = probe.getsockname()[0]
            addr = ipaddress.IPv4Address(ip)
            if not addr.is_loopback and not addr.is_link_local and not addr.is_unspecified:
                return ip
        except (OSError, ValueError):
            pass
        finally:
            probe.close()

    # 没有默认路由时（例如仅连接了局域网），从主机名解析结果中查找。
    try:
        for item in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = item[4][0]
            addr = ipaddress.IPv4Address(ip)
            if not addr.is_loopback and not addr.is_link_local and not addr.is_unspecified:
                return ip
    except (OSError, ValueError):
        pass
    return "127.0.0.1"


def resolve_lan_ip(override: str | None) -> str:
    if override:
        try:
            return str(ipaddress.IPv4Address(override.strip()))
        except ValueError:
            print(
                f"[提示] --lan-ip / LANCHAT_LAN_IP 不是合法 IPv4 地址：{override!r}，将自动检测",
                file=sys.stderr,
                flush=True,
            )
    return detect_lan_ip()


# ---------------------------------------------------------------------------
# 扫码加入：加入地址与二维码（SVG 供页面使用，半块字符供终端使用）
# ---------------------------------------------------------------------------
def build_join_info(settings: "Settings", mdns: "MdnsAdvertiser | None") -> dict[str, Any]:
    """生成局域网设备可扫码/直接打开的地址集合。"""
    lan_available = bool(
        settings.lan_ip
        and settings.lan_ip != "0.0.0.0"
        and not settings.lan_ip.startswith("127.")
    )
    info: dict[str, Any] = {
        "lan_url": format_http_url(settings.lan_ip, settings.port),
        "domain_url": format_http_url(settings.hostname, settings.port),
        "local_url": format_http_url("localhost", settings.port),
        "lan_ip": settings.lan_ip,
        "port": settings.port,
        "hostname": settings.hostname,
        "lan_available": lan_available,
        "mdns_enabled": bool(mdns and mdns.running),
    }
    if lan_available:
        info["recommended_url"] = info["lan_url"]
    elif info["mdns_enabled"]:
        info["recommended_url"] = info["domain_url"]
    else:
        info["recommended_url"] = info["local_url"]
    return info


def _make_qr_matrix(text: str) -> list[list[bool]]:
    """用 qrcode 库生成不含静区的模块矩阵（True 表示深色模块）。"""
    import qrcode

    qr = qrcode.QRCode(
        version=None,
        error_correction=qrcode.constants.ERROR_CORRECT_M,
        box_size=1,
        border=0,
    )
    qr.add_data(text)
    qr.make(fit=True)
    return [[bool(cell) for cell in row] for row in qr.get_matrix()]


def render_qr_svg(text: str, *, box_size: int = 6, border: int = 4) -> str:
    """生成带白色静区的 SVG 二维码；按行合并连续深色模块以减小体积。"""
    matrix = _make_qr_matrix(text)
    count = len(matrix)
    total = (count + border * 2) * box_size
    segments: list[str] = []
    for y, row in enumerate(matrix):
        run_start: int | None = None
        for x, dark in enumerate([*row, False]):
            if dark and run_start is None:
                run_start = x
            elif not dark and run_start is not None:
                px = (run_start + border) * box_size
                py = (y + border) * box_size
                width = (x - run_start) * box_size
                segments.append(f"M{px} {py}h{width}v{box_size}h-{width}z")
                run_start = None
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {total} {total}" '
        f'width="{total}" height="{total}" role="img" aria-label="LanChat 扫码加入二维码">'
        f'<rect width="{total}" height="{total}" fill="#ffffff"/>'
        f'<path d="{"".join(segments)}" fill="#0b3b36"/></svg>'
    )


def _enable_windows_vt() -> None:
    """在 Windows 控制台启用 ANSI 转义序列，保证终端二维码颜色正确。"""
    if os.name != "nt":
        return
    try:
        import ctypes

        kernel32 = ctypes.windll.kernel32
        handle = kernel32.GetStdHandle(-11)  # STD_OUTPUT_HANDLE
        mode = ctypes.c_uint32()
        if kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
            kernel32.SetConsoleMode(handle, mode.value | 0x0004)  # ENABLE_VIRTUAL_TERMINAL_PROCESSING
    except Exception:
        pass


def render_qr_terminal(text: str, *, border: int = 4) -> list[str]:
    """用半块字符在终端绘制二维码：每行文本承载两行模块，深色码点 + 白色静区。"""
    matrix = _make_qr_matrix(text)
    count = len(matrix) + border * 2
    grid = [[False] * count for _ in range(count)]
    for y, row in enumerate(matrix):
        for x, dark in enumerate(row):
            if dark:
                grid[y + border][x + border] = True
    if len(grid) % 2:
        grid.append([False] * count)

    _enable_windows_vt()
    prefix = "\x1b[30;107m"  # 黑色前景 + 亮白背景
    reset = "\x1b[0m"
    lines: list[str] = []
    for y in range(0, len(grid), 2):
        top_row, bottom_row = grid[y], grid[y + 1]
        chars: list[str] = []
        for top, bottom in zip(top_row, bottom_row):
            if top and bottom:
                chars.append("█")
            elif top:
                chars.append("▀")
            elif bottom:
                chars.append("▄")
            else:
                chars.append(" ")
        lines.append(prefix + "".join(chars) + reset)
    return lines


# ---------------------------------------------------------------------------
# 配置
# ---------------------------------------------------------------------------
@dataclass
class Settings:
    host: str = "0.0.0.0"
    port: int = 0
    hostname: str = DEFAULT_HOSTNAME
    lan_ip: str = "127.0.0.1"
    # 关键约束：缓存必须位于 Path.cwd() 下的 lanchat_cache/，不使用脚本目录/用户目录/临时目录。
    cache_dir: Path = field(default_factory=lambda: Path.cwd() / "lanchat_cache")
    replay_limit: int = 500
    max_upload_bytes: int = field(
        default_factory=lambda: env_int("LANCHAT_MAX_UPLOAD_MB", 2048, 1) * 1024 * 1024
    )
    mdns_enabled: bool = True
    console_qr: bool = True  # 终端为 TTY 时在启动日志后打印可扫描二维码


# ---------------------------------------------------------------------------
# 本地缓存（JSONL + uploads/）
# ---------------------------------------------------------------------------
class UploadConflict(Exception):
    """上传过程中缓存被清除，本次上传的临时文件不能再落盘。"""


class ChatCache:
    """聊天记录与上传文件的本地缓存。

    - 所有写操作（追加消息、清除缓存、提交上传）都在同一把 asyncio.Lock 下串行执行。
    - 内存中的 self.messages / self.file_registry 是缓存的索引，启动时从 messages.jsonl 重建。
    - 运行期间重启不会丢历史：新连接会收到最近 replay_limit 条消息。
    """

    def __init__(self, cache_dir: Path, replay_limit: int, max_upload_bytes: int) -> None:
        self.cache_dir = Path(cache_dir)
        self.uploads_dir = self.cache_dir / "uploads"
        self.incoming_dir = self.cache_dir / ".incoming"  # 上传中的临时文件，不参与 clear(files)
        self.messages_file = self.cache_dir / "messages.jsonl"
        self.replay_limit = replay_limit
        self.max_upload_bytes = max_upload_bytes

        self.lock = asyncio.Lock()
        self.messages: list[dict[str, Any]] = []
        self.file_registry: dict[str, dict[str, str]] = {}
        self.generation = 0  # 每次清除文件缓存时递增，用于识别“上传途中缓存被清空”
        self._initialized = False

    # ---- 启动初始化与历史加载 ----
    def initialize(self) -> None:
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.uploads_dir.mkdir(parents=True, exist_ok=True)
        self.incoming_dir.mkdir(parents=True, exist_ok=True)

        # 上次异常退出遗留的半成品临时文件，可以直接清理（不影响 uploads/）。
        for entry in self.incoming_dir.iterdir():
            if entry.is_file():
                with suppress(OSError):
                    entry.unlink()

        if not self.messages_file.exists():
            self.messages_file.touch()
        elif self.messages_file.stat().st_size > 0:
            # 正常退出/断电可能留下没有换行结尾的半行；先补一个换行，
            # 避免下一次追加把新 JSON 直接拼到损坏行后面。损坏行会在加载时被跳过。
            with self.messages_file.open("rb") as fh:
                fh.seek(-1, os.SEEK_END)
                last_byte = fh.read(1)
            if last_byte != b"\n":
                with self.messages_file.open("ab") as fh:
                    fh.write(b"\n")

        self._load_messages()
        self._initialized = True

    def _load_messages(self) -> None:
        self.messages.clear()
        self.file_registry.clear()
        skipped = 0
        with self.messages_file.open("r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    record = json.loads(line)
                except json.JSONDecodeError:
                    skipped += 1
                    continue
                if not self._is_valid_record(record):
                    skipped += 1
                    continue
                self.messages.append(record)
                if record["type"] == "file":
                    self._remember_file(record)
        if skipped:
            logger.warning("messages.jsonl 中有 %d 行损坏记录已跳过", skipped)

    @staticmethod
    def _is_valid_record(record: Any) -> bool:
        if not isinstance(record, dict):
            return False
        if record.get("type") not in ("text", "file"):
            return False
        for key in ("from", "content", "timestamp"):
            if not isinstance(record.get(key), str):
                return False
        if record["type"] == "file":
            if not isinstance(record.get("file_id"), str) or not isinstance(
                record.get("stored_name"), str
            ):
                return False
        return True

    def _remember_file(self, record: dict[str, Any]) -> None:
        file_id = record.get("file_id")
        stored_name = record.get("stored_name")
        if not isinstance(file_id, str) or not FILE_ID_RE.fullmatch(file_id):
            return
        if not isinstance(stored_name, str) or not STORED_NAME_RE.fullmatch(stored_name):
            return
        self.file_registry[file_id] = {
            "stored_name": stored_name,
            "file_name": str(record.get("file_name") or record.get("content") or "下载文件"),
            "mime": str(record.get("mime") or "application/octet-stream"),
        }

    # ---- 只读快照 ----
    def history_snapshot(self) -> list[dict[str, Any]]:
        """返回最近 N 条消息的快照，用于新连接回放。"""
        if self.replay_limit <= 0:
            return []
        return list(self.messages[-self.replay_limit :])

    def public_info(self) -> dict[str, Any]:
        return {
            "dir": str(self.cache_dir),
            "messages_file": str(self.messages_file),
            "uploads_dir": str(self.uploads_dir),
            "history_enabled": True,
            "replay_limit": self.replay_limit,
            "max_upload_bytes": self.max_upload_bytes,
        }

    # ---- 写入 ----
    def _append_locked(self, message: dict[str, Any]) -> None:
        """在已持有 self.lock 的前提下追加一条 JSONL，并同步内存索引。"""
        line = json.dumps(message, ensure_ascii=False, separators=(",", ":")) + "\n"
        with self.messages_file.open("a", encoding="utf-8", newline="\n") as fh:
            fh.write(line)
            fh.flush()
        self.messages.append(message)
        if message["type"] == "file":
            self._remember_file(message)

    async def append(self, message: dict[str, Any]) -> None:
        async with self.lock:
            self._append_locked(message)

    async def commit_upload(
        self,
        *,
        expected_generation: int,
        file_id: str,
        stored_name: str,
        temp_path: Path,
        file_name: str,
        size: int,
        mime: str,
        from_id: str,
        from_name: str,
        to: str,
    ) -> dict[str, Any]:
        """把临时文件移入 uploads/ 并写入文件消息，二者在同一把锁内完成。"""
        async with self.lock:
            # 上传流式写入期间若发生过 files/all 清除，丢弃本次上传，避免“清空后冒出旧文件”。
            if self.generation != expected_generation:
                raise UploadConflict()

            final_path = self.uploads_dir / stored_name
            os.replace(temp_path, final_path)
            message: dict[str, Any] = {
                "id": uuid.uuid4().hex,
                "type": "file",
                "from": from_id,
                "from_name": from_name,
                "to": to,
                "content": file_name,
                "file_id": file_id,
                "file_name": file_name,
                "size": size,
                "mime": mime,
                "stored_name": stored_name,
                "download_url": f"/api/files/{file_id}",
                "timestamp": now_iso(),
            }
            try:
                self._append_locked(message)
            except Exception:
                # 元数据写入失败时撤销已落盘的文件，避免产生无主文件。
                with suppress(OSError):
                    final_path.unlink()
                raise
            return message

    # ---- 清除缓存 ----
    async def clear(self, scope: Literal["messages", "files", "all"]) -> tuple[int, int]:
        """按范围清除缓存，返回 (清除的消息条数, 删除的文件数)。

        只清空内容，不删除 lanchat_cache/ 目录本身，也不影响运行中的服务。
        """
        messages_removed = 0
        files_removed = 0

        async with self.lock:
            if scope in ("messages", "all"):
                messages_removed = len(self.messages)
                # 以截断方式清空 messages.jsonl，文件与目录保留。
                with self.messages_file.open("w", encoding="utf-8", newline="\n"):
                    pass
                self.messages.clear()
                self.file_registry.clear()

            if scope in ("files", "all"):
                self.generation += 1
                self.file_registry.clear()
                if self.uploads_dir.exists():
                    for entry in list(self.uploads_dir.iterdir()):
                        if not entry.is_file():
                            continue
                        try:
                            entry.unlink()
                            files_removed += 1
                        except OSError as exc:
                            # 例如 Windows 上文件正被下载占用；跳过并记录，不中断其他文件清理。
                            logger.warning("删除上传文件失败 %s: %s", entry.name, exc)

        return messages_removed, files_removed


# ---------------------------------------------------------------------------
# WebSocket 连接管理（每个连接一个发送队列，保证 init 帧顺序并避免并发发送）
# ---------------------------------------------------------------------------
@dataclass(eq=False)
class ClientConnection:
    websocket: WebSocket
    client_id: str
    name: str
    queue: asyncio.Queue[dict[str, Any] | None] = field(default_factory=asyncio.Queue)
    writer_task: asyncio.Task[None] | None = None

    def enqueue(self, payload: dict[str, Any] | None) -> None:
        self.queue.put_nowait(payload)

    async def write_loop(self) -> None:
        """独立发送协程：同一连接的帧严格按入队顺序发送，不会并发写 WebSocket。"""
        try:
            while True:
                payload = await self.queue.get()
                if payload is None:
                    break
                await self.websocket.send_json(payload)
        except asyncio.CancelledError:
            raise
        except Exception:
            # 发送失败说明连接已不可用，关闭后让读取协程退出并触发清理。
            with suppress(Exception):
                await self.websocket.close(code=1011)


class ConnectionManager:
    def __init__(
        self,
        cache: ChatCache,
        join_info_provider: Callable[[], dict[str, Any]] | None = None,
    ) -> None:
        self.cache = cache
        self._join_info_provider = join_info_provider
        self._connections: dict[WebSocket, ClientConnection] = {}
        self._by_client: dict[str, set[ClientConnection]] = defaultdict(set)

    def join_info(self) -> dict[str, Any]:
        return self._join_info_provider() if self._join_info_provider is not None else {}

    def online_users(self) -> list[dict[str, Any]]:
        users: list[dict[str, Any]] = []
        for client_id, group in self._by_client.items():
            if not group:
                continue
            conn = next(iter(group))
            users.append(
                {"id": client_id, "name": conn.name, "connections": len(group)}
            )
        users.sort(key=lambda user: (user["name"].lower(), user["id"]))
        return users

    def register(self, conn: ClientConnection) -> None:
        """注册连接并原子地入队 init（在线列表 + 历史回放 + 缓存信息）。

        本方法全程同步、没有 await，因此不会与消息广播或清除广播交错：
        init 一定是该连接收到的第一帧，历史快照与后续实时消息不会重复或丢失。
        """
        group = self._by_client[conn.client_id]
        # 同一设备多开窗口时，以最新连接带来的名称为准。
        for other in group:
            other.name = conn.name
        group.add(conn)
        self._connections[conn.websocket] = conn

        conn.enqueue(
            {
                "type": "init",
                "you": {"id": conn.client_id, "name": conn.name},
                "online": self.online_users(),
                "history": self.cache.history_snapshot(),
                "cache": self.cache.public_info(),
                "join": self.join_info(),
                "timestamp": now_iso(),
            }
        )
        self.broadcast_presence()

    def unregister(self, conn: ClientConnection) -> None:
        removed = self._connections.pop(conn.websocket, None)
        if removed is None:
            return
        group = self._by_client.get(conn.client_id)
        if group is not None:
            group.discard(conn)
            if not group:
                self._by_client.pop(conn.client_id, None)
        conn.enqueue(None)  # 唤醒发送协程退出
        self.broadcast_presence()

    def rename(self, conn: ClientConnection, new_name: str) -> None:
        # 同一设备的多个窗口共享一个名字。
        for peer in self._by_client.get(conn.client_id, set()):
            peer.name = new_name
        self.broadcast_presence()

    def send(self, conn: ClientConnection, payload: dict[str, Any]) -> None:
        conn.enqueue(payload)

    def send_error(self, conn: ClientConnection, code: str, message: str) -> None:
        conn.enqueue({"type": "error", "code": code, "message": message})

    def broadcast(self, payload: dict[str, Any]) -> None:
        for conn in list(self._connections.values()):
            conn.enqueue(payload)

    def broadcast_presence(self) -> None:
        self.broadcast({"type": "presence", "online": self.online_users()})


# ---------------------------------------------------------------------------
# mDNS 广播（python-zeroconf）
# ---------------------------------------------------------------------------
class MdnsAdvertiser:
    """把 lanchat.local 指向本机局域网 IP，并注册 _http._tcp.local. 服务记录。

    ServiceInfo 同时携带：
      - server="lanchat.local." + IPv4 addresses → 由 zeroconf 注册 A 记录
      - type_="_http._tcp.local." + port + TXT → 注册 PTR/SRV/TXT 服务记录
    本项目按 IPv4 访问，因此只广播 A 记录；若传入 IPv6 地址，zeroconf 会写入 AAAA。
    """

    def __init__(self, hostname: str, ip: str, port: int) -> None:
        self.hostname = hostname
        self.ip = ip
        self.port = port
        self.running = False
        self.error: str | None = None
        self._zeroconf: Any = None
        self._info: Any = None

    def start(self) -> bool:
        if not self.ip or self.ip.startswith("127.") or self.ip == "0.0.0.0":
            self.error = "未检测到可用的局域网 IPv4 地址"
            return False
        try:
            from zeroconf import IPVersion, ServiceInfo, Zeroconf
        except ImportError as exc:  # 缺依赖时仍可启动服务，只是没有 mDNS
            self.error = f"缺少 zeroconf 依赖：{exc}"
            return False

        try:
            zc = Zeroconf(ip_version=IPVersion.V4Only)
            self._zeroconf = zc
            info = ServiceInfo(
                type_="_http._tcp.local.",
                name="LanChat._http._tcp.local.",
                addresses=[socket.inet_aton(self.ip)],  # IPv4 → A 记录
                port=self.port,
                properties={"path": "/", "app": "lanchat"},
                server=f"{self.hostname}.",  # mDNS 主机名必须以 .local. 结尾
            )
            zc.register_service(info)
            self._info = info
            self.running = True
            self.error = None
            return True
        except Exception as exc:
            self.error = f"{type(exc).__name__}: {exc}"
            self.running = False
            self._close_quietly()
            return False

    def _close_quietly(self) -> None:
        zc, info = self._zeroconf, self._info
        self._zeroconf = None
        self._info = None
        if zc is not None:
            if info is not None:
                with suppress(Exception):
                    zc.unregister_service(info)
            with suppress(Exception):
                zc.close()

    def stop(self) -> None:
        self._close_quietly()
        self.running = False


# ---------------------------------------------------------------------------
# 启动日志
# ---------------------------------------------------------------------------
def print_banner(settings: Settings, mdns: MdnsAdvertiser | None) -> None:
    port = settings.port
    local_url = format_http_url("localhost", port)
    domain_url = format_http_url(settings.hostname, port)
    lan_ip_url = format_http_url(settings.lan_ip, port)
    cache_dir = settings.cache_dir.absolute()
    join = build_join_info(settings, mdns)

    if mdns is None:
        mdns_state = "已禁用（--no-mdns），请让其他设备使用备用访问地址"
    elif mdns.running:
        mdns_state = (
            f"已启用（{settings.hostname} -> {settings.lan_ip}；"
            f"_http._tcp.local. 端口 {port}）"
        )
    else:
        mdns_state = f"未启用（{mdns.error or '未知错误'}）"

    lines = [
        "",
        "=" * 72,
        "  LanChat 局域网聊天与文件传输服务已启动",
        "-" * 72,
        f"  本机访问地址    : {local_url}",
        f"  局域网域名地址  : {domain_url}",
        f"  本机局域网 IP   : {settings.lan_ip}",
        f"  备用访问地址    : {lan_ip_url}",
        f"  mDNS 广播       : {mdns_state}",
        "-" * 72,
        f"  缓存目录        : {cache_dir}",
        f"  消息缓存文件    : {cache_dir / 'messages.jsonl'}",
        f"  上传文件目录    : {cache_dir / 'uploads'}",
        f"  历史回放        : 已启用，新设备连接时回放最近 {settings.replay_limit} 条",
        f"  单文件上限      : {format_size(settings.max_upload_bytes)}",
        "=" * 72,
        "",
    ]
    if settings.console_qr and join["lan_available"]:
        try:
            if sys.stdout.isatty():
                qr_lines = render_qr_terminal(join["lan_url"])
                divider_index = len(lines) - 2  # 插在最后的分隔线与空行之前
                qr_block = [
                    "-" * 72,
                    f"  扫码加入        : {join['lan_url']}（同一 Wi-Fi 下用手机相机扫码）",
                    *[f"  {line}" for line in qr_lines],
                ]
                lines = lines[:divider_index] + qr_block + lines[divider_index:]
        except Exception as exc:
            logger.warning("生成终端二维码失败：%s", exc)
    print("\n".join(lines), flush=True)


# ---------------------------------------------------------------------------
# FastAPI 应用
# ---------------------------------------------------------------------------
def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings()
    cache = ChatCache(
        cache_dir=settings.cache_dir,
        replay_limit=settings.replay_limit,
        max_upload_bytes=settings.max_upload_bytes,
    )
    mdns = (
        MdnsAdvertiser(settings.hostname, settings.lan_ip, settings.port)
        if settings.mdns_enabled
        else None
    )
    manager = ConnectionManager(
        cache, join_info_provider=lambda: build_join_info(settings, mdns)
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        cache.initialize()
        if mdns is not None:
            # zeroconf 注册是同步阻塞调用，放到线程中执行，避免卡住事件循环启动。
            await asyncio.to_thread(mdns.start)
        app.state.cache = cache
        app.state.manager = manager
        app.state.mdns = mdns
        print_banner(settings, mdns)
        try:
            yield
        finally:
            if mdns is not None:
                await asyncio.to_thread(mdns.stop)
            logger.info("LanChat 已停止，缓存保留在 %s", cache.cache_dir)

    app = FastAPI(
        title=APP_NAME,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
    )

    # ---- 健康检查 / 运行信息 ----
    @app.get("/api/health")
    async def health() -> dict[str, Any]:
        return {
            "ok": True,
            "app": APP_NAME,
            "hostname": settings.hostname,
            "port": settings.port,
            "lan_ip": settings.lan_ip,
            "mdns": {
                "enabled": bool(mdns and mdns.running),
                "error": mdns.error if mdns else "disabled",
            },
            "online": len(manager.online_users()),
            "cache": cache.public_info(),
            "join": build_join_info(settings, mdns),
        }

    # ---- 扫码加入：地址信息与二维码 SVG（不依赖外网/CDN） ----
    @app.get("/api/join")
    async def join_info_route() -> dict[str, Any]:
        return {"ok": True, **build_join_info(settings, mdns)}

    @app.get("/api/join/qr.svg")
    async def join_qr(target: str = Query(default="lan")) -> Response:
        if target not in ("lan", "domain"):
            raise HTTPException(status_code=400, detail="target 仅支持 lan 或 domain")
        info = build_join_info(settings, mdns)
        url = info["lan_url"] if target == "lan" else info["domain_url"]
        try:
            svg = render_qr_svg(url)
        except Exception as exc:
            logger.exception("生成二维码失败: %s", exc)
            raise HTTPException(status_code=500, detail="二维码生成失败") from exc
        return Response(
            content=svg,
            media_type="image/svg+xml",
            headers={
                "Cache-Control": "no-cache",
                "X-Content-Type-Options": "nosniff",
            },
        )

    # ---- 文件上传：流式写入缓存，提交后广播文件消息 ----
    @app.post("/api/upload")
    async def upload_file(
        file: UploadFile = File(...),
        from_id: str = Form(...),
        from_name: str = Form(""),
        to: str = Form("all"),
    ) -> dict[str, Any]:
        if to not in ("", "all"):
            raise HTTPException(status_code=400, detail="当前版本仅支持公共频道（to=all）")
        if not CLIENT_ID_RE.fullmatch(from_id or ""):
            raise HTTPException(status_code=400, detail="from_id 不合法")
        sender_name = clean_name(from_name, f"设备-{from_id[-4:].upper()}")
        file_name = clean_filename(file.filename)
        file_id = uuid.uuid4().hex
        stored_name = f"{file_id}{safe_suffix(file_name)}"
        temp_path = cache.incoming_dir / f"{file_id}.part"
        expected_generation = cache.generation
        size = 0

        try:
            # Multipart 解析完成后，将 UploadFile 分块写入缓存目录下的临时文件。
            with temp_path.open("wb") as target:
                while True:
                    chunk = await file.read(UPLOAD_CHUNK_SIZE)
                    if not chunk:
                        break
                    size += len(chunk)
                    if size > cache.max_upload_bytes:
                        raise HTTPException(
                            status_code=413,
                            detail=f"文件超过单文件上限 {format_size(cache.max_upload_bytes)}",
                        )
                    target.write(chunk)

            mime = resolve_mime(file_name, file.content_type)

            try:
                message = await cache.commit_upload(
                    expected_generation=expected_generation,
                    file_id=file_id,
                    stored_name=stored_name,
                    temp_path=temp_path,
                    file_name=file_name,
                    size=size,
                    mime=mime,
                    from_id=from_id,
                    from_name=sender_name,
                    to="all",
                )
            except UploadConflict:
                raise HTTPException(
                    status_code=409, detail="缓存刚刚被清除，请重新发送该文件"
                )

            # commit 返回后立即同步广播，中间没有 await，保证与历史回放不重不漏。
            manager.broadcast({"type": "message", "message": message})
            return {"ok": True, "message": message}

        except HTTPException:
            raise
        except Exception as exc:
            logger.exception("文件上传保存失败: %s", exc)
            raise HTTPException(status_code=500, detail="文件保存失败，请稍后重试")
        finally:
            # 清理失败/中断留下的临时文件；成功后临时路径已被 os.replace 移走。
            with suppress(OSError):
                if temp_path.exists():
                    temp_path.unlink()
            with suppress(Exception):
                await file.close()

    # ---- 文件下载：默认附件；?inline=1 供页面内预览图片/视频/音频（支持 Range） ----
    @app.get("/api/files/{file_id}")
    async def download_file(file_id: str, inline: bool = Query(default=False)):
        if not FILE_ID_RE.fullmatch(file_id):
            raise HTTPException(status_code=404, detail="文件不存在或已被清除")
        info = cache.file_registry.get(file_id)
        if info is None:
            raise HTTPException(status_code=404, detail="文件不存在或已被清除")
        path = cache.uploads_dir / info["stored_name"]
        if not path.is_file():
            raise HTTPException(status_code=404, detail="文件已被清除，请让发送方重新上传")
        media_type = resolve_mime(info.get("file_name") or "", info.get("mime"))
        headers = {"X-Content-Type-Options": "nosniff"}
        if inline:
            # 同源内联展示时套一层 sandbox CSP，避免 HTML/SVG 等文件在本站上下文执行脚本。
            headers["Content-Security-Policy"] = "sandbox"
            headers["Cache-Control"] = "private, max-age=300"
        return FileResponse(
            path,
            media_type=media_type,
            filename=info["file_name"],
            content_disposition_type="inline" if inline else "attachment",
            headers=headers,
        )

    # ---- 清除缓存：支持 JSON body / query 的 scope，默认 all ----
    @app.post("/api/cache/clear")
    async def clear_cache(request: Request, scope: str | None = Query(default=None)) -> dict[str, Any]:
        body_scope: Any = None
        raw_body = await request.body()
        if raw_body:
            try:
                body = json.loads(raw_body)
            except json.JSONDecodeError:
                raise HTTPException(status_code=400, detail="请求体必须是合法 JSON")
            if not isinstance(body, dict):
                raise HTTPException(status_code=400, detail="请求体必须是 JSON 对象")
            body_scope = body.get("scope")

        chosen = body_scope if body_scope is not None else (scope or "all")
        if chosen not in ("messages", "files", "all"):
            raise HTTPException(status_code=400, detail="scope 仅支持 messages、files 或 all")

        messages_removed, files_removed = await cache.clear(chosen)
        event = {
            "type": "cache_cleared",
            "event_id": uuid.uuid4().hex,
            "scope": chosen,
            "messages_removed": messages_removed,
            "files_removed": files_removed,
            "timestamp": now_iso(),
        }
        # 与 cache.clear() 返回之间没有 await，确保在线客户端先收到广播再看到 HTTP 响应，
        # 或由同一 event_id 去重；连接在此刻之后建立时，历史快照已经是清空后的状态。
        manager.broadcast(event)

        return {
            "ok": True,
            "event_id": event["event_id"],
            "scope": chosen,
            "messages_removed": messages_removed,
            "files_removed": files_removed,
            "cache_dir": str(cache.cache_dir),
            "timestamp": event["timestamp"],
        }

    # ---- WebSocket：实时文本、设备在线状态、缓存清除通知 ----
    @app.websocket("/ws")
    async def websocket_endpoint(
        websocket: WebSocket,
        client_id: str = Query(default=""),
        name: str = Query(default=""),
    ) -> None:
        cid = sanitize_client_id(client_id)
        display_name = clean_name(name, f"设备-{cid[-4:].upper()}")

        await websocket.accept()
        conn = ClientConnection(websocket=websocket, client_id=cid, name=display_name)
        conn.writer_task = asyncio.create_task(conn.write_loop())
        manager.register(conn)

        try:
            while True:
                raw = await websocket.receive_text()
                if len(raw.encode("utf-8", errors="ignore")) > MAX_WS_FRAME_BYTES:
                    manager.send_error(conn, "frame_too_large", "消息体过大")
                    continue

                try:
                    payload = json.loads(raw)
                except json.JSONDecodeError:
                    manager.send_error(conn, "invalid_json", "消息不是合法 JSON")
                    continue
                if not isinstance(payload, dict):
                    manager.send_error(conn, "invalid_payload", "消息必须是 JSON 对象")
                    continue

                kind = payload.get("type")

                if kind == "text":
                    content = payload.get("content")
                    if not isinstance(content, str):
                        manager.send_error(conn, "invalid_text", "文本内容格式不正确")
                        continue
                    content = content.replace("\r\n", "\n").replace("\r", "\n").strip()
                    if not content:
                        manager.send_error(conn, "empty_text", "消息内容不能为空")
                        continue
                    if len(content) > MAX_TEXT_LENGTH:
                        manager.send_error(
                            conn, "text_too_long", f"消息过长，最多 {MAX_TEXT_LENGTH} 个字符"
                        )
                        continue
                    if payload.get("to", "all") not in (None, "", "all"):
                        manager.send_error(conn, "unsupported_target", "当前版本仅支持公共频道")
                        continue

                    message = {
                        "id": uuid.uuid4().hex,
                        "type": "text",
                        "from": conn.client_id,
                        "from_name": conn.name,
                        "to": "all",
                        "content": content,
                        "timestamp": now_iso(),
                    }
                    try:
                        await cache.append(message)
                    except Exception as exc:
                        logger.exception("写入文本消息缓存失败: %s", exc)
                        manager.send_error(conn, "cache_write_failed", "消息保存失败，请重试")
                        continue

                    # 与 cache.append 返回之间没有 await：新连接要么在历史快照里看到它，
                    # 要么已在广播列表中，不会同时出现或漏掉。
                    manager.broadcast({"type": "message", "message": message})

                elif kind == "rename":
                    new_name = clean_name(payload.get("name"), "")
                    if not new_name:
                        manager.send_error(conn, "invalid_name", "设备名称不能为空")
                        continue
                    manager.rename(conn, new_name)

                elif kind == "ping":
                    manager.send(conn, {"type": "pong", "timestamp": now_iso()})

                else:
                    manager.send_error(conn, "unknown_type", "未知的消息类型")

        except WebSocketDisconnect:
            pass
        except Exception:
            logger.exception("WebSocket 连接处理异常")
        finally:
            manager.unregister(conn)
            if conn.writer_task is not None:
                with suppress(asyncio.CancelledError, Exception):
                    await conn.writer_task

    # 静态前端必须放在所有 /api 与 /ws 路由之后，挂载到根路径。
    app.mount("/", StaticFiles(directory=str(STATIC_DIR), html=True), name="static")
    return app


# ---------------------------------------------------------------------------
# 启动入口：先占用一个可用端口，再把同一个 socket 交给 uvicorn
# ---------------------------------------------------------------------------
def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="LanChat：局域网文本与文件传输服务")
    parser.add_argument(
        "--host", default=os.getenv("LANCHAT_HOST", "0.0.0.0"), help="监听地址，默认 0.0.0.0"
    )
    parser.add_argument(
        "--port",
        type=int,
        default=env_optional_int("LANCHAT_PORT"),
        help=(
            "监听端口；不指定时优先监听 80（http://域名 免端口直接访问），"
            "80 不可用时自动改用空闲端口；传 0 强制随机空闲端口"
        ),
    )
    parser.add_argument(
        "--domain",
        default=os.getenv("LANCHAT_DOMAIN", DEFAULT_HOSTNAME),
        help="mDNS 域名，默认 lanchat.local",
    )
    parser.add_argument(
        "--lan-ip",
        default=os.getenv("LANCHAT_LAN_IP", ""),
        help="手动指定要广播/打印的局域网 IPv4 地址（多网卡或 VPN 环境使用）",
    )
    parser.add_argument(
        "--replay-limit",
        type=int,
        default=env_int("LANCHAT_REPLAY_LIMIT", 500, 1),
        help="新设备连接时回放最近多少条历史消息，默认 500",
    )
    parser.add_argument(
        "--max-upload-mb",
        type=int,
        default=env_int("LANCHAT_MAX_UPLOAD_MB", 2048, 1),
        help="单个文件大小上限（MB），默认 2048",
    )
    parser.add_argument("--no-mdns", action="store_true", help="禁用 mDNS 广播，仅通过 IP 访问")
    parser.add_argument(
        "--no-console-qr", action="store_true", help="不在启动终端打印扫码加入二维码（也可设 LANCHAT_CONSOLE_QR=0）"
    )
    return parser.parse_args()


def bind_listen_socket(host: str, port: int) -> tuple[socket.socket, int]:
    """提前绑定监听 socket；port=0 时由系统原子地分配空闲端口。失败时抛出 OSError。"""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    if os.name != "nt":
        # Windows 上 SO_REUSEADDR 语义不同，可能允许重复绑定，因此只在类 Unix 系统启用。
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        sock.bind((host, port))
        sock.listen(128)
    except OSError:
        sock.close()
        raise
    sock.setblocking(False)
    actual_port = sock.getsockname()[1]
    return sock, actual_port


def open_listen_socket(host: str, requested: int | None) -> tuple[socket.socket, int, str | None]:
    """按端口配置打开监听 socket，返回 (socket, 实际端口, 降级提示)。

    - requested 为 None（未指定 --port / LANCHAT_PORT）：优先监听 80，让
      http://lanchat.local 这类单域名免端口直接访问；80 被占用或无权限时自动降级为系统空闲端口。
    - requested 为 0：直接由系统分配空闲端口。
    - requested 为其他端口：必须绑定成功，失败时报错退出。
    """
    if requested is None:
        try:
            sock, port = bind_listen_socket(host, 80)
            return sock, port, None
        except OSError as exc:
            try:
                sock, port = bind_listen_socket(host, 0)
            except OSError as fallback_exc:
                raise SystemExit(f"无法监听 {host}：{fallback_exc}") from fallback_exc
            notice = (
                f"端口 80 不可用（{exc}），已自动改用空闲端口 {port}；"
                "当前需带端口访问，释放 80 端口后重启即可单域名免端口访问。"
            )
            return sock, port, notice
    try:
        sock, port = bind_listen_socket(host, requested)
    except OSError as exc:
        if requested == 0:
            raise SystemExit(f"无法在 {host} 上自动选择监听端口：{exc}") from exc
        raise SystemExit(
            f"无法监听 {host}:{requested}：{exc}\n"
            "提示：不要传 --port（默认优先 80，被占用时自动改用空闲端口），"
            "或传 --port 0 自动选择空闲端口。"
        ) from exc
    return sock, port, None


def main() -> None:
    # 统一标准输出/错误为 UTF-8，避免在非中文 locale 或重定向日志时打印中文失败。
    for stream in (sys.stdout, sys.stderr):
        with suppress(Exception):
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]

    args = parse_args()
    if args.port is not None and not 0 <= args.port <= 65535:
        raise SystemExit("端口必须在 0-65535 之间。")
    if args.replay_limit < 1:
        raise SystemExit("--replay-limit 必须大于 0。")
    if args.max_upload_mb < 1:
        raise SystemExit("--max-upload-mb 必须大于 0。")

    hostname = normalize_hostname(args.domain)
    lan_ip = resolve_lan_ip(args.lan_ip)
    sock, port, port_notice = open_listen_socket(args.host, args.port)
    if port_notice:
        print(f"[提示] {port_notice}", flush=True)

    settings = Settings(
        host=args.host,
        port=port,
        hostname=hostname,
        lan_ip=lan_ip,
        cache_dir=Path.cwd() / "lanchat_cache",  # 必须在工作目录下，而不是脚本目录
        replay_limit=args.replay_limit,
        max_upload_bytes=args.max_upload_mb * 1024 * 1024,
        mdns_enabled=not args.no_mdns,
        console_qr=(not args.no_console_qr) and env_bool("LANCHAT_CONSOLE_QR", True),
    )
    app = create_app(settings)
    config = uvicorn.Config(
        app=app,
        host=args.host,
        port=port,
        log_level="info",
        access_log=False,
        ws_ping_interval=20.0,
        ws_ping_timeout=20.0,
        lifespan="on",
    )
    server = uvicorn.Server(config)
    try:
        server.run(sockets=[sock])
    finally:
        with suppress(OSError):
            sock.close()


if __name__ == "__main__":
    main()
