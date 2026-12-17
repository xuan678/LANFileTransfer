"""LanChat 端到端冒烟测试。

运行（在项目根目录）：
    .venv/Scripts/python.exe tests/test_smoke.py

测试会用独立临时目录作为工作目录启动真实的 server.py 子进程（禁用 mDNS 避免与已运行实例冲突），
覆盖 WebSocket 广播、并发写入 JSONL、文件上传下载、启动回放、清除缓存广播和 scope 语义。
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import suppress
from pathlib import Path
from urllib.parse import urlencode

import httpx
import websockets

ROOT = Path(__file__).resolve().parents[1]
SERVER = ROOT / "server.py"
BANNER_RE = re.compile(r"本机访问地址\s*:\s*http://localhost:(\d+)")


class ServerProcess:
    """以指定工作目录启动真实服务进程，并从启动日志中解析自动分配的端口。"""

    def __init__(self, cwd: Path, extra_args: list[str] | None = None) -> None:
        self.cwd = cwd
        self.extra_args = extra_args or []
        self.proc: subprocess.Popen[str] | None = None
        self.port = 0
        self.log_path = cwd / "server-test.log"
        self.log_fh = None

    @property
    def http(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    @property
    def ws(self) -> str:
        return f"ws://127.0.0.1:{self.port}"

    def start(self) -> None:
        self.cwd.mkdir(parents=True, exist_ok=True)
        self.log_fh = self.log_path.open("w", encoding="utf-8")
        env = os.environ.copy()
        env["PYTHONUTF8"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"
        # 设置 LANCHAT_TEST_EXE 后可直接对打包产物（dist/LanChat.exe）跑同一套用例。
        exe = os.environ.get("LANCHAT_TEST_EXE", "").strip()
        if exe:
            cmd = [
                str(Path(exe).resolve()),
                "--no-mdns",
                "--port",
                "0",
                "--lan-ip",
                "127.0.0.1",
                *self.extra_args,
            ]
        else:
            cmd = [
                sys.executable,
                str(SERVER),
                "--no-mdns",
                "--port",
                "0",
                "--lan-ip",
                "127.0.0.1",
                *self.extra_args,
            ]
        self.proc = subprocess.Popen(
            cmd,
            cwd=str(self.cwd),
            stdout=self.log_fh,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            env=env,
        )
        deadline = time.monotonic() + 25
        while time.monotonic() < deadline:
            if self.log_path.exists():
                text = self.log_path.read_text(encoding="utf-8", errors="replace")
                match = BANNER_RE.search(text)
                if match:
                    self.port = int(match.group(1))
                    return
            if self.proc.poll() is not None:
                raise RuntimeError(
                    f"服务启动失败（exit={self.proc.returncode}）：\n{self.read_log()}"
                )
            time.sleep(0.05)
        raise RuntimeError(f"等待服务启动超时：\n{self.read_log()}")

    def read_log(self) -> str:
        if not self.log_path.exists():
            return ""
        return self.log_path.read_text(encoding="utf-8", errors="replace")

    def stop(self) -> None:
        if self.proc is not None and self.proc.poll() is None:
            exe = os.environ.get("LANCHAT_TEST_EXE", "").strip()
            if os.name == "nt" and exe:
                # 单文件 exe 为 bootloader 父进程 + 服务子进程，按进程树结束避免残留占用端口。
                subprocess.run(
                    ["taskkill", "/PID", str(self.proc.pid), "/T", "/F"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    check=False,
                )
            else:
                self.proc.terminate()
            try:
                self.proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(timeout=5)
        if self.log_fh is not None:
            with suppress(Exception):
                self.log_fh.close()
            self.log_fh = None


class WSClient:
    """测试用 WebSocket 客户端：后台读取消息到队列，支持按条件等待并保留未消费事件。"""

    def __init__(self, base_ws: str, client_id: str, name: str, label: str) -> None:
        self.url = f"{base_ws}/ws?{urlencode({'client_id': client_id, 'name': name})}"
        self.client_id = client_id
        self.name = name
        self.label = label
        self.ws = None
        self.reader: asyncio.Task | None = None
        self.inbox: asyncio.Queue[dict] = asyncio.Queue()
        self.backlog: list[dict] = []
        self.events: list[dict] = []

    async def connect(self) -> "WSClient":
        self.ws = await websockets.connect(self.url, max_size=16 * 1024 * 1024)
        self.reader = asyncio.create_task(self._read_loop())
        return self

    async def _read_loop(self) -> None:
        try:
            async for raw in self.ws:
                payload = json.loads(raw)
                self.events.append(payload)
                await self.inbox.put(payload)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # 连接关闭时唤醒正在等待的断言
            await self.inbox.put({"_closed": repr(exc)})

    async def collect(self, predicate, count: int = 1, timeout: float = 6.0) -> list[dict]:
        matched: list[dict] = []
        remaining_backlog: list[dict] = []
        for item in self.backlog:
            if predicate(item) and len(matched) < count:
                matched.append(item)
            else:
                remaining_backlog.append(item)
        self.backlog = remaining_backlog
        deadline = time.monotonic() + timeout
        while len(matched) < count:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise AssertionError(
                    f"[{self.label}] 等待 {count} 个匹配事件超时，已匹配 {len(matched)} 个；"
                    f"最近事件：{self.events[-6:]}"
                )
            try:
                item = await asyncio.wait_for(self.inbox.get(), remaining)
            except asyncio.TimeoutError:
                raise AssertionError(
                    f"[{self.label}] 等待 {count} 个匹配事件超时，已匹配 {len(matched)} 个；"
                    f"最近事件：{self.events[-6:]}"
                )
            if "_closed" in item:
                raise AssertionError(f"[{self.label}] 连接提前关闭：{item['_closed']}")
            if predicate(item):
                matched.append(item)
            else:
                self.backlog.append(item)
        return matched

    async def expect(self, predicate, timeout: float = 6.0) -> dict:
        return (await self.collect(predicate, 1, timeout))[0]

    async def expect_type(self, mtype: str, timeout: float = 6.0) -> dict:
        return await self.expect(lambda item: item.get("type") == mtype, timeout)

    async def assert_no(self, predicate, duration: float = 0.35) -> None:
        deadline = time.monotonic() + duration
        for item in self.backlog:
            if predicate(item):
                raise AssertionError(f"[{self.label}] 出现了不应出现的事件：{item}")
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return
            try:
                item = await asyncio.wait_for(self.inbox.get(), remaining)
            except asyncio.TimeoutError:
                return
            if "_closed" in item:
                return
            if predicate(item):
                raise AssertionError(f"[{self.label}] 出现了不应出现的事件：{item}")
            self.backlog.append(item)

    async def send(self, payload: dict) -> None:
        await self.ws.send(json.dumps(payload, ensure_ascii=False))

    async def close(self) -> None:
        if self.reader is not None:
            self.reader.cancel()
            with suppress(asyncio.CancelledError, Exception):
                await self.reader
        if self.ws is not None:
            with suppress(Exception):
                await self.ws.close()


def ids_of(users: list[dict]) -> set[str]:
    return {user["id"] for user in users}


class LanChatSmokeTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.tmpdir = Path(tempfile.mkdtemp(prefix="lanchat-test-"))
        self.server = ServerProcess(self.tmpdir, ["--max-upload-mb", "1"])
        await asyncio.to_thread(self.server.start)
        self.http = httpx.AsyncClient(base_url=self.server.http, timeout=20.0)
        self.clients: list[WSClient] = []

    async def asyncTearDown(self) -> None:
        for client in self.clients:
            await client.close()
        await self.http.aclose()
        await asyncio.to_thread(self.server.stop)
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    async def new_client(self, client_id: str, name: str, label: str) -> WSClient:
        client = WSClient(self.server.ws, client_id, name, label)
        await client.connect()
        self.clients.append(client)
        return client

    @property
    def cache_dir(self) -> Path:
        return self.tmpdir / "lanchat_cache"

    def read_jsonl(self) -> list[dict]:
        path = self.cache_dir / "messages.jsonl"
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]

    async def test_static_cache_and_full_chat_flow(self) -> None:
        base = self.server.http
        cache_dir = self.cache_dir.resolve()
        self.assertTrue((cache_dir / "messages.jsonl").is_file())
        self.assertTrue((cache_dir / "uploads").is_dir())

        # ---- 静态文件与健康检查 ----
        index = await self.http.get("/")
        self.assertEqual(index.status_code, 200)
        self.assertIn("LanChat", index.text)
        for asset, needle in (("/app.js", "handleSend"), ("/styles.css", ".bubble"), ("/favicon.svg", "<svg")):
            resp = await self.http.get(asset)
            self.assertEqual(resp.status_code, 200, asset)
            self.assertIn(needle, resp.text)

        health = (await self.http.get("/api/health")).json()
        self.assertTrue(health["ok"])
        self.assertFalse(health["mdns"]["enabled"])  # 测试进程用 --no-mdns 启动
        self.assertEqual(Path(health["cache"]["dir"]).resolve(), cache_dir)
        self.assertTrue(health["cache"]["history_enabled"])
        self.assertEqual(health["cache"]["replay_limit"], 500)
        self.assertEqual(health["cache"]["max_upload_bytes"], 1 * 1024 * 1024)

        # ---- 连接 Alice：init 必须包含自己、在线列表、空历史与缓存信息 ----
        alice = await self.new_client("alice-0001", "小艾", "alice")
        init_a = await alice.expect_type("init")
        self.assertEqual(init_a["you"], {"id": "alice-0001", "name": "小艾"})
        self.assertEqual(init_a["history"], [])
        self.assertEqual(ids_of(init_a["online"]), {"alice-0001"})
        self.assertEqual(Path(init_a["cache"]["dir"]).resolve(), cache_dir)
        pres_a = await alice.expect_type("presence")
        self.assertEqual(ids_of(pres_a["online"]), {"alice-0001"})

        # ---- 连接 Bob：在线列表更新并广播 presence ----
        bob = await self.new_client("bob-0002", "阿博", "bob")
        init_b = await bob.expect_type("init")
        self.assertEqual(init_b["history"], [])
        self.assertEqual(ids_of(init_b["online"]), {"alice-0001", "bob-0002"})
        pres_b = await bob.expect_type("presence")
        self.assertEqual(ids_of(pres_b["online"]), {"alice-0001", "bob-0002"})
        pres_a2 = await alice.expect_type("presence")
        self.assertEqual(ids_of(pres_a2["online"]), {"alice-0001", "bob-0002"})

        # ---- 文本广播：发送方与接收方都收到服务端回显；内容被 trim、CRLF 规范化 ----
        await alice.send({"type": "text", "content": "  你好，Bob！\r\n第二行  ", "to": "all"})
        msg_a = (await alice.expect(lambda m: m.get("type") == "message"))["message"]
        msg_b = (await bob.expect(lambda m: m.get("type") == "message"))["message"]
        self.assertEqual(msg_a, msg_b)
        self.assertEqual(msg_a["type"], "text")
        self.assertEqual(msg_a["from"], "alice-0001")
        self.assertEqual(msg_a["from_name"], "小艾")
        self.assertEqual(msg_a["to"], "all")
        self.assertEqual(msg_a["content"], "你好，Bob！\n第二行")
        self.assertRegex(msg_a["id"], r"^[0-9a-f]{32}$")
        self.assertRegex(msg_a["timestamp"], r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
        self.assertEqual(self.read_jsonl(), [msg_a])

        # ---- 非法输入只返回 error 给发送者，不落盘、不广播 ----
        await alice.send({"type": "text", "content": "   "})
        self.assertEqual((await alice.expect(lambda m: m.get("code") == "empty_text"))["type"], "error")
        await alice.send({"type": "text", "content": "私聊", "to": "bob-0002"})
        self.assertEqual(
            (await alice.expect(lambda m: m.get("code") == "unsupported_target"))["type"], "error"
        )
        await bob.assert_no(lambda m: m.get("type") == "message")
        self.assertEqual(len(self.read_jsonl()), 1)

        # ---- 改名：presence 同步给所有在线设备，之后消息携带新名字 ----
        await bob.send({"type": "rename", "name": "  新名字  "})
        pres_b2 = await bob.expect(
            lambda m: m.get("type") == "presence" and any(u["name"] == "新名字" for u in m["online"])
        )
        self.assertIn({"id": "bob-0002", "name": "新名字", "connections": 1}, pres_b2["online"])
        await alice.expect(
            lambda m: m.get("type") == "presence" and any(u["name"] == "新名字" for u in m["online"])
        )
        await bob.send({"type": "text", "content": "大家好，我是新名字"})
        msg2_a = (await alice.expect(lambda m: m.get("type") == "message"))["message"]
        msg2_b = (await bob.expect(lambda m: m.get("type") == "message"))["message"]
        self.assertEqual(msg2_a, msg2_b)
        self.assertEqual(msg2_a["from"], "bob-0002")
        self.assertEqual(msg2_a["from_name"], "新名字")
        self.assertEqual(len(self.read_jsonl()), 2)

        # ---- 后来者 Carol：init.history 回放最近消息 ----
        carol = await self.new_client("carol-0003", "卡罗", "carol")
        init_c = await carol.expect_type("init")
        self.assertEqual([m["id"] for m in init_c["history"]], [msg_a["id"], msg2_a["id"]])
        self.assertEqual(ids_of(init_c["online"]), {"alice-0001", "bob-0002", "carol-0003"})
        await carol.expect_type("presence")
        await alice.expect(lambda m: m.get("type") == "presence" and len(m["online"]) == 3)
        await bob.expect(lambda m: m.get("type") == "presence" and len(m["online"]) == 3)

        # ---- 上传文件：路径穿越文件名被清洗，流式落盘到缓存目录，广播文件消息 ----
        payload1 = os.urandom(300 * 1024 + 37)
        resp = await self.http.post(
            "/api/upload",
            files={"file": ("../../测试 报告 (最终版).bin", payload1, "application/octet-stream")},
            data={"from_id": "bob-0002", "from_name": "新名字", "to": "all"},
        )
        self.assertEqual(resp.status_code, 200, resp.text)
        result = resp.json()
        file_msg1 = result["message"]
        self.assertTrue(result["ok"])
        self.assertEqual(file_msg1["type"], "file")
        self.assertEqual(file_msg1["from"], "bob-0002")
        self.assertEqual(file_msg1["from_name"], "新名字")
        self.assertEqual(file_msg1["to"], "all")
        self.assertEqual(file_msg1["file_name"], "测试 报告 (最终版).bin")
        self.assertEqual(file_msg1["content"], "测试 报告 (最终版).bin")
        self.assertEqual(file_msg1["size"], len(payload1))
        self.assertRegex(file_msg1["file_id"], r"^[0-9a-f]{32}$")
        self.assertEqual(file_msg1["stored_name"], f"{file_msg1['file_id']}.bin")
        self.assertEqual(file_msg1["download_url"], f"/api/files/{file_msg1['file_id']}")

        # 广播给包括发送者在内的所有在线客户端
        for client in (alice, bob, carol):
            event = (await client.expect(lambda m: m.get("type") == "message"))["message"]
            self.assertEqual(event, file_msg1)

        stored1 = cache_dir / "uploads" / file_msg1["stored_name"]
        self.assertTrue(stored1.is_file())
        self.assertEqual(hashlib.sha256(stored1.read_bytes()).hexdigest(), hashlib.sha256(payload1).hexdigest())

        # 下载接口：字节一致，Content-Disposition 为附件；非法/未知 ID 返回 404
        download1 = await self.http.get(file_msg1["download_url"])
        self.assertEqual(download1.status_code, 200)
        self.assertEqual(hashlib.sha256(download1.content).hexdigest(), hashlib.sha256(payload1).hexdigest())
        disposition = download1.headers.get("content-disposition", "")
        self.assertIn("attachment", disposition)
        self.assertIn("utf-8''", disposition.lower())
        self.assertEqual((await self.http.get("/api/files/" + "0" * 32)).status_code, 404)
        self.assertEqual((await self.http.get("/api/files/not-a-valid-id")).status_code, 404)

        # 同名文件再次上传不会互相覆盖
        payload2 = "同名文件的第二份内容".encode("utf-8")
        resp2 = await self.http.post(
            "/api/upload",
            files={"file": ("说明.txt", payload2, "text/plain")},
            data={"from_id": "alice-0001", "from_name": "小艾"},
        )
        self.assertEqual(resp2.status_code, 200, resp2.text)
        file_msg2 = resp2.json()["message"]
        self.assertEqual(file_msg2["file_name"], "说明.txt")
        self.assertEqual(file_msg2["size"], len(payload2))
        self.assertNotEqual(file_msg2["file_id"], file_msg1["file_id"])
        self.assertNotEqual(file_msg2["stored_name"], file_msg1["stored_name"])
        for client in (alice, bob, carol):
            await client.expect(lambda m: m.get("type") == "message")
        self.assertEqual(
            hashlib.sha256((cache_dir / "uploads" / file_msg2["stored_name"]).read_bytes()).hexdigest(),
            hashlib.sha256(payload2).hexdigest(),
        )
        download2 = await self.http.get(file_msg2["download_url"])
        self.assertEqual(download2.content, payload2)
        self.assertEqual(len(self.read_jsonl()), 4)
        self.assertEqual(len(list((cache_dir / "uploads").iterdir())), 2)

        # 超过上限（本测试实例 --max-upload-mb 1）返回 413，不留下临时文件、文件或元数据
        too_big = await self.http.post(
            "/api/upload",
            files={"file": ("big.bin", b"x" * (1024 * 1024 + 1), "application/octet-stream")},
            data={"from_id": "alice-0001", "from_name": "小艾"},
        )
        self.assertEqual(too_big.status_code, 413, too_big.text)
        self.assertIn("超过单文件上限", too_big.json()["detail"])
        await asyncio.sleep(0.1)
        for client in (alice, bob, carol):
            await client.assert_no(lambda m: m.get("type") == "message")
        self.assertEqual(len(self.read_jsonl()), 4)
        self.assertEqual(len(list((cache_dir / "uploads").iterdir())), 2)
        self.assertEqual(list((cache_dir / ".incoming").iterdir()), [])

        # ---- 清除全部缓存：广播给所有在线客户端（含发起端），服务与连接保持可用 ----
        clear_resp = await self.http.post("/api/cache/clear", json={"scope": "all"})
        self.assertEqual(clear_resp.status_code, 200, clear_resp.text)
        cleared = clear_resp.json()
        self.assertTrue(cleared["ok"])
        self.assertEqual(cleared["scope"], "all")
        self.assertEqual(cleared["messages_removed"], 4)
        self.assertEqual(cleared["files_removed"], 2)
        self.assertEqual(Path(cleared["cache_dir"]).resolve(), cache_dir)

        for client in (alice, bob, carol):
            event = await client.expect(lambda m: m.get("type") == "cache_cleared")
            self.assertEqual(event["event_id"], cleared["event_id"])
            self.assertEqual(event["scope"], "all")
            self.assertEqual(event["messages_removed"], 4)
            self.assertEqual(event["files_removed"], 2)
            await client.assert_no(lambda m: m.get("type") == "cache_cleared")

        # 磁盘状态：文件存在但为空，目录本身保留，旧下载链接失效
        self.assertTrue(cache_dir.is_dir())
        self.assertTrue((cache_dir / "messages.jsonl").is_file())
        self.assertEqual((cache_dir / "messages.jsonl").read_text(encoding="utf-8"), "")
        self.assertTrue((cache_dir / "uploads").is_dir())
        self.assertEqual(list((cache_dir / "uploads").iterdir()), [])
        self.assertEqual((await self.http.get(file_msg1["download_url"])).status_code, 404)
        still_ok = await self.http.get("/api/health")
        self.assertEqual(still_ok.status_code, 200)
        self.assertTrue(still_ok.json()["ok"])

        # 清除不会断开 WebSocket：清空后的新消息继续实时送达
        await alice.send({"type": "text", "content": "清空后的新消息"})
        after_clear = None
        for client in (alice, bob, carol):
            message = (await client.expect(lambda m: m.get("type") == "message"))["message"]
            self.assertEqual(message["content"], "清空后的新消息")
            after_clear = message
        self.assertEqual(self.read_jsonl(), [after_clear])

        # 新连接只回放清除后的消息
        dave = await self.new_client("dave-0004", "戴夫", "dave")
        init_d = await dave.expect_type("init")
        self.assertEqual([m["id"] for m in init_d["history"]], [after_clear["id"]])
        self.assertEqual(ids_of(init_d["online"]), {"alice-0001", "bob-0002", "carol-0003", "dave-0004"})

    async def test_concurrent_messages_write_valid_jsonl(self) -> None:
        clients = [
            await self.new_client(f"user-{index:04d}", f"设备{index}", f"user{index}")
            for index in range(1, 4)
        ]
        for client in clients:
            await client.expect_type("init")
        # 等所有在线状态稳定
        for client in clients:
            await client.collect(lambda m: m.get("type") == "presence", 1, timeout=3)

        per_client = 20
        total = len(clients) * per_client

        async def send_batch(client: WSClient, index: int) -> None:
            for seq in range(per_client):
                await client.send({"type": "text", "content": f"c{index}-m{seq}"})

        await asyncio.gather(*(send_batch(client, idx) for idx, client in enumerate(clients)))

        # 每个客户端都应收到全部 60 条广播
        for client in clients:
            messages = await client.collect(lambda m: m.get("type") == "message", total, timeout=12)
            contents = {m["message"]["content"] for m in messages}
            expected = {f"c{idx}-m{seq}" for idx in range(len(clients)) for seq in range(per_client)}
            self.assertEqual(contents, expected)

        # JSONL 每行都必须是完整、可解析的 JSON，且没有重复 ID
        lines = (self.cache_dir / "messages.jsonl").read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(lines), total)
        records = [json.loads(line) for line in lines]
        self.assertEqual(len({r["id"] for r in records}), total)
        self.assertEqual({r["content"] for r in records}, {f"c{idx}-m{seq}" for idx in range(len(clients)) for seq in range(per_client)})

        # 新连接回放最近 500 条（当前 60 条全部回放）
        late = await self.new_client("late-0009", "后来者", "late")
        init_late = await late.expect_type("init")
        self.assertEqual(len(init_late["history"]), total)
        self.assertEqual({m["content"] for m in init_late["history"]}, {r["content"] for r in records})

    async def test_scope_semantics_and_restart_replay(self) -> None:
        client = await self.new_client("scope-0001", "范围测试", "scope")
        init = await client.expect_type("init")
        cache_dir = Path(init["cache"]["dir"]).resolve()
        await client.expect_type("presence")

        # 两条文本 + 一个文件
        for text in ("第一条", "第二条"):
            await client.send({"type": "text", "content": text})
            await client.expect(lambda m: m.get("type") == "message")
        payload = b"scope-test-file-content"
        upload = await self.http.post(
            "/api/upload",
            files={"file": ("scope.txt", payload, "text/plain")},
            data={"from_id": "scope-0001", "from_name": "范围测试"},
        )
        self.assertEqual(upload.status_code, 200, upload.text)
        file_msg = upload.json()["message"]
        await client.expect(lambda m: m.get("type") == "message")
        self.assertEqual(len(self.read_jsonl()), 3)

        # 非法 scope / 非法请求体不改变缓存
        self.assertEqual((await self.http.post("/api/cache/clear", json={"scope": "bogus"})).status_code, 400)
        self.assertEqual((await self.http.post("/api/cache/clear", content=b"{not-json")).status_code, 400)
        self.assertEqual(len(self.read_jsonl()), 3)

        # scope=messages：只清空消息，物理文件保留
        resp = await self.http.post("/api/cache/clear", json={"scope": "messages"})
        self.assertEqual(resp.status_code, 200, resp.text)
        data = resp.json()
        self.assertEqual((data["scope"], data["messages_removed"], data["files_removed"]), ("messages", 3, 0))
        event = await client.expect(lambda m: m.get("type") == "cache_cleared")
        self.assertEqual(event["event_id"], data["event_id"])
        self.assertEqual(self.read_jsonl(), [])
        self.assertTrue((cache_dir / "uploads" / file_msg["stored_name"]).is_file())
        # 消息已清除后，下载链接也不再可用（索引随消息一起清空）
        self.assertEqual((await self.http.get(file_msg["download_url"])).status_code, 404)
        self.assertTrue((cache_dir / "uploads" / file_msg["stored_name"]).is_file())

        # scope=files（无请求体，走 query 参数）：只删文件，不动消息
        await client.send({"type": "text", "content": "保留的消息"})
        await client.expect(lambda m: m.get("type") == "message")
        upload2 = await self.http.post(
            "/api/upload",
            files={"file": ("second.txt", b"second", "text/plain")},
            data={"from_id": "scope-0001", "from_name": "范围测试"},
        )
        file_msg2 = upload2.json()["message"]
        await client.expect(lambda m: m.get("type") == "message")
        self.assertEqual(len(self.read_jsonl()), 2)

        resp = await self.http.post("/api/cache/clear?scope=files")
        self.assertEqual(resp.status_code, 200, resp.text)
        data = resp.json()
        # 第一次 messages 清理留下了一个未被引用的物理文件，加上刚上传的 second.txt，共 2 个
        self.assertEqual((data["scope"], data["messages_removed"], data["files_removed"]), ("files", 0, 2))
        event = await client.expect(lambda m: m.get("type") == "cache_cleared")
        self.assertEqual(event["scope"], "files")
        self.assertEqual(len(self.read_jsonl()), 2)
        self.assertEqual(list((cache_dir / "uploads").iterdir()), [])
        self.assertEqual((await self.http.get(file_msg2["download_url"])).status_code, 404)

        # 无 body 且无 query：默认 all；补发一条消息 + 一个文件用于重启回放测试
        await client.send({"type": "text", "content": "重启前的最后一条"})
        await client.expect(lambda m: m.get("type") == "message")
        upload3 = await self.http.post(
            "/api/upload",
            files={"file": ("persist.txt", b"persist-content", "text/plain")},
            data={"from_id": "scope-0001", "from_name": "范围测试"},
        )
        persistent_file = upload3.json()["message"]
        await client.expect(lambda m: m.get("type") == "message")
        # 此时 JSONL 有 4 条：保留的消息、file_msg2、重启前的最后一条、persistent_file
        self.assertEqual(len(self.read_jsonl()), 4)
        await client.close()

        # 重启用例：先停止旧进程，再以同一工作目录 + 更小的 replay-limit 启动
        await asyncio.to_thread(self.server.stop)
        self.server = ServerProcess(self.tmpdir, ["--replay-limit", "1"])
        await asyncio.to_thread(self.server.start)
        await self.http.aclose()
        self.http = httpx.AsyncClient(base_url=self.server.http, timeout=20.0)

        replay_client = await self.new_client("scope-0002", "回放测试", "replay")
        init2 = await replay_client.expect_type("init")
        self.assertEqual(Path(init2["cache"]["dir"]).resolve(), cache_dir)
        self.assertEqual(init2["cache"]["replay_limit"], 1)
        # 只回放最近 1 条，但文件索引仍由完整 JSONL 重建，旧文件依然可下载
        self.assertEqual([m["id"] for m in init2["history"]], [persistent_file["id"]])
        old_download = await self.http.get(persistent_file["download_url"])
        self.assertEqual(old_download.status_code, 200)
        self.assertEqual(old_download.content, b"persist-content")
        # 文件消息被清除过的那条（file_msg2）在重启后仍不可下载
        self.assertEqual((await self.http.get(file_msg2["download_url"])).status_code, 404)

        # 无 body 的 POST /api/cache/clear 默认 all
        resp = await self.http.post("/api/cache/clear")
        self.assertEqual(resp.status_code, 200, resp.text)
        data = resp.json()
        self.assertEqual(data["scope"], "all")
        self.assertEqual(data["messages_removed"], 4)
        self.assertEqual(data["files_removed"], 1)
        event = await replay_client.expect(lambda m: m.get("type") == "cache_cleared")
        self.assertEqual(event["event_id"], data["event_id"])
        self.assertEqual((cache_dir / "messages.jsonl").read_text(encoding="utf-8"), "")
        self.assertEqual(list((cache_dir / "uploads").iterdir()), [])
        self.assertTrue(cache_dir.is_dir())

        # 清除后服务仍可正常收发
        await replay_client.send({"type": "text", "content": "服务仍在运行"})
        new_msg = (await replay_client.expect(lambda m: m.get("type") == "message"))["message"]
        self.assertEqual(new_msg["content"], "服务仍在运行")
        self.assertEqual(len(self.read_jsonl()), 1)

    async def test_join_qr_and_media_inline_preview(self) -> None:
        port = self.server.port
        expected_lan = f"http://127.0.0.1:{port}"
        expected_domain = f"http://lanchat.local:{port}"
        expected_local = f"http://localhost:{port}"

        # ---- 加入信息接口与健康检查一致（测试实例为 --lan-ip 127.0.0.1 --no-mdns） ----
        join = (await self.http.get("/api/join")).json()
        self.assertTrue(join["ok"])
        self.assertEqual(join["lan_url"], expected_lan)
        self.assertEqual(join["domain_url"], expected_domain)
        self.assertEqual(join["local_url"], expected_local)
        self.assertFalse(join["lan_available"])
        self.assertFalse(join["mdns_enabled"])
        self.assertEqual(join["recommended_url"], expected_local)
        health = (await self.http.get("/api/health")).json()
        self.assertEqual(health["join"], {k: v for k, v in join.items() if k != "ok"})

        # ---- 二维码 SVG：lan / domain 均返回合法 SVG，非法 target 返回 400 ----
        qr_lan = await self.http.get("/api/join/qr.svg?target=lan")
        self.assertEqual(qr_lan.status_code, 200)
        self.assertTrue(qr_lan.headers["content-type"].startswith("image/svg+xml"))
        self.assertTrue(qr_lan.text.startswith("<svg "), qr_lan.text[:80])
        self.assertIn('<path d="M', qr_lan.text)
        self.assertIn("</svg>", qr_lan.text)
        view_box = re.search(r'viewBox="0 0 (\d+) \1"', qr_lan.text)
        self.assertIsNotNone(view_box)
        self.assertIn(f'width="{view_box.group(1)}"', qr_lan.text)
        qr_domain = await self.http.get("/api/join/qr.svg?target=domain")
        self.assertEqual(qr_domain.status_code, 200)
        self.assertTrue(qr_domain.text.startswith("<svg "))
        self.assertNotEqual(qr_domain.text, qr_lan.text)  # 两种地址生成的矩阵不同
        self.assertEqual((await self.http.get("/api/join/qr.svg?target=other")).status_code, 400)
        self.assertEqual((await self.http.get("/api/join/qr.svg")).status_code, 200)  # 默认 target=lan

        # ---- WS init 携带 join 信息，供前端直接渲染二维码 ----
        client = await self.new_client("join-0001", "扫码测试", "join")
        init = await client.expect_type("init")
        self.assertEqual(init["join"]["lan_url"], expected_lan)
        self.assertEqual(init["join"]["domain_url"], expected_domain)
        self.assertEqual(init["join"]["recommended_url"], expected_local)
        self.assertFalse(init["join"]["lan_available"])
        await client.expect_type("presence")

        # ---- 上传图片/视频/音频/普通文件：MIME 补全 + inline 预览 + Range ----
        png_bytes = base64.b64decode(
            "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
        )
        cases = [
            ("图片示例.png", png_bytes, "image/png", "image/png"),
            (
                "视频片段.mp4",
                b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom",
                "application/octet-stream",
                "video/mp4",
            ),
            (
                "语音备忘.mp3",
                b"ID3\x04\x00\x00\x00\x00\x00\x00fake-mp3-frame",
                "application/octet-stream",
                "audio/mpeg",
            ),
            ("录音.wav", b"RIFF\x24\x00\x00\x00WAVEfmt ", "audio/wav", "audio/wav"),
            ("普通文件.bin", b"\x00\x01\x02\x03", "application/octet-stream", "application/octet-stream"),
        ]
        uploaded: list[tuple[dict, bytes, str]] = []
        for file_name, payload, declared_mime, expected_mime in cases:
            upload = await self.http.post(
                "/api/upload",
                files={"file": (file_name, payload, declared_mime)},
                data={"from_id": "join-0001", "from_name": "扫码测试"},
            )
            self.assertEqual(upload.status_code, 200, upload.text)
            message = upload.json()["message"]
            self.assertEqual(message["file_name"], file_name)
            self.assertEqual(message["mime"], expected_mime, file_name)
            uploaded.append((message, payload, expected_mime))
            await client.expect(
                lambda m: m.get("type") == "message" and m["message"]["id"] == message["id"]
            )

        # 落盘的 JSONL 中 MIME 已按扩展名补全（供重启后回放/预览）
        stored = {r["file_name"]: r["mime"] for r in self.read_jsonl() if r["type"] == "file"}
        self.assertEqual(stored["图片示例.png"], "image/png")
        self.assertEqual(stored["视频片段.mp4"], "video/mp4")
        self.assertEqual(stored["语音备忘.mp3"], "audio/mpeg")
        self.assertEqual(stored["普通文件.bin"], "application/octet-stream")

        for message, payload, expected_mime in uploaded:
            if message["file_name"] == "普通文件.bin":
                continue
            inline = await self.http.get(message["download_url"] + "?inline=1")
            self.assertEqual(inline.status_code, 200, message["file_name"])
            self.assertEqual(inline.content, payload)
            self.assertIn(expected_mime, inline.headers["content-type"])
            disposition = inline.headers["content-disposition"].lower()
            self.assertIn("inline", disposition)
            self.assertIn("utf-8''", disposition)
            self.assertEqual(inline.headers.get("content-security-policy"), "sandbox")

        # 默认下载仍是 attachment（下载按钮行为不变）
        png_message = uploaded[0][0]
        attachment = await self.http.get(png_message["download_url"])
        self.assertEqual(attachment.status_code, 200)
        self.assertIn("attachment", attachment.headers["content-disposition"].lower())
        self.assertEqual(attachment.content, png_bytes)
        generic = await self.http.get(uploaded[-1][0]["download_url"])
        self.assertEqual(generic.status_code, 200)
        self.assertIn("application/octet-stream", generic.headers["content-type"])

        # 视频/音频拖动播放依赖的 Range 请求
        ranged = await self.http.get(
            png_message["download_url"] + "?inline=1", headers={"Range": "bytes=0-7"}
        )
        self.assertEqual(ranged.status_code, 206)
        self.assertEqual(ranged.content, png_bytes[:8])
        self.assertEqual(ranged.headers["content-range"], f"bytes 0-7/{len(png_bytes)}")
        self.assertEqual(ranged.headers.get("accept-ranges"), "bytes")

        # inline 预览不会创建额外消息，未知文件仍为 404
        self.assertEqual(len(self.read_jsonl()), len(cases))
        self.assertEqual(
            (await self.http.get("/api/files/" + "0" * 32 + "?inline=1")).status_code, 404
        )

    def test_domain_without_port_urls(self) -> None:
        # 纯函数校验：端口为默认 80 时对外地址省略端口，实现“单域名直接访问”
        if str(ROOT) not in sys.path:
            sys.path.insert(0, str(ROOT))
        import server as lanchat_server

        self.assertEqual(lanchat_server.format_http_url("lanchat.local", 80), "http://lanchat.local")
        self.assertEqual(lanchat_server.format_http_url("192.168.1.2", 80), "http://192.168.1.2")
        self.assertEqual(lanchat_server.format_http_url("localhost", 80), "http://localhost")
        self.assertEqual(
            lanchat_server.format_http_url("lanchat.local", 8080), "http://lanchat.local:8080"
        )

        settings_80 = lanchat_server.Settings(
            port=80, hostname="lanchat.local", lan_ip="192.168.1.2"
        )
        info = lanchat_server.build_join_info(settings_80, None)
        self.assertEqual(info["lan_url"], "http://192.168.1.2")
        self.assertEqual(info["domain_url"], "http://lanchat.local")
        self.assertEqual(info["local_url"], "http://localhost")
        self.assertEqual(info["recommended_url"], "http://192.168.1.2")
        self.assertEqual(info["port"], 80)

        settings_fallback = lanchat_server.Settings(
            port=51234, hostname="lanchat.local", lan_ip="192.168.1.2"
        )
        fallback = lanchat_server.build_join_info(settings_fallback, None)
        self.assertEqual(fallback["domain_url"], "http://lanchat.local:51234")
        self.assertEqual(fallback["lan_url"], "http://192.168.1.2:51234")

        # 未传 --port 时 parse_args 返回 None（走“优先 80、被占用自动降级”策略）；--port 0 则保持显式 0
        old_argv, old_env = sys.argv, os.environ.pop("LANCHAT_PORT", None)
        try:
            sys.argv = ["server.py"]
            self.assertIsNone(lanchat_server.parse_args().port)
            sys.argv = ["server.py", "--port", "0"]
            self.assertEqual(lanchat_server.parse_args().port, 0)
            sys.argv = ["server.py", "--port", "8080"]
            self.assertEqual(lanchat_server.parse_args().port, 8080)
        finally:
            sys.argv = old_argv
            if old_env is not None:
                os.environ["LANCHAT_PORT"] = old_env


if __name__ == "__main__":
    unittest.main(verbosity=2)
