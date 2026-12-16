"""网页图片候选提取、工作区下载和把工作区图片发回群里的测试。"""
from __future__ import annotations

import asyncio
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from maodou.agent import AGENT_TOOLS, AgentContext, _execute_tool
from maodou.bot import MaodouClient, _looks_like_execution_request
from maodou.llm import INTENT_SYSTEM_PROMPT
from maodou.store import ChatStore
from maodou.tools import extract_page_image_candidates, fetch_page_images
from maodou.workspace import WorkspaceImageReply, WorkspaceService


GROUP = "group-image-test"
PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
PAGE_HTML = """
<html><head><title>酷拉 - 图鉴</title>
<meta property="og:image" content="https://cdn.example.com/og/kula.jpg">
</head><body>
<img src="/icons/nav.png" alt="图标" width="24" height="24">
<img data-src="https://cdn.example.com/assets/icon-close.svg" alt="">
<img src="https://cdn.example.com/assets/kula.webp" alt="酷拉" width="512" height="512">
<img srcset="https://cdn.example.com/a/kula-256.png 256w, https://cdn.example.com/a/kula-512.png 512w" alt="酷拉立绘">
<img src="data:image/gif;base64,AAAA" alt="酷拉">
</body></html>
"""


def _settings(root: Path):
    return SimpleNamespace(
        workspace_enabled=True,
        workspace_root=str(root),
        workspace_mode="write",
        workspace_exec_user="",
        workspace_allowed_openids=frozenset(),
        workspace_command_timeout_seconds=10,
        workspace_job_timeout_seconds=30,
        workspace_max_jobs=2,
        workspace_max_read_chars=12000,
        workspace_max_write_chars=200000,
        workspace_max_download_bytes=10 * 1024 * 1024,
        workspace_max_log_chars=50000,
        workspace_max_schedules=20,
        timezone="Asia/Shanghai",
        reply_chunk_chars=900,
        face_tags=False,
        stickers_enabled=False,
        sticker_dir="",
    )


class PageImageTests(unittest.TestCase):
    def test_extract_ranks_relevant_images_and_resolves_urls(self) -> None:
        candidates = extract_page_image_candidates(
            PAGE_HTML, "https://example.com/creature/kula", query="酷拉", limit=5
        )
        urls = [item["image_url"] for item in candidates]
        self.assertTrue(urls)
        self.assertIn("https://cdn.example.com/og/kula.jpg", urls)
        self.assertIn("https://cdn.example.com/assets/kula.webp", urls)
        self.assertIn("https://cdn.example.com/a/kula-512.png", urls)
        self.assertTrue(
            any(item.get("width") == 512 and item.get("height") == 512 for item in candidates)
        )
        self.assertFalse(any(url.startswith("data:") for url in urls))
        self.assertFalse(any(url.endswith(".svg") for url in urls))
        self.assertEqual(len(urls), len(set(urls)))
        self.assertEqual(candidates[0]["image_url"], "https://cdn.example.com/og/kula.jpg")

    def test_fetch_page_images_formats_candidates(self) -> None:
        async def fake_download(url, *, max_bytes, timeout):
            return PAGE_HTML.encode("utf-8"), "text/html; charset=utf-8", url

        with mock.patch("maodou.tools.download_url_bytes", new=fake_download):
            result = asyncio.run(
                fetch_page_images(
                    "https://example.com/creature/kula", query="酷拉", limit=4
                )
            )
        self.assertTrue(result.ok, result.error)
        self.assertIn("酷拉", result.output)
        self.assertTrue(result.data)
        self.assertEqual(result.data[0]["source_page"], "https://example.com/creature/kula")


class WorkspaceImageToolTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "workspace"
        self.store = ChatStore(str(Path(self.tmp.name) / "test.sqlite3"))
        self.settings = _settings(self.root)
        self.workspace = WorkspaceService(self.settings, self.store)

    def tearDown(self) -> None:
        self.store.close()
        self.tmp.cleanup()

    def _ctx(self) -> AgentContext:
        return AgentContext(
            model="deepseek-flash",
            store=self.store,
            group_openid=GROUP,
            requester_openid="u1",
            requester_name="CL",
            workspace=self.workspace,
        )

    def test_download_file_writes_image_and_guesses_extension(self) -> None:
        async def fake_download(url, *, max_bytes, timeout):
            return PNG_BYTES, "application/octet-stream", "https://cdn.example.com/pic"

        with mock.patch("maodou.workspace.download_url_bytes", new=fake_download):
            result = asyncio.run(
                self.workspace.download_file(
                    group_openid=GROUP,
                    url="https://cdn.example.com/pic",
                    path="images/kula",
                    requester_openid="u1",
                )
            )
        self.assertTrue(result.is_image)
        self.assertEqual(result.content_type, "image/png")
        self.assertEqual(result.relative_path, "images/kula.png")
        saved = self.workspace._group_dir(GROUP) / "images/kula.png"
        self.assertEqual(saved.read_bytes(), PNG_BYTES)

    def test_send_image_tool_marks_pending_image_and_rejects_non_image(self) -> None:
        self.workspace.write_text(
            GROUP, "notes.txt", "not an image", requester_openid="u1"
        )
        bad = asyncio.run(
            _execute_tool(
                "workspace_send_image", {"path": "notes.txt"}, self._ctx()
            )
        )
        self.assertIn("不是可发送的图片", bad)

        self.workspace._group_dir(GROUP).joinpath("images").mkdir(
            parents=True, exist_ok=True
        )
        self.workspace._group_dir(GROUP).joinpath("images/kula.png").write_bytes(PNG_BYTES)
        ctx = self._ctx()
        good = asyncio.run(
            _execute_tool(
                "workspace_send_image", {"path": "images/kula.png"}, ctx
            )
        )
        self.assertIn("加入本轮待发送图片", good)
        self.assertTrue(ctx.pending_image.endswith("kula.png"))
        again = asyncio.run(
            _execute_tool(
                "workspace_send_image", {"path": "images/kula.png"}, ctx
            )
        )
        self.assertIn("只能发送一张", again)

    def test_send_reply_posts_text_then_workspace_image(self) -> None:
        image = self.workspace._group_dir(GROUP) / "kula.png"
        image.write_bytes(PNG_BYTES)

        async def scenario():
            client = MaodouClient(
                settings=self.settings, store=self.store, llm=SimpleNamespace()
            )
            sent: list[dict] = []
            uploads: list = []

            class FakeAPI:
                async def post_group_message(self, **kwargs):
                    sent.append(kwargs)

            client.api = FakeAPI()

            async def fake_upload(group_openid, sticker):
                uploads.append(sticker)
                return "FILE_INFO"

            client._upload_group_image = fake_upload
            message = SimpleNamespace(group_openid=GROUP, id="m-1")
            ok = await client._send_reply(
                message,
                WorkspaceImageReply("给你找到啦", str(image)),
                1,
                "GROUP_MESSAGE_CREATE:REPLY",
            )
            return ok, sent, uploads

        ok, sent, uploads = asyncio.run(scenario())
        self.assertTrue(ok)
        self.assertEqual(len(uploads), 1)
        self.assertEqual(uploads[0].name, "kula.png")
        self.assertEqual(sent[0]["msg_seq"], 1)
        self.assertEqual(sent[0]["content"], "给你找到啦")
        self.assertEqual(sent[1]["msg_seq"], 2)
        self.assertEqual(sent[1]["msg_type"], 7)
        self.assertEqual(sent[1]["media"], {"file_info": "FILE_INFO"})


class NewToolAndPromptTests(unittest.TestCase):
    def test_tools_are_registered(self) -> None:
        names = {item["function"]["name"] for item in AGENT_TOOLS}
        for name in (
            "web_page_images",
            "workspace_download",
            "workspace_send_image",
        ):
            self.assertIn(name, names)

    def test_intent_prompt_prioritises_real_execution(self) -> None:
        self.assertIn("判断优先级", INTENT_SYSTEM_PROMPT)
        self.assertIn("你现在看你的工作区", INTENT_SYSTEM_PROMPT)
        self.assertIn("web_page_images", INTENT_SYSTEM_PROMPT)

    def test_execution_like_requests_are_promoted_over_chat(self) -> None:
        for text in (
            "你可以自己看到你自己的代码不，刚刚更新的",
            "那应该是因为你的工作区是隔离的？对不对",
            "不是，你现在看你的工作区",
            "你去网上找一张洛克王国酷拉的图片，发群里",
            "帮我发一张图片",
        ):
            self.assertTrue(_looks_like_execution_request(text), text)
        for text in ("今天好累啊", "哈哈哈笑死我了", "晚安", "这毛豆这次总结咋这么多表情"):
            self.assertFalse(_looks_like_execution_request(text), text)


if __name__ == "__main__":
    unittest.main()
