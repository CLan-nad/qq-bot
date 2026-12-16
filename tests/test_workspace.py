"""通用工作区：路径边界、文件操作、命令执行、后台作业与定时命令。"""
from __future__ import annotations

import asyncio
import os
import sys
import tempfile
import time
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from maodou.agent import AgentContext, _execute_tool
from maodou.bot import MaodouClient
from maodou.store import ChatStore
from maodou.workspace import WorkspaceError, WorkspaceService


GROUP = "group-workspace-test"
OTHER_GROUP = "group-workspace-other"
NOW = datetime(2026, 10, 14, 15, 0, tzinfo=ZoneInfo("Asia/Shanghai"))


def _settings(root: Path, **overrides):
    values = dict(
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
        workspace_max_log_chars=50000,
        workspace_max_schedules=20,
        timezone="Asia/Shanghai",
        reply_chunk_chars=900,
        face_tags=False,
        stickers_enabled=False,
        sticker_dir="",
    )
    values.update(overrides)
    return SimpleNamespace(**values)


async def _wait_job(store: ChatStore, job_id: int, timeout: float = 15.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        job = store.get_workspace_job(job_id)
        if job is not None and job.status not in {"queued", "running"}:
            return job
        await asyncio.sleep(0.05)
    raise AssertionError(f"job #{job_id} did not finish within {timeout}s")


class WorkspaceTestBase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "workspace"
        self.store = ChatStore(str(Path(self.tmp.name) / "test.sqlite3"))
        self.settings = _settings(self.root)
        self.workspace = WorkspaceService(self.settings, self.store)

    def tearDown(self) -> None:
        self.store.close()
        self.tmp.cleanup()


class WorkspaceFileTests(WorkspaceTestBase):
    def test_write_read_list_move_delete(self) -> None:
        self.workspace.write_text(
            GROUP, "notes/hello.txt", "第一行\n第二行\n", requester_openid="u1"
        )
        text = self.workspace.read_text(GROUP, "notes/hello.txt")
        self.assertIn("1 | 第一行", text)
        self.assertIn("2 | 第二行", text)
        listing = self.workspace.list_files(GROUP, recursive=True)
        self.assertIn("notes/hello.txt", listing)

        self.workspace.write_text(
            GROUP, "notes/hello.txt", "third\n", requester_openid="u1", append=True
        )
        self.assertIn("third", self.workspace.read_text(GROUP, "notes/hello.txt"))

        self.workspace.move_path(
            GROUP, "notes/hello.txt", "archive/hi.txt", requester_openid="u1"
        )
        self.workspace.delete_path(GROUP, "archive/hi.txt", requester_openid="u1")
        self.assertNotIn(
            "archive/hi.txt", self.workspace.list_files(GROUP, recursive=True)
        )
        self.workspace.delete_path(
            GROUP, "archive", requester_openid="u1", recursive=True
        )
        self.assertNotIn("archive", self.workspace.list_files(GROUP))

    def test_paths_cannot_escape_the_group_workspace(self) -> None:
        with self.assertRaises(WorkspaceError):
            self.workspace.write_text(
                GROUP, "../escape.txt", "x", requester_openid="u1"
            )
        with self.assertRaises(WorkspaceError):
            self.workspace.write_text(
                GROUP, "/tmp/escape.txt", "x", requester_openid="u1"
            )
        with self.assertRaises(WorkspaceError):
            self.workspace.read_text(GROUP, "../escape.txt")
        self.assertFalse((Path(self.tmp.name) / "escape.txt").exists())

    def test_symlink_cannot_escape_the_workspace(self) -> None:
        outside = Path(self.tmp.name) / "outside"
        outside.mkdir()
        (outside / "secret.txt").write_text("do not read", encoding="utf-8")
        link = self.workspace._group_dir(GROUP) / "link"
        try:
            os.symlink(outside, link, target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("当前环境不允许创建目录符号链接")
        with self.assertRaises(WorkspaceError):
            self.workspace.read_text(GROUP, "link/secret.txt")

    def test_groups_are_isolated(self) -> None:
        self.workspace.write_text(
            GROUP, "mine.txt", "group one", requester_openid="u1"
        )
        self.assertNotIn(
            "mine.txt", self.workspace.list_files(OTHER_GROUP, recursive=True)
        )
        with self.assertRaises(WorkspaceError):
            self.workspace.read_text(OTHER_GROUP, "mine.txt")
        with self.assertRaises(WorkspaceError):
            self.workspace.read_text(GROUP, "../" + self.workspace._group_dir(OTHER_GROUP).name + "/mine.txt")

    def test_binary_and_oversized_content_are_rejected(self) -> None:
        with self.assertRaises(WorkspaceError):
            self.workspace.write_text(
                GROUP, "bad.bin", "a\x00b", requester_openid="u1"
            )
        self.workspace.write_text(GROUP, "empty.txt", "", requester_openid="u1")
        self.assertIn("空文件", self.workspace.read_text(GROUP, "empty.txt"))
        binary = self.workspace._group_dir(GROUP) / "raw.bin"
        binary.write_bytes(b"abc\x00def")
        with self.assertRaises(WorkspaceError):
            self.workspace.read_text(GROUP, "raw.bin")
        self.settings.workspace_max_write_chars = 1000
        with self.assertRaises(WorkspaceError):
            self.workspace.write_text(
                GROUP, "big.txt", "x" * 1001, requester_openid="u1"
            )

    def test_readonly_mode_and_operator_allowlist(self) -> None:
        self.workspace.write_text(GROUP, "a.txt", "ok", requester_openid="u1")
        self.workspace.mode = "readonly"
        with self.assertRaises(WorkspaceError):
            self.workspace.write_text(
                GROUP, "b.txt", "no", requester_openid="u1"
            )
        self.assertIn("a.txt", self.workspace.list_files(GROUP))

        self.workspace.mode = "write"
        self.workspace.allowed_openids = frozenset({"u1"})
        with self.assertRaises(WorkspaceError):
            self.workspace.write_text(
                GROUP, "b.txt", "no", requester_openid="someone-else"
            )
        self.workspace.write_text(GROUP, "b.txt", "yes", requester_openid="u1")
        self.assertIn(
            "b.txt",
            self.workspace.read_text(GROUP, "b.txt", requester_openid="u1"),
        )
        with self.assertRaises(WorkspaceError):
            self.workspace.read_text(
                GROUP, "b.txt", requester_openid="someone-else"
            )
        with self.assertRaises(WorkspaceError):
            self.workspace.list_files(GROUP, requester_openid="someone-else")

    def test_delete_non_empty_directory_requires_recursive(self) -> None:
        self.workspace.write_text(GROUP, "dir/file.txt", "x", requester_openid="u1")
        with self.assertRaises(WorkspaceError):
            self.workspace.delete_path(GROUP, "dir", requester_openid="u1")
        self.workspace.delete_path(
            GROUP, "dir", requester_openid="u1", recursive=True
        )
        self.assertNotIn("dir", self.workspace.list_files(GROUP))


class WorkspaceCommandTests(WorkspaceTestBase):
    def _run(self, command: str, **kwargs):
        return asyncio.run(
            self.workspace.run_command(
                group_openid=GROUP,
                command=command,
                requester_openid="u1",
                **kwargs,
            )
        )

    def test_command_runs_in_workspace_with_clean_environment(self) -> None:
        self.workspace.write_text(
            GROUP,
            "probe.py",
            (
                "import os\n"
                "print('secret=' + str(os.environ.get('MAODOU_WORKSPACE_SECRET', 'missing')))\n"
                "print('cwd=' + os.getcwd())\n"
                "print('arg=' + ' '.join(__import__('sys').argv[1:]))\n"
            ),
            requester_openid="u1",
        )
        old = os.environ.get("MAODOU_WORKSPACE_SECRET")
        os.environ["MAODOU_WORKSPACE_SECRET"] = "should-not-leak"
        try:
            result = self._run(f'"{sys.executable}" probe.py hello')
        finally:
            if old is None:
                os.environ.pop("MAODOU_WORKSPACE_SECRET", None)
            else:
                os.environ["MAODOU_WORKSPACE_SECRET"] = old
        self.assertTrue(result.ok, result)
        self.assertEqual(result.exit_code, 0)
        self.assertIn("secret=missing", result.output)
        self.assertIn("arg=hello", result.output)
        self.assertIn("cwd=", result.output)
        self.assertIn(self.workspace._group_dir(GROUP).name, result.output.replace("\\", "/"))

    def test_nonzero_exit_code_and_output_are_returned(self) -> None:
        self.workspace.write_text(
            GROUP,
            "fail.py",
            "print('oops')\nraise SystemExit(3)\n",
            requester_openid="u1",
        )
        result = self._run(f'"{sys.executable}" fail.py')
        self.assertFalse(result.ok)
        self.assertEqual(result.exit_code, 3)
        self.assertIn("oops", result.output)

    def test_timeout_kills_the_process(self) -> None:
        self.workspace.write_text(
            GROUP,
            "slow.py",
            "import time\nprint('started', flush=True)\ntime.sleep(10)\n",
            requester_openid="u1",
        )
        started = time.monotonic()
        result = self._run(f'"{sys.executable}" slow.py', timeout_seconds=1)
        elapsed = time.monotonic() - started
        self.assertTrue(result.timed_out)
        self.assertIn("超过 1 秒", result.error)
        self.assertLess(elapsed, 8.0)

    def test_command_requires_write_permission(self) -> None:
        self.workspace.mode = "readonly"
        with self.assertRaises(WorkspaceError):
            self._run("echo no")
        self.workspace.mode = "write"
        self.workspace.allowed_openids = frozenset({"owner"})
        with self.assertRaises(WorkspaceError):
            asyncio.run(
                self.workspace.run_command(
                    group_openid=GROUP,
                    command="echo no",
                    requester_openid="other",
                )
            )


class WorkspaceJobTests(WorkspaceTestBase):
    def test_background_job_finishes_and_notifies(self) -> None:
        events: list = []

        async def notifier(job):
            events.append(job)

        self.workspace.set_notifier(notifier)

        async def scenario():
            job = await self.workspace.start_job(
                group_openid=GROUP,
                command="echo hello-job",
                requester_openid="u1",
                requester_name="CL",
                title="测试作业",
            )
            finished = await _wait_job(self.store, job.id)
            await asyncio.sleep(0.05)
            return finished

        finished = asyncio.run(scenario())
        self.assertEqual(finished.status, "done", finished)
        self.assertEqual(finished.exit_code, 0)
        self.assertIn("hello-job", finished.output)
        self.assertEqual(finished.title, "测试作业")
        self.assertTrue(finished.notified)
        self.assertEqual([job.id for job in events], [finished.id])
        logs = self.workspace.job_logs(GROUP, finished.id)
        self.assertIn("hello-job", logs)
        self.assertIn("已完成", logs)

    def test_failed_job_records_exit_code_and_error(self) -> None:
        self.workspace.write_text(
            GROUP,
            "fail.py",
            "print('broken')\nraise SystemExit(4)\n",
            requester_openid="u1",
        )

        async def scenario():
            job = await self.workspace.start_job(
                group_openid=GROUP,
                command=f'"{sys.executable}" fail.py',
                requester_openid="u1",
            )
            return await _wait_job(self.store, job.id)

        finished = asyncio.run(scenario())
        self.assertEqual(finished.status, "failed")
        self.assertEqual(finished.exit_code, 4)
        self.assertIn("退出码 4", finished.error)
        self.assertIn("broken", finished.output)

    def test_cancel_job(self) -> None:
        self.workspace.write_text(
            GROUP,
            "sleep.py",
            "import time\nprint('sleeping', flush=True)\ntime.sleep(30)\n",
            requester_openid="u1",
        )

        async def scenario():
            job = await self.workspace.start_job(
                group_openid=GROUP,
                command=f'"{sys.executable}" sleep.py',
                requester_openid="u1",
            )
            for _ in range(100):
                current = self.store.get_workspace_job(job.id)
                if current and current.status == "running" and current.started_at:
                    break
                await asyncio.sleep(0.05)
            await asyncio.sleep(0.2)
            await self.workspace.cancel_job(
                group_openid=GROUP, job_id=job.id, requester_openid="u1"
            )
            return await _wait_job(self.store, job.id)

        finished = asyncio.run(scenario())
        self.assertEqual(finished.status, "cancelled", finished)
        self.assertIn("取消", finished.error)

    def test_job_timeout(self) -> None:
        self.workspace.write_text(
            GROUP,
            "sleep.py",
            "import time\ntime.sleep(20)\n",
            requester_openid="u1",
        )

        async def scenario():
            job = await self.workspace.start_job(
                group_openid=GROUP,
                command=f'"{sys.executable}" sleep.py',
                requester_openid="u1",
                timeout_seconds=1,
            )
            return await _wait_job(self.store, job.id)

        started = time.monotonic()
        finished = asyncio.run(scenario())
        self.assertEqual(finished.status, "timeout")
        self.assertIn("超过 1 秒", finished.error)
        self.assertLess(time.monotonic() - started, 12.0)

    def test_max_concurrent_jobs_rejects_extra_starts(self) -> None:
        self.settings.workspace_max_jobs = 1
        self.workspace.write_text(
            GROUP,
            "sleep.py",
            "import time\ntime.sleep(20)\n",
            requester_openid="u1",
        )

        async def scenario():
            first = await self.workspace.start_job(
                group_openid=GROUP,
                command=f'"{sys.executable}" sleep.py',
                requester_openid="u1",
                timeout_seconds=1,
            )
            with self.assertRaises(WorkspaceError):
                await self.workspace.start_job(
                    group_openid=GROUP,
                    command="echo second",
                    requester_openid="u1",
                )
            return await _wait_job(self.store, first.id)

        finished = asyncio.run(scenario())
        self.assertEqual(finished.status, "timeout")

    def test_unfinished_jobs_become_interrupted_after_restart(self) -> None:
        stale = self.store.create_workspace_job(
            group_openid=GROUP,
            command="sleep 99",
            requester_openid="u1",
            status="running",
        )
        restarted = WorkspaceService(self.settings, self.store)
        reloaded = self.store.get_workspace_job(stale.id)
        self.assertEqual(reloaded.status, "interrupted")
        self.assertIn("重启", reloaded.error)
        self.assertEqual(restarted.describe_job(reloaded).split()[1], "[已中断]")

    def test_failed_notification_is_retried_later(self) -> None:
        calls: list[int] = []

        async def notifier(job):
            calls.append(job.id)
            return len(calls) > 1

        self.workspace.set_notifier(notifier)

        async def scenario():
            job = await self.workspace.start_job(
                group_openid=GROUP,
                command="echo retry-me",
                requester_openid="u1",
            )
            finished = await _wait_job(self.store, job.id)
            await asyncio.sleep(0.05)
            self.assertFalse(finished.notified)
            await self.workspace.notify_pending_jobs()
            return self.store.get_workspace_job(job.id)

        finished = asyncio.run(scenario())
        self.assertTrue(finished.notified)
        self.assertEqual(len(calls), 2)


class WorkspaceToolAndScheduleTests(WorkspaceTestBase):
    def _ctx(self, requester: str = "u1") -> AgentContext:
        return AgentContext(
            model="deepseek-flash",
            store=self.store,
            group_openid=GROUP,
            requester_openid=requester,
            requester_name="CL",
            now=NOW,
            workspace=self.workspace,
        )

    def test_tool_dispatch_writes_reads_and_audits(self) -> None:
        result = asyncio.run(
            _execute_tool(
                "workspace_write",
                {"path": "todo.txt", "content": "one\ntwo\n"},
                self._ctx(),
            )
        )
        self.assertIn("已写入", result)
        read = asyncio.run(
            _execute_tool("workspace_read", {"path": "todo.txt"}, self._ctx())
        )
        self.assertIn("one", read)
        audits = self.store.recent_workspace_audits(GROUP)
        self.assertEqual(audits[0].action, "workspace_read")
        self.assertEqual(audits[0].status, "ok")
        self.assertEqual(audits[1].action, "workspace_write")

    def test_tool_denial_is_returned_and_audited(self) -> None:
        self.workspace.allowed_openids = frozenset({"owner"})
        self.workspace.write_text(
            GROUP, "x.txt", "secret", requester_openid="owner"
        )
        read = asyncio.run(
            _execute_tool(
                "workspace_read", {"path": "x.txt"}, self._ctx("not-owner")
            )
        )
        self.assertIn("没有工作区权限", read)
        self.assertNotIn("secret", read)
        result = asyncio.run(
            _execute_tool(
                "workspace_write",
                {"path": "x.txt", "content": "no"},
                self._ctx("not-owner"),
            )
        )
        self.assertIn("没有工作区权限", result)
        audit = self.store.recent_workspace_audits(GROUP)[0]
        self.assertEqual(audit.status, "error")
        self.assertIn("权限", audit.detail)

    def test_tool_dispatch_run_and_jobs(self) -> None:
        run = asyncio.run(
            _execute_tool(
                "workspace_run", {"command": "echo sync-hello"}, self._ctx()
            )
        )
        self.assertIn("退出码：0", run)
        self.assertIn("sync-hello", run)

        async def scenario():
            started = await _execute_tool(
                "job_start",
                {"command": "echo async-hello", "title": "异步测试"},
                self._ctx(),
            )
            self.assertIn("已启动后台任务", started)
            job = self.store.recent_workspace_jobs(GROUP)[0]
            finished = await _wait_job(self.store, job.id)
            status = await _execute_tool(
                "job_status", {"job_id": job.id}, self._ctx()
            )
            logs = await _execute_tool(
                "job_logs", {"job_id": job.id}, self._ctx()
            )
            return finished, status, logs

        finished, status, logs = asyncio.run(scenario())
        self.assertEqual(finished.status, "done")
        self.assertIn("已完成", status)
        self.assertIn("async-hello", status)
        self.assertIn("async-hello", logs)

    def test_schedule_create_list_pause_resume_cancel(self) -> None:
        created = asyncio.run(
            _execute_tool(
                "schedule_job",
                {
                    "op": "create",
                    "title": "傍晚换表情包",
                    "command": "echo rotate",
                    "schedule_type": "daily",
                    "time": "16:00",
                },
                self._ctx(),
            )
        )
        self.assertIn("已创建定时命令作业", created)
        schedules = self.store.scheduled_jobs(GROUP)
        self.assertEqual(len(schedules), 1)
        schedule = schedules[0]
        self.assertEqual(schedule.next_run_at, "2026-10-14T16:00:00+08:00")
        self.assertEqual(schedule.created_by_openid, "u1")

        listed = asyncio.run(
            _execute_tool("schedule_job", {"op": "list"}, self._ctx())
        )
        self.assertIn("傍晚换表情包", listed)
        self.assertIn("每天 16:00", listed)

        paused = asyncio.run(
            _execute_tool(
                "schedule_job", {"op": "pause", "job_id": schedule.id}, self._ctx()
            )
        )
        self.assertIn("已暂停", paused)
        self.assertEqual(
            self.store.get_scheduled_job(GROUP, schedule.id).status, "paused"
        )
        resumed = asyncio.run(
            _execute_tool(
                "schedule_job", {"op": "resume", "job_id": schedule.id}, self._ctx()
            )
        )
        self.assertIn("已恢复", resumed)
        self.assertEqual(
            self.store.get_scheduled_job(GROUP, schedule.id).status, "active"
        )
        cancelled = asyncio.run(
            _execute_tool(
                "schedule_job", {"op": "cancel", "job_id": schedule.id}, self._ctx()
            )
        )
        self.assertIn("已取消", cancelled)
        self.assertEqual(
            self.store.get_scheduled_job(GROUP, schedule.id).status, "deleted"
        )
        self.assertEqual(self.store.scheduled_jobs(GROUP), [])

    def test_schedule_tool_validation(self) -> None:
        past = asyncio.run(
            _execute_tool(
                "schedule_job",
                {
                    "op": "create",
                    "command": "echo never",
                    "schedule_type": "once",
                    "datetime": "2020-01-01T00:00:00",
                },
                self._ctx(),
            )
        )
        self.assertIn("已经过去", past)
        bad_week = asyncio.run(
            _execute_tool(
                "schedule_job",
                {
                    "op": "create",
                    "command": "echo x",
                    "schedule_type": "weekly",
                    "time": "09:00",
                    "weekday": 9,
                },
                self._ctx(),
            )
        )
        self.assertIn("每周任务需要", bad_week)
        no_command = asyncio.run(
            _execute_tool(
                "schedule_job",
                {"op": "create", "schedule_type": "daily", "time": "09:00"},
                self._ctx(),
            )
        )
        self.assertIn("命令", no_command)
        self.assertEqual(self.store.scheduled_jobs(GROUP), [])

    def test_due_schedule_starts_job_and_advances_next_run(self) -> None:
        schedule = asyncio.run(
            _execute_tool(
                "schedule_job",
                {
                    "op": "create",
                    "title": "定时回声",
                    "command": "echo scheduled-run",
                    "schedule_type": "daily",
                    "time": "16:00",
                },
                self._ctx(),
            )
        )
        self.assertIn("已创建", schedule)
        schedule_row = self.store.scheduled_jobs(GROUP)[0]

        async def scenario():
            started = await self.workspace.run_due_scheduled_jobs(
                datetime(2026, 10, 14, 16, 1, tzinfo=ZoneInfo("Asia/Shanghai"))
            )
            self.assertEqual(started, 1)
            updated = self.store.get_scheduled_job(GROUP, schedule_row.id)
            job = self.store.get_workspace_job(updated.last_job_id)
            finished = await _wait_job(self.store, job.id)
            return updated, finished

        updated, finished = asyncio.run(scenario())
        self.assertEqual(updated.next_run_at, "2026-10-15T16:00:00+08:00")
        self.assertEqual(updated.last_run_at, "2026-10-14T16:01:00+08:00")
        self.assertEqual(updated.status, "active")
        self.assertEqual(updated.last_job_id, finished.id)
        self.assertEqual(finished.status, "done")
        self.assertIn("scheduled-run", finished.output)
        self.assertEqual(finished.schedule_id, schedule_row.id)

    def test_reload_runtime_tool_calls_registered_handler(self) -> None:
        calls: list[str] = []
        self.workspace.set_reload_handler(lambda: calls.append("reload") or "已重新加载测试资源。")
        result = asyncio.run(
            _execute_tool("workspace_reload_runtime", {}, self._ctx())
        )
        self.assertEqual(result, "已重新加载测试资源。")
        self.assertEqual(calls, ["reload"])
        audit = self.store.recent_workspace_audits(GROUP)[0]
        self.assertEqual(audit.action, "workspace_reload_runtime")
        self.assertEqual(audit.status, "ok")

    def test_job_and_schedule_reload_after_success_only(self) -> None:
        calls: list[str] = []
        self.workspace.set_reload_handler(lambda: calls.append("reload") or "ok")

        async def scenario():
            failed = await _execute_tool(
                "job_start",
                {
                    "command": f'"{sys.executable}" -c "import sys; sys.exit(2)"',
                    "reload_after": True,
                },
                self._ctx(),
            )
            failed_job = self.store.recent_workspace_jobs(GROUP)[0]
            await _wait_job(self.store, failed_job.id)
            await asyncio.sleep(0.05)
            self.assertEqual(calls, [])
            await _execute_tool(
                "job_start",
                {"command": "echo reload-me", "reload_after": True},
                self._ctx(),
            )
            ok_job = self.store.recent_workspace_jobs(GROUP)[0]
            await _wait_job(self.store, ok_job.id)
            await asyncio.sleep(0.05)
            return failed, ok_job

        failed, ok_job = asyncio.run(scenario())
        self.assertIn("已启动后台任务", failed)
        self.assertEqual(self.store.get_workspace_job(ok_job.id).status, "done")
        self.assertEqual(calls, ["reload"])

        async def schedule_scenario():
            created = await _execute_tool(
                "schedule_job",
                {
                    "op": "create",
                    "command": "echo schedule-reload",
                    "schedule_type": "daily",
                    "time": "16:00",
                    "reload_after": True,
                },
                self._ctx(),
            )
            self.assertIn("已创建", created)
            row = self.store.scheduled_jobs(GROUP)[0]
            self.assertTrue(row.reload_after)
            await self.workspace.run_due_scheduled_jobs(
                datetime(2026, 10, 14, 16, 1, tzinfo=ZoneInfo("Asia/Shanghai"))
            )
            updated = self.store.get_scheduled_job(GROUP, row.id)
            await _wait_job(self.store, updated.last_job_id)
            await asyncio.sleep(0.05)
            return self.store.get_workspace_job(updated.last_job_id)

        schedule_job = asyncio.run(schedule_scenario())
        self.assertTrue(schedule_job.reload_after)
        self.assertEqual(schedule_job.status, "done")
        self.assertEqual(calls, ["reload", "reload"])


class WorkspaceBotNotificationTests(WorkspaceTestBase):
    def test_finished_job_posts_group_notification(self) -> None:
        posted: list[dict] = []

        class FakeAPI:
            async def post_group_message(self, **kwargs):
                posted.append(kwargs)

        async def scenario():
            client = MaodouClient(
                settings=self.settings, store=self.store, llm=SimpleNamespace()
            )
            client.api = FakeAPI()
            job = await client.workspace.start_job(
                group_openid=GROUP,
                command="echo notify-bot",
                requester_openid="u1",
                requester_name="CL",
                title="通知测试",
            )
            finished = await _wait_job(self.store, job.id)
            for _ in range(100):
                latest = self.store.get_workspace_job(job.id)
                if latest.notified:
                    break
                await asyncio.sleep(0.05)
            return job.id, finished, self.store.get_workspace_job(job.id)

        job_id, _finished, latest = asyncio.run(scenario())
        self.assertTrue(latest.notified)
        self.assertEqual(len(posted), 1)
        content = str(posted[0].get("content") or "")
        self.assertEqual(posted[0].get("group_openid"), GROUP)
        self.assertIn(f"后台任务 #{job_id}", content)
        self.assertIn("已完成", content)
        self.assertIn("notify-bot", content)


if __name__ == "__main__":
    unittest.main()
