#!/usr/bin/env python3
"""LanChat 打包脚本：把 server.py + static/ 打包成可独立运行的 LanChat.exe。

用法（在任意目录执行均可）：
    python packaging/build_exe.py                 # 单文件 dist/LanChat.exe（默认）
    python packaging/build_exe.py --onedir        # 目录模式 dist/LanChat/LanChat.exe
    python packaging/build_exe.py --clean         # 清理 PyInstaller 缓存后重打
    python packaging/build_exe.py --skip-tests    # 跳过源码冒烟测试（仍会验证 exe）
    python packaging/build_exe.py --skip-verify   # 跳过打包后的 exe 自检
    python packaging/build_exe.py --no-install    # 缺依赖时不自动 pip install

流程：
    1. 检查静态资源与打包图标（图标不存在时自动生成）
    2. 检查运行/打包依赖，缺失时自动 pip install（可用 --index-url 或 PIP_INDEX_URL 指定镜像）
    3. 运行 tests/test_smoke.py（真实子进程端到端冒烟测试）
    4. 调用 PyInstaller + packaging/LanChat.spec 生成 exe
    5. 启动打包后的 exe（独立临时工作目录），端到端验证静态页面、上传下载、WebSocket 与清除缓存
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import queue
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PKG_DIR = Path(__file__).resolve().parent
SPEC_FILE = PKG_DIR / "LanChat.spec"
ICON_FILE = PKG_DIR / "lanchat.ico"
STATIC_DIR = ROOT / "static"
REQUIRED_STATIC = ("index.html", "styles.css", "app.js", "favicon.svg")
DIST_DIR = ROOT / "dist"
WORK_DIR = ROOT / "build" / "pyinstaller"
APP_NAME = "LanChat"
IS_WINDOWS = os.name == "nt"
ARTIFACT_NAME = f"{APP_NAME}.exe" if IS_WINDOWS else APP_NAME
BANNER_RE = re.compile(r"本机访问地址\s*:\s*http://localhost:(\d+)")
NO_PROXY_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def log(message: str) -> None:
    print(f"[打包] {message}", flush=True)


def fail(message: str) -> "NoReturn":  # type: ignore[name-defined]
    print(f"[打包][错误] {message}", file=sys.stderr, flush=True)
    raise SystemExit(1)


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


# ---------------------------------------------------------------------------
# 步骤 1~3：资源、依赖与源码测试
# ---------------------------------------------------------------------------
def check_assets() -> None:
    for name in REQUIRED_STATIC:
        if not (STATIC_DIR / name).is_file():
            fail(f"缺少前端静态文件：{STATIC_DIR / name}")
    if not ICON_FILE.is_file():
        log("未找到 packaging/lanchat.ico，正在生成图标 ...")
        subprocess.run([sys.executable, str(PKG_DIR / "make_icon.py")], cwd=str(ROOT), check=True)


def ensure_dependencies(args: argparse.Namespace) -> None:
    required = ["fastapi", "uvicorn", "zeroconf", "multipart", "PyInstaller"]
    if not args.skip_tests:
        required.append("httpx")
    if not args.skip_verify:
        required.append("websockets")
    missing = [name for name in required if importlib.util.find_spec(name) is None]
    if not missing:
        return
    if args.no_install:
        fail(
            "缺少 Python 依赖："
            + ", ".join(missing)
            + "。请先执行 pip install -r requirements-build.txt"
            + ("" if args.skip_tests else " -r requirements-dev.txt")
        )
    log("缺少依赖 " + ", ".join(missing) + "，正在通过 pip 安装 ...")
    cmd = [
        sys.executable,
        "-m",
        "pip",
        "install",
        "--disable-pip-version-check",
        "-r",
        str(ROOT / "requirements-build.txt"),
    ]
    if not args.skip_tests:
        cmd += ["-r", str(ROOT / "requirements-dev.txt")]
    if args.index_url:
        cmd += ["-i", args.index_url]
    subprocess.run(cmd, cwd=str(ROOT), check=False)
    still_missing = [name for name in required if importlib.util.find_spec(name) is None]
    if still_missing:
        fail("依赖安装后仍缺失：" + ", ".join(still_missing) + "。请检查网络或 pip 镜像设置。")


def run_source_tests(args: argparse.Namespace) -> None:
    if args.skip_tests:
        log("已跳过源码冒烟测试（--skip-tests）")
        return
    log("运行源码端到端冒烟测试 tests/test_smoke.py ...")
    result = subprocess.run([sys.executable, str(ROOT / "tests" / "test_smoke.py")], cwd=str(ROOT))
    if result.returncode != 0:
        fail("源码冒烟测试未通过，已中止打包。")


# ---------------------------------------------------------------------------
# 步骤 4：PyInstaller 打包
# ---------------------------------------------------------------------------
def run_pyinstaller(args: argparse.Namespace) -> Path:
    if args.clean:
        log("清理旧的构建缓存与 dist 产物 ...")
        shutil.rmtree(WORK_DIR, ignore_errors=True)
        if args.onedir:
            shutil.rmtree(DIST_DIR / APP_NAME, ignore_errors=True)
        else:
            (DIST_DIR / ARTIFACT_NAME).unlink(missing_ok=True)

    cmd = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--log-level",
        "WARN",
        "--distpath",
        str(DIST_DIR),
        "--workpath",
        str(WORK_DIR),
    ]
    if args.clean:
        cmd.append("--clean")
    cmd.append(str(SPEC_FILE))

    env = os.environ.copy()
    env["LANCHAT_ONEFILE"] = "0" if args.onedir else "1"
    log("调用 PyInstaller（" + ("目录模式" if args.onedir else "单文件模式") + "）...")
    result = subprocess.run(cmd, cwd=str(ROOT), env=env)
    if result.returncode != 0:
        fail("PyInstaller 打包失败，请查看上方日志。")

    artifact = (DIST_DIR / APP_NAME / ARTIFACT_NAME) if args.onedir else (DIST_DIR / ARTIFACT_NAME)
    if not artifact.is_file():
        fail(f"未找到打包产物：{artifact}")
    return artifact


# ---------------------------------------------------------------------------
# 步骤 5：打包后的 exe 端到端自检
# ---------------------------------------------------------------------------
def _check(condition: bool, message: str) -> None:
    if not condition:
        raise RuntimeError(message)


def _http_request(
    opener: urllib.request.OpenerDirector,
    url: str,
    *,
    data: bytes | None = None,
    headers: dict[str, str] | None = None,
    timeout: float = 20.0,
) -> tuple[int, dict[str, str], bytes]:
    request = urllib.request.Request(url, data=data, headers=headers or {})
    try:
        with opener.open(request, timeout=timeout) as response:
            return response.status, {k.lower(): v for k, v in response.headers.items()}, response.read()
    except urllib.error.HTTPError as exc:
        return exc.code, {k.lower(): v for k, v in exc.headers.items()}, exc.read()


def _http_post_json(
    opener: urllib.request.OpenerDirector, url: str, payload: dict
) -> tuple[int, dict[str, str], bytes]:
    return _http_request(
        opener,
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )


def _http_post_multipart(
    opener: urllib.request.OpenerDirector,
    url: str,
    fields: dict[str, str],
    file_field: str,
    filename: str,
    content: bytes,
    mime: str,
) -> tuple[int, dict[str, str], bytes]:
    boundary = "----LanChatExeVerify" + uuid.uuid4().hex
    chunks: list[bytes] = []
    for key, value in fields.items():
        chunks.append(
            f'--{boundary}\r\nContent-Disposition: form-data; name="{key}"\r\n\r\n{value}\r\n'.encode(
                "utf-8"
            )
        )
    chunks.append(
        (
            f'--{boundary}\r\nContent-Disposition: form-data; name="{file_field}"; '
            f'filename="{filename}"\r\nContent-Type: {mime}\r\n\r\n'
        ).encode("utf-8")
    )
    chunks.append(content)
    chunks.append(f"\r\n--{boundary}--\r\n".encode("utf-8"))
    return _http_request(
        opener,
        url,
        data=b"".join(chunks),
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
    )


def _ws_connect(url: str):
    """兼容不同 websockets 版本的连接函数，显式禁用代理避免本机回环被代理劫持。"""
    from websockets.sync.client import connect

    try:
        return connect(url, open_timeout=10, close_timeout=2, proxy=None)
    except TypeError:  # 旧版 websockets 没有 proxy 参数
        return connect(url, open_timeout=10, close_timeout=2)


def _ws_recv_until(ws, predicate, description: str, timeout: float = 12.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        remaining = max(0.1, deadline - time.monotonic())
        try:
            message = json.loads(ws.recv(timeout=remaining))
        except TimeoutError:
            break
        if predicate(message):
            return message
    raise RuntimeError(f"WebSocket 未在 {timeout:.0f}s 内收到预期事件：{description}")


def _stop_process_tree(proc: subprocess.Popen[str]) -> None:
    if proc.poll() is not None:
        return
    if IS_WINDOWS:
        # PyInstaller 单文件 exe 有 bootloader 父进程 + 实际服务子进程，必须按进程树结束。
        subprocess.run(
            ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
    else:
        proc.terminate()
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=5)


def verify_exe(artifact: Path, timeout: float = 120.0) -> None:
    """在独立临时工作目录启动打包产物，验证 HTTP / 静态资源 / 上传下载 / WebSocket / 清除缓存。"""
    workdir = Path(tempfile.mkdtemp(prefix="lanchat-exe-verify-"))
    log(f"启动打包产物进行端到端自检（临时工作目录 {workdir}）...")
    proc: subprocess.Popen[str] | None = None
    lines: list[str] = []
    line_queue: queue.Queue[str | None] = queue.Queue()
    try:
        env = os.environ.copy()
        env["PYTHONUTF8"] = "1"
        cmd = [str(artifact), "--no-mdns", "--lan-ip", "127.0.0.1", "--port", "0"]
        proc = subprocess.Popen(
            cmd,
            cwd=str(workdir),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
        )

        def _reader() -> None:
            assert proc is not None and proc.stdout is not None
            try:
                for raw_line in proc.stdout:
                    line = raw_line.rstrip("\r\n")
                    lines.append(line)
                    line_queue.put(line)
            finally:
                line_queue.put(None)

        threading.Thread(target=_reader, daemon=True).start()

        port: int | None = None
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                time.sleep(0.2)
                raise RuntimeError(
                    f"exe 提前退出（exit={proc.returncode}）：\n" + "\n".join(lines[-40:])
                )
            try:
                line = line_queue.get(timeout=0.2)
            except queue.Empty:
                continue
            if line is None:
                raise RuntimeError("exe 输出流已结束但未打印启动地址：\n" + "\n".join(lines[-40:]))
            match = BANNER_RE.search(line)
            if match:
                port = int(match.group(1))
                break
        if port is None:
            raise RuntimeError(f"等待 exe 启动超时（{timeout:.0f}s）：\n" + "\n".join(lines[-40:]))

        base = f"http://127.0.0.1:{port}"
        opener = NO_PROXY_OPENER
        cache_dir = (workdir / "lanchat_cache").resolve()

        # 1) 健康检查 + 缓存目录必须位于启动时工作目录
        status, _, raw = _http_request(opener, base + "/api/health")
        _check(status == 200, f"/api/health 返回 {status}")
        health = json.loads(raw)
        _check(health.get("ok") is True and health.get("app") == APP_NAME, "健康检查内容异常")
        _check(
            Path(health["cache"]["dir"]).resolve() == cache_dir,
            f"缓存目录不在工作目录下：{health['cache']['dir']} != {cache_dir}",
        )
        _check(health["mdns"]["enabled"] is False, "--no-mdns 未生效")
        _check(cache_dir.is_dir() and (cache_dir / "messages.jsonl").is_file(), "缓存目录未初始化")

        # 2) 内嵌静态资源可访问
        status, headers, body = _http_request(opener, base + "/")
        _check(status == 200 and b"LanChat" in body, "首页未正确返回")
        _check("text/html" in headers.get("content-type", ""), "首页 Content-Type 异常")
        status, _, body = _http_request(opener, base + "/styles.css")
        _check(status == 200 and len(body) > 500, "styles.css 未正确返回")
        status, _, body = _http_request(opener, base + "/app.js")
        _check(status == 200 and b"/api/cache/clear" in body, "app.js 内容异常")
        status, _, body = _http_request(opener, base + "/favicon.svg")
        _check(status == 200 and b"<svg" in body, "favicon.svg 未正确返回")

        # 2.5) 扫码加入：加入信息与内嵌 qrcode 库生成的二维码 SVG
        status, _, raw = _http_request(opener, base + "/api/join")
        _check(status == 200, f"/api/join 返回 {status}")
        join = json.loads(raw)
        _check(join.get("ok") is True, "/api/join 响应异常")
        _check(
            join.get("lan_url") == f"http://127.0.0.1:{port}"
            and join.get("local_url") == f"http://localhost:{port}"
            and join.get("domain_url") == f"http://lanchat.local:{port}"
            and join.get("lan_available") is False
            and join.get("recommended_url") == f"http://localhost:{port}"
            and join.get("mdns_enabled") is False,
            f"/api/join 地址或 mDNS 状态异常：{join}",
        )
        status, headers, body = _http_request(opener, base + "/api/join/qr.svg?target=lan")
        _check(
            status == 200 and "image/svg+xml" in headers.get("content-type", ""),
            "二维码 SVG（lan）未正确返回",
        )
        _check(body.startswith(b"<svg") and b"<path d=" in body and b"</svg>" in body, "二维码 SVG 内容异常")
        status, _, domain_svg = _http_request(opener, base + "/api/join/qr.svg?target=domain")
        _check(status == 200 and domain_svg.startswith(b"<svg"), "二维码 SVG（domain）未正确返回")
        _check(domain_svg != body, "lan 与 domain 二维码内容不应相同")
        status, _, _ = _http_request(opener, base + "/api/join/qr.svg?target=bad")
        _check(status == 400, f"非法 target 应返回 400，实际 {status}")

        # 3) 文件上传 + 下载（中文文件名、字节一致、附件头）
        filename = "打包校验-中文名.txt"
        content = ("LanChat exe 自检内容 " + "x" * 2048).encode("utf-8")
        status, _, raw = _http_post_multipart(
            opener,
            base + "/api/upload",
            {"from_id": "verify-0001", "from_name": "打包自检", "to": "all"},
            "file",
            filename,
            content,
            "text/plain",
        )
        _check(status == 200, f"/api/upload 返回 {status}: {raw[:200]!r}")
        file_msg = json.loads(raw)["message"]
        _check(file_msg["file_name"] == filename, "上传后文件名不一致")
        _check(file_msg["size"] == len(content), "上传后文件大小不一致")
        uploaded = cache_dir / "uploads" / file_msg["stored_name"]
        _check(uploaded.is_file() and uploaded.read_bytes() == content, "uploads/ 中的文件内容不一致")
        status, headers, body = _http_request(opener, base + file_msg["download_url"])
        _check(status == 200 and body == content, "文件下载内容不一致")
        disposition = headers.get("content-disposition", "")
        _check("attachment" in disposition and "utf-8''" in disposition.lower(), "下载响应头异常")
        status, headers, body = _http_request(opener, base + file_msg["download_url"] + "?inline=1")
        _check(
            status == 200 and body == content and "inline" in headers.get("content-disposition", ""),
            "inline 预览下载异常",
        )

        # 4) WebSocket：init 回放 -> 文本广播 -> 清除缓存广播 -> 连接未断开
        text_content = "exe 自检消息"
        ws_url = f"ws://127.0.0.1:{port}/ws?client_id=verify-0001&name=verify"
        with _ws_connect(ws_url) as ws:
            init = json.loads(ws.recv(timeout=10))
            _check(init.get("type") == "init", f"WS 首帧不是 init：{init.get('type')}")
            _check(
                any(m.get("file_id") == file_msg["file_id"] for m in init.get("history", [])),
                "init 历史中缺少刚上传的文件消息",
            )
            ws.send(json.dumps({"type": "text", "content": text_content}))
            echo = _ws_recv_until(
                ws,
                lambda m: m.get("type") == "message"
                and m["message"].get("content") == text_content,
                "文本广播",
            )
            _check(echo["message"]["from"] == "verify-0001", "广播消息发送方不正确")

            status, _, raw = _http_post_json(opener, base + "/api/cache/clear", {"scope": "all"})
            _check(status == 200, f"/api/cache/clear 返回 {status}: {raw[:200]!r}")
            cleared = json.loads(raw)
            _check(
                (cleared["scope"], cleared["messages_removed"], cleared["files_removed"]) == ("all", 2, 1),
                f"清除缓存计数异常：{cleared}",
            )
            event = _ws_recv_until(ws, lambda m: m.get("type") == "cache_cleared", "cache_cleared 广播")
            _check(event["event_id"] == cleared["event_id"], "缓存清除广播与 HTTP 响应不匹配")
            _check((cache_dir / "messages.jsonl").read_text(encoding="utf-8") == "", "JSONL 未清空")
            _check(list((cache_dir / "uploads").iterdir()) == [], "uploads/ 未清空")
            _check(cache_dir.is_dir(), "缓存目录本身被误删")
            status, _, _ = _http_request(opener, base + file_msg["download_url"])
            _check(status == 404, "清除后旧下载链接仍可用")

            ws.send(json.dumps({"type": "text", "content": "清除后仍可聊天"}))
            _ws_recv_until(
                ws,
                lambda m: m.get("type") == "message"
                and m["message"].get("content") == "清除后仍可聊天",
                "清除后的文本广播",
            )

        status, _, raw = _http_request(opener, base + "/api/health")
        _check(status == 200 and json.loads(raw).get("ok") is True, "自检结束时服务不可用")
        log("exe 自检全部通过：静态资源、上传下载、WebSocket、清除缓存与缓存目录位置均正常。")
    finally:
        if proc is not None:
            _stop_process_tree(proc)
        shutil.rmtree(workdir, ignore_errors=True)


# ---------------------------------------------------------------------------
# 入口
# ---------------------------------------------------------------------------
def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="LanChat 打包脚本：生成 dist/LanChat.exe")
    parser.add_argument("--onedir", action="store_true", help="生成目录模式 dist/LanChat/（启动更快，便于排查）")
    parser.add_argument("--clean", action="store_true", help="打包前清理 PyInstaller 缓存与旧的 dist 产物")
    parser.add_argument("--skip-tests", action="store_true", help="跳过源码冒烟测试")
    parser.add_argument("--skip-verify", action="store_true", help="跳过打包后 exe 的端到端自检")
    parser.add_argument("--no-install", action="store_true", help="缺少依赖时不自动执行 pip install")
    parser.add_argument("--index-url", default=os.getenv("PIP_INDEX_URL", ""), help="pip 镜像地址（默认读取 PIP_INDEX_URL）")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
        except Exception:
            pass

    args = parse_args(argv)
    check_assets()
    ensure_dependencies(args)
    run_source_tests(args)
    artifact = run_pyinstaller(args)
    if not args.skip_verify:
        try:
            verify_exe(artifact)
        except Exception as exc:
            fail(f"exe 自检失败：{exc}")

    size_mb = artifact.stat().st_size / (1024 * 1024)
    log("打包完成！")
    print(f"  产物路径 : {artifact}")
    print(f"  文件大小 : {size_mb:.2f} MB")
    print(f"  SHA-256  : {sha256_of(artifact)}")
    if args.onedir:
        print("  分发方式 : 复制整个 dist/LanChat/ 文件夹，双击其中的 LanChat.exe")
    else:
        print("  分发方式 : 仅复制这一个 exe 到目标 Windows 电脑，双击即可运行")
    print("  访问方式 : 启动后按窗口打印的局域网地址访问（缓存位于启动时的工作目录 lanchat_cache/）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
