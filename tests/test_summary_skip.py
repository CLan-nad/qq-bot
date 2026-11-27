"""摘要批次失败后必须推进游标，不能每 5 分钟重试同一批。"""

from __future__ import annotations

import asyncio
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from maodou.bot import MaodouClient
from maodou.llm import is_content_inspection_error
from maodou.store import ChatStore

GROUP = "group-a"
OTHER = "group-b"


class InspectionErrorTests(unittest.TestCase):
    def test_recognizes_provider_message(self) -> None:
        exc = Exception(
            "Error code: 400 - data_inspection_failed: "
            "Input text may contain inappropriate content"
        )
        self.assertTrue(is_content_inspection_error(exc))

    def test_plain_bad_request_is_not_inspection(self) -> None:
        self.assertFalse(
            is_content_inspection_error(Exception("Error code: 400 - invalid parameter"))
        )


class SkipCursorTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.store = ChatStore(str(Path(self.tmp.name) / "skip.sqlite3"))

    def tearDown(self) -> None:
        self.store.close()
        self.tmp.cleanup()

    def _save(self, group: str, content: str, minute: int = 0) -> None:
        self.store.save_message(
            message_id=f"{group}-{content}",
            msg_seq="",
            group_openid=group,
            member_openid="openid-cl",
            username="CL",
            role="member",
            content=content,
            timestamp=f"2026-11-18T12:{minute:02d}:00+08:00",
            source="GROUP_MESSAGE_CREATE",
            raw={},
        )

    def test_skip_advances_cursor(self) -> None:
        for i in range(3):
            self._save(GROUP, f"m{i}", i)
        batch = self.store.pending_memory_batch(GROUP, min_messages=3)
        self.assertIsNotNone(batch)
        self.store.skip_memory_batch(
            group_openid=GROUP,
            start_row_id=batch.start_row_id,
            end_row_id=batch.end_row_id,
            reason="content_inspection",
        )
        self.assertIsNone(self.store.pending_memory_batch(GROUP, min_messages=3))
        self.assertEqual(self.store.conversation_summaries(GROUP), [])

    def test_skip_is_idempotent(self) -> None:
        for i in range(3):
            self._save(GROUP, f"m{i}", i)
        batch = self.store.pending_memory_batch(GROUP, min_messages=3)
        for _ in range(2):
            self.store.skip_memory_batch(
                group_openid=GROUP,
                start_row_id=batch.start_row_id,
                end_row_id=batch.end_row_id,
                reason="empty_summary",
            )
        self.assertIsNone(self.store.pending_memory_batch(GROUP, min_messages=3))

    def test_end_row_id_uses_real_last_row(self) -> None:
        # row_id 是全局自增，两个群的记录交错时，end 不能按 start+条数-1 算。
        self._save(OTHER, "x0", 0)
        self._save(GROUP, "a0", 1)
        self._save(OTHER, "x1", 2)
        self._save(GROUP, "a1", 3)
        self._save(OTHER, "x2", 4)
        self._save(GROUP, "a2", 5)
        batch = self.store.pending_memory_batch(GROUP, min_messages=3)
        self.assertEqual(len(batch.messages), 3)
        self.assertEqual(batch.end_row_id, batch.messages[-1].row_id)
        self.assertGreater(batch.end_row_id, batch.start_row_id + 2)


class CompactMemoriesTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.store = ChatStore(str(Path(self.tmp.name) / "compact.sqlite3"))
        self.loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self.loop)
        for i in range(3):
            self.store.save_message(
                message_id=f"m{i}",
                msg_seq="",
                group_openid=GROUP,
                member_openid="openid-cl",
                username="CL",
                role="member",
                content=f"消息{i}",
                timestamp=f"2026-11-18T12:0{i}:00+08:00",
                source="GROUP_MESSAGE_CREATE",
                raw={},
            )

    def tearDown(self) -> None:
        self.store.close()
        self.tmp.cleanup()
        asyncio.set_event_loop(None)
        self.loop.close()

    def _client(self, handler) -> MaodouClient:
        settings = SimpleNamespace(
            timezone="Asia/Shanghai",
            max_context_chars=4000,
            memory_batch_messages=3,
        )
        return MaodouClient(
            settings=settings,
            store=self.store,
            llm=SimpleNamespace(process_memory_batch=handler),
        )

    def test_inspection_error_skips_batch(self) -> None:
        async def handler(_context: str) -> dict:
            raise Exception("Error code: 400 - data_inspection_failed")

        client = self._client(handler)
        self.loop.run_until_complete(client._compact_memories())
        self.assertIsNone(self.store.pending_memory_batch(GROUP, min_messages=3))

    def test_empty_summary_skips_batch(self) -> None:
        async def handler(_context: str) -> dict:
            return {"summary": ""}

        client = self._client(handler)
        self.loop.run_until_complete(client._compact_memories())
        self.assertIsNone(self.store.pending_memory_batch(GROUP, min_messages=3))

    def test_other_error_still_raises(self) -> None:
        async def handler(_context: str) -> dict:
            raise RuntimeError("network down")

        client = self._client(handler)
        with self.assertRaises(RuntimeError):
            self.loop.run_until_complete(client._compact_memories())


if __name__ == "__main__":
    unittest.main()
