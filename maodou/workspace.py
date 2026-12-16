"""通用工作区：按群隔离的文件操作、命令、后台作业和定时命令。

这一层只负责“怎么安全地做”，不负责判断用户想不想做。所有变更类入口都要
调用方把 requester_openid 传进来，按 ``workspace_mode`` 和操作者白名单放行。
工作区路径由群 openid 哈希隔离；文件工具拒绝绝对路径和 ``..`` 越界。

命令执行优先在 Linux 上使用独立用户身份（由 MAODOU_WORKSPACE_EXEC_USER 指定，
setup 脚本会创建该用户和 sudo 规则）。未配置独立用户时仍可运行，但只是同一系统
用户下的工作目录，不能视为强隔离——README 里写明了这一点。
"""
from __future__ import annotations

import asyncio
import hashlib
import inspect
import logging
import os
import re
import shlex
import shutil
import signal
import stat
import uuid
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Callable
from urllib.parse import unquote, urlparse
from zoneinfo import ZoneInfo

from .images import SUPPORTED_IMAGE_TYPES, sniff_image_content_type
from .scheduling import advance_task, resolve_next_run, schedule_label
from .store import ScheduledJob, WorkspaceJob
from .tools import DownloadError, download_url_bytes


logger = logging.getLogger("maodou.workspace")

ACTIVE_JOB_STATUSES = frozenset({"queued", "running"})
TERMINAL_JOB_STATUSES = frozenset(
    {"done", "failed", "timeout", "cancelled", "interrupted"}
)
JOB_STATUS_LABELS = {
    "queued": "排队中",
    "running": "运行中",
    "done": "已完成",
    "failed": "失败",
    "timeout": "超时",
    "cancelled": "已取消",
    "interrupted": "已中断",
}
SCHEDULE_TYPES = frozenset({"once", "daily", "weekly", "yearly", "lunar_yearly"})
SCHEDULE_STATUS_LABELS = {"active": "生效中", "paused": "已暂停", "done": "已完成"}
_ANSI_ESCAPE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
_DEFAULT_PATH = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"


class WorkspaceError(Exception):
    """工作区操作失败。消息可以直接给模型/用户看。"""


@dataclass
class CommandResult:
    exit_code: int | None
    output: str
    timed_out: bool = False
    error: str = ""

    @property
    def ok(self) -> bool:
        return self.exit_code == 0 and not self.timed_out


@dataclass(frozen=True)
class DownloadResult:
    """下载到工作区的文件信息。"""

    relative_path: str
    absolute_path: str
    content_type: str
    size: int
    is_image: bool


class WorkspaceImageReply(str):
    """一条回复正文，发送层会在文字后面单独发送一张工作区图片。"""

    workspace_image_path = ""

    def __new__(cls, text: str, image_path: str) -> "WorkspaceImageReply":
        value = super().__new__(cls, text)
        value.workspace_image_path = str(image_path)
        return value


@dataclass
class _RunningJob:
    task: asyncio.Task[None] | None = None
    proc: Any = None
    cancel_requested: bool = False
    live_output: str = ""


def _group_key(group_openid: str) -> str:
    return hashlib.sha256(group_openid.encode("utf-8")).hexdigest()[:32]


def _clean_output(text: str) -> str:
    return _ANSI_ESCAPE.sub("", text or "").replace("\r\n", "\n").replace("\r", "\n")


def clip_output(text: str, max_chars: int) -> str:
    """头尾都留的截断：日志开头有上下文、结尾通常才有报错。"""
    text = text or ""
    if max_chars <= 0 or len(text) <= max_chars:
        return text
    if max_chars < 80:
        return text[:max_chars]
    head = max_chars * 2 // 5
    tail = max_chars - head
    omitted = len(text) - head - tail
    return (
        text[:head].rstrip()
        + f"\n…（中间省略 {omitted} 个字符）…\n"
        + text[-tail:].lstrip()
    )


def clean_env(cwd: Path) -> dict[str, str]:
    """子进程只拿到最小环境变量，不继承 .env / API key 等密钥。"""
    env = {
        "PATH": _DEFAULT_PATH,
        "HOME": str(cwd),
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
        "PYTHONUTF8": "1",
        "PYTHONIOENCODING": "utf-8",
        "TERM": "dumb",
    }
    if os.name == "nt":
        for key in (
            "SYSTEMROOT",
            "COMSPEC",
            "PATHEXT",
            "TEMP",
            "TMP",
            "WINDIR",
            "NUMBER_OF_PROCESSORS",
            "PROCESSOR_ARCHITECTURE",
        ):
            value = os.environ.get(key)
            if value:
                env[key] = value
    return env


class WorkspaceService:
    """一个进程内的全部工作区能力。"""

    def __init__(self, settings: Any, store: Any) -> None:
        self.settings = settings
        self.store = store
        self.enabled = bool(getattr(settings, "workspace_enabled", True))
        self.mode = str(getattr(settings, "workspace_mode", "write") or "write").lower()
        if self.mode not in {"readonly", "write"}:
            self.mode = "readonly"
        root_value = str(getattr(settings, "workspace_root", "data/workspace") or "data/workspace")
        self.root = Path(root_value).expanduser()
        if not self.root.is_absolute():
            self.root = (Path.cwd() / self.root).resolve()
        self.exec_user = str(getattr(settings, "workspace_exec_user", "") or "").strip()
        raw_allowed = getattr(settings, "workspace_allowed_openids", ()) or ()
        if isinstance(raw_allowed, str):
            raw_allowed = [item.strip() for item in raw_allowed.split(",") if item.strip()]
        self.allowed_openids = frozenset(str(item) for item in raw_allowed)
        self._running: dict[int, _RunningJob] = {}
        self._notifier: Callable[[WorkspaceJob], Any] | None = None
        self._reload_handler: Callable[[], Any] | None = None
        self._notify_lock = asyncio.Lock()
        self._mark_interrupted_on_start()

    # ---------- 生命周期与权限 ----------

    def _timezone(self) -> ZoneInfo:
        try:
            return ZoneInfo(str(getattr(self.settings, "timezone", "Asia/Shanghai")))
        except Exception:
            return ZoneInfo("Asia/Shanghai")

    def _now_iso(self) -> str:
        return datetime.now(self._timezone()).isoformat(timespec="seconds")

    def _int_setting(self, name: str, default: int, *, minimum: int = 1) -> int:
        try:
            return max(minimum, int(getattr(self.settings, name, default)))
        except (TypeError, ValueError):
            return default

    def max_jobs(self) -> int:
        return self._int_setting("workspace_max_jobs", 2)

    def max_log_chars(self) -> int:
        return self._int_setting("workspace_max_log_chars", 50000, minimum=1000)

    def _mark_interrupted_on_start(self) -> None:
        marker = getattr(self.store, "mark_interrupted_workspace_jobs", None)
        if marker is None:
            return
        try:
            count = marker(self._now_iso())
            if count:
                logger.warning("marked %s unfinished workspace jobs as interrupted", count)
        except Exception:
            logger.exception("failed to mark interrupted workspace jobs")

    def set_notifier(self, notifier: Callable[[WorkspaceJob], Any] | None) -> None:
        self._notifier = notifier

    def set_reload_handler(self, handler: Callable[[], Any] | None) -> None:
        """注册“成功后重新加载可热更新运行资源”的处理器。"""
        self._reload_handler = handler

    def _invoke_reload_handler(self) -> str:
        if self._reload_handler is None:
            raise WorkspaceError("当前没有注册可热更新的运行资源")
        result = self._reload_handler()
        if isinstance(result, str) and result.strip():
            return result
        return "已重新加载运行资源。"

    def reload_runtime(self, *, requester_openid: str = "") -> str:
        """重新加载表情库等可热更新资源；只有有写权限的成员可以触发。"""
        self._require_write(requester_openid)
        return self._invoke_reload_handler()

    def _require_enabled(self) -> None:
        if not self.enabled:
            raise WorkspaceError("工作区能力未启用（MAODOU_WORKSPACE_ENABLED）")

    def access_allowed(self, requester_openid: str) -> bool:
        if not self.enabled:
            return False
        return (
            not self.allowed_openids
            or str(requester_openid or "") in self.allowed_openids
        )

    def write_allowed(self, requester_openid: str) -> bool:
        if not self.enabled or self.mode != "write":
            return False
        return self.access_allowed(requester_openid)

    def _require_access(self, requester_openid: str) -> None:
        self._require_enabled()
        if not self.access_allowed(requester_openid):
            raise WorkspaceError("当前成员没有工作区权限")

    def _require_write(self, requester_openid: str) -> None:
        self._require_access(requester_openid)
        if self.mode != "write":
            raise WorkspaceError("工作区当前是只读模式，不能写入、执行命令或创建作业")

    def describe(self, group_openid: str, requester_openid: str) -> str:
        if not self.enabled:
            return "工作区能力未启用。"
        if not self.access_allowed(requester_openid):
            return "工作区已启用，但当前提问者不在权限名单里，不能使用工作区工具。"
        if self.write_allowed(requester_openid):
            permission = "当前提问者有读写、执行命令、管理后台作业的权限"
        else:
            permission = "当前提问者只能查看工作区文件，不能写入或执行命令"
        if os.name == "posix" and self.exec_user:
            isolation = f"命令以独立用户 {self.exec_user} 身份运行"
        else:
            isolation = "当前环境未启用系统级隔离用户，命令以机器人同用户运行"
        return (
            f"{permission}；{isolation}。工作区按群隔离并跨对话保留，"
            "所有文件路径都相对于本群工作区根目录，根目录就是命令的默认工作目录。"
        )

    # ---------- 路径与目录 ----------

    def _group_dir(self, group_openid: str) -> Path:
        if not group_openid:
            raise WorkspaceError("缺少群标识，无法定位工作区")
        try:
            self.root.mkdir(parents=True, exist_ok=True)
            groups_dir = self.root / "groups"
            groups_dir.mkdir(exist_ok=True)
            base = groups_dir / _group_key(group_openid)
            base.mkdir(exist_ok=True)
        except OSError as exc:
            raise WorkspaceError(f"无法创建工作区目录：{exc}") from exc
        if os.name == "posix":
            for directory in (self.root, groups_dir, base):
                try:
                    os.chmod(directory, 0o2770)
                except OSError:
                    logger.debug("could not chmod workspace dir %s", directory)
        return base.resolve()

    def _relative(self, group_openid: str, target: Path) -> str:
        return target.relative_to(self._group_dir(group_openid)).as_posix() or "."

    def resolve(self, group_openid: str, raw_path: str | None = ".") -> Path:
        base = self._group_dir(group_openid)
        raw = str(raw_path if raw_path is not None else ".").strip() or "."
        if "\x00" in raw:
            raise WorkspaceError("路径里不能包含空字符")
        relative = Path(raw)
        if relative.is_absolute() or relative.anchor or relative.drive:
            raise WorkspaceError("只能使用工作区内的相对路径，不能用绝对路径")
        try:
            target = (base / relative).resolve(strict=False)
        except OSError as exc:
            raise WorkspaceError(f"路径无法解析：{exc}") from exc
        if target != base and base not in target.parents:
            raise WorkspaceError("路径越出了本群工作区，已拒绝")
        return target

    def _ensure_parent_dirs(self, base: Path, parent: Path) -> None:
        try:
            relative = parent.relative_to(base)
        except ValueError as exc:
            raise WorkspaceError("路径越出了本群工作区，已拒绝") from exc
        current = base
        for part in relative.parts:
            current = current / part
            try:
                if current.exists() and not current.is_dir():
                    raise WorkspaceError(f"路径中的「{part}」不是目录")
                current.mkdir(exist_ok=True)
            except OSError as exc:
                raise WorkspaceError(f"无法创建目录「{part}」：{exc}") from exc
            if os.name == "posix":
                try:
                    os.chmod(current, 0o2770)
                except OSError:
                    pass

    @staticmethod
    def _fix_file_mode(path: Path, *, preserve_from: Path | None = None) -> None:
        if os.name != "posix":
            return
        try:
            if preserve_from is not None and preserve_from.exists():
                mode = stat.S_IMODE(preserve_from.stat().st_mode)
            else:
                mode = stat.S_IMODE(path.stat().st_mode)
            os.chmod(path, mode | 0o660)
        except OSError:
            pass

    # ---------- 文件操作 ----------

    def list_files(
        self,
        group_openid: str,
        path: str = ".",
        *,
        recursive: bool = False,
        limit: int = 200,
        requester_openid: str = "",
    ) -> str:
        self._require_access(requester_openid)
        base = self._group_dir(group_openid)
        target = self.resolve(group_openid, path)
        if not target.exists():
            raise WorkspaceError(f"目录不存在：{self._relative(group_openid, target)}")
        if not target.is_dir():
            shown = self._relative(group_openid, target)
            return f"{shown}（文件，{target.stat().st_size} 字节）"
        limit = max(1, min(500, int(limit or 200)))
        entries: list[tuple[str, Path]] = []
        truncated = False
        if recursive:
            queue: list[Path] = [target]
            while queue and not truncated:
                current = queue.pop(0)
                try:
                    children = sorted(
                        current.iterdir(),
                        key=lambda p: (
                            p.is_symlink() or not p.is_dir(),
                            p.name.lower(),
                        ),
                    )
                except OSError as exc:
                    raise WorkspaceError(f"无法读取目录：{exc}") from exc
                for child in children:
                    if len(entries) >= limit:
                        truncated = True
                        break
                    entries.append((child.relative_to(base).as_posix(), child))
                    if child.is_dir() and not child.is_symlink():
                        queue.append(child)
        else:
            try:
                children = sorted(
                    target.iterdir(),
                    key=lambda p: (p.is_symlink() or not p.is_dir(), p.name.lower()),
                )
            except OSError as exc:
                raise WorkspaceError(f"无法读取目录：{exc}") from exc
            for child in children[:limit]:
                entries.append((child.relative_to(base).as_posix(), child))
            truncated = len(children) > limit
        lines = [f"工作区目录：{self._relative(group_openid, target)}"]
        if not entries:
            lines.append("（空目录）")
            return "\n".join(lines)
        for rel, entry in entries:
            try:
                if entry.is_symlink():
                    lines.append(f"l       {rel} -> {os.readlink(entry)}")
                elif entry.is_dir():
                    lines.append(f"d       {rel}/")
                else:
                    lines.append(f"f {entry.stat().st_size:>7} {rel}")
            except OSError:
                lines.append(f"?       {rel}")
        if truncated:
            lines.append(f"…（内容较多，仅显示前 {limit} 项）")
        return "\n".join(lines)

    def read_text(
        self,
        group_openid: str,
        path: str,
        *,
        start_line: int = 1,
        max_lines: int = 0,
        requester_openid: str = "",
    ) -> str:
        self._require_access(requester_openid)
        target = self.resolve(group_openid, path)
        if not target.exists():
            raise WorkspaceError(f"文件不存在：{path}")
        if not target.is_file():
            raise WorkspaceError(f"这不是文件：{path}")
        try:
            size = target.stat().st_size
        except OSError as exc:
            raise WorkspaceError(f"无法读取文件：{exc}") from exc
        max_read = self._int_setting("workspace_max_read_chars", 12000, minimum=500)
        if size > max(max_read * 16, 2_000_000):
            raise WorkspaceError(
                f"文件太大（{size} 字节），请用命令截取或分批读取"
            )
        try:
            text = target.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            raise WorkspaceError(f"无法读取文件：{exc}") from exc
        if "\x00" in text[:2048]:
            raise WorkspaceError("这是二进制文件，不能按文本读取")
        lines = text.splitlines()
        if not lines:
            return f"{self._relative(group_openid, target)}（空文件）"
        start = max(1, int(start_line or 1))
        if start > len(lines):
            return f"{self._relative(group_openid, target)} 共 {len(lines)} 行，没有第 {start} 行。"
        if max_lines and max_lines > 0:
            end = min(len(lines), start - 1 + int(max_lines))
        else:
            end = len(lines)
        rendered_lines: list[str] = []
        used = 0
        clipped = False
        width = len(str(end))
        for index in range(start - 1, end):
            piece = f"{index + 1:>{width}} | {lines[index]}\n"
            if used + len(piece) > max_read:
                clipped = True
                break
            rendered_lines.append(piece)
            used += len(piece)
        body = "".join(rendered_lines).rstrip("\n")
        footer = f"\n（共 {len(lines)} 行"
        if clipped:
            footer += f"，本次只读到约 {max_read} 个字符"
        elif end < len(lines):
            footer += f"，本次显示到第 {end} 行"
        else:
            footer += "，已到文件末尾"
        footer += "）"
        return f"{self._relative(group_openid, target)}：\n{body}{footer}"

    def write_text(
        self,
        group_openid: str,
        path: str,
        content: str,
        *,
        requester_openid: str = "",
        append: bool = False,
    ) -> str:
        self._require_write(requester_openid)
        if not isinstance(content, str):
            content = str(content)
        if "\x00" in content:
            raise WorkspaceError("不支持写入含空字符的二进制内容")
        max_write = self._int_setting(
            "workspace_max_write_chars", 200000, minimum=1000
        )
        if len(content) > max_write:
            raise WorkspaceError(
                f"一次写入内容过长（{len(content)} 字符，上限 {max_write}），请拆成多个文件或分批写入"
            )
        base = self._group_dir(group_openid)
        target = self.resolve(group_openid, path)
        if target == base:
            raise WorkspaceError("不能把工作区根目录当作文件写入")
        if target.exists() and target.is_dir():
            raise WorkspaceError(f"目标是目录，不能写文件：{path}")
        self._ensure_parent_dirs(base, target.parent)
        rel = self._relative(group_openid, target)
        try:
            if append:
                existed = target.exists()
                with open(target, "a", encoding="utf-8", newline="") as handle:
                    handle.write(content)
                if not existed:
                    self._fix_file_mode(target)
                return f"已向 {rel} 追加 {len(content)} 个字符。"
            old_exists = target.exists()
            temp = target.parent / f".maodou-write-{uuid.uuid4().hex}"
            with open(temp, "w", encoding="utf-8", newline="") as handle:
                handle.write(content)
            self._fix_file_mode(temp, preserve_from=target if old_exists else None)
            os.replace(temp, target)
        except OSError as exc:
            raise WorkspaceError(f"写入失败：{exc}") from exc
        return f"已写入 {rel}（{len(content)} 个字符）。"

    def delete_path(
        self,
        group_openid: str,
        path: str,
        *,
        requester_openid: str = "",
        recursive: bool = False,
    ) -> str:
        self._require_write(requester_openid)
        base = self._group_dir(group_openid)
        target = self.resolve(group_openid, path)
        if target == base:
            raise WorkspaceError("不能删除整个工作区根目录")
        if not target.exists() and not target.is_symlink():
            raise WorkspaceError(f"要删除的路径不存在：{path}")
        rel = self._relative(group_openid, target)
        try:
            if target.is_symlink() or not target.is_dir():
                target.unlink()
                return f"已删除文件 {rel}。"
            if any(target.iterdir()) and not recursive:
                raise WorkspaceError("目录不是空的；确实要删就带上 recursive=true")
            if recursive:
                shutil.rmtree(target)
            else:
                target.rmdir()
        except OSError as exc:
            raise WorkspaceError(f"删除失败：{exc}") from exc
        return f"已删除目录 {rel}{'（含子内容）' if recursive else ''}。"

    def move_path(
        self,
        group_openid: str,
        source: str,
        destination: str,
        *,
        requester_openid: str = "",
    ) -> str:
        self._require_write(requester_openid)
        base = self._group_dir(group_openid)
        src = self.resolve(group_openid, source)
        dst = self.resolve(group_openid, destination)
        if src == base:
            raise WorkspaceError("不能移动整个工作区根目录")
        if not src.exists() and not src.is_symlink():
            raise WorkspaceError(f"源路径不存在：{source}")
        if dst.exists():
            raise WorkspaceError(f"目标路径已存在：{destination}")
        if dst != base and dst in src.parents:
            raise WorkspaceError("不能把目录移动到它自己的子目录里")
        self._ensure_parent_dirs(base, dst.parent)
        try:
            shutil.move(str(src), str(dst))
        except OSError as exc:
            raise WorkspaceError(f"移动失败：{exc}") from exc
        return (
            f"已把 {self._relative(group_openid, src)} 移动到 "
            f"{self._relative(group_openid, dst)}。"
        )

    # ---------- 下载与发送图片 ----------

    @staticmethod
    def _download_filename(url: str, extension: str) -> str:
        raw_name = Path(unquote(urlparse(url).path)).name
        safe_name = re.sub(r"[^A-Za-z0-9._-]+", "_", raw_name).strip("._")
        if not safe_name:
            safe_name = "download-" + uuid.uuid4().hex[:10]
        if len(safe_name) > 80:
            safe_name = safe_name[:80]
        if extension and not Path(safe_name).suffix:
            safe_name += extension
        return safe_name

    async def download_file(
        self,
        *,
        group_openid: str,
        url: str,
        path: str = "",
        requester_openid: str = "",
        timeout_seconds: float = 30.0,
    ) -> DownloadResult:
        """下载一个 URL 的原始字节到本群工作区（图片、文件都行）。"""
        self._require_write(requester_openid)
        url = (url or "").strip()
        if not url:
            raise WorkspaceError("下载地址不能为空")
        max_bytes = self._int_setting(
            "workspace_max_download_bytes", 10 * 1024 * 1024, minimum=1024
        )
        try:
            data, header_type, final_url = await download_url_bytes(
                url, max_bytes=max_bytes, timeout=timeout_seconds
            )
        except DownloadError as exc:
            raise WorkspaceError(f"下载失败：{exc}") from exc
        content_type = (header_type or "").strip().lower() or "application/octet-stream"
        sniffed = sniff_image_content_type(data)
        effective_type = sniffed or content_type
        ext = {
            "image/jpeg": ".jpg",
            "image/png": ".png",
            "image/gif": ".gif",
            "image/webp": ".webp",
            "text/html": ".html",
            "text/plain": ".txt",
            "application/json": ".json",
            "application/pdf": ".pdf",
        }.get(effective_type, "")
        base = self._group_dir(group_openid)
        raw_path = str(path or "").strip()
        if raw_path:
            target = self.resolve(group_openid, raw_path)
            if raw_path.endswith("/") or (target.exists() and target.is_dir()):
                target = target / self._download_filename(final_url, ext)
            elif not target.suffix and ext:
                target = target.with_name(target.name + ext)
        else:
            target = self.resolve(
                group_openid,
                "downloads/" + self._download_filename(final_url, ext),
            )
        if target == base:
            raise WorkspaceError("不能把工作区根目录当作下载目标")
        self._ensure_parent_dirs(base, target.parent)
        try:
            temp = target.parent / f".maodou-download-{uuid.uuid4().hex}"
            with open(temp, "wb") as handle:
                handle.write(data)
            self._fix_file_mode(temp, preserve_from=target if target.exists() else None)
            os.replace(temp, target)
        except OSError as exc:
            raise WorkspaceError(f"写入下载文件失败：{exc}") from exc
        relative = self._relative(group_openid, target)
        return DownloadResult(
            relative_path=relative,
            absolute_path=str(target),
            content_type=effective_type,
            size=len(data),
            is_image=sniffed is not None,
        )

    def prepare_outbound_image(
        self,
        group_openid: str,
        path: str,
        *,
        requester_openid: str = "",
    ) -> str:
        """校验工作区里的图片可以发送，返回绝对路径。"""
        self._require_access(requester_openid)
        target = self.resolve(group_openid, path)
        if not target.exists() or not target.is_file():
            raise WorkspaceError(f"图片不存在：{path}")
        max_bytes = self._int_setting(
            "workspace_max_download_bytes", 10 * 1024 * 1024, minimum=1024
        )
        try:
            size = target.stat().st_size
            with open(target, "rb") as handle:
                head = handle.read(32)
        except OSError as exc:
            raise WorkspaceError(f"无法读取图片：{exc}") from exc
        if size > max_bytes:
            raise WorkspaceError(
                f"图片太大（{size} 字节，上限 {max_bytes} 字节）"
            )
        if sniff_image_content_type(head) not in SUPPORTED_IMAGE_TYPES:
            raise WorkspaceError(
                "这不是可发送的图片（只支持 JPG / PNG / GIF / WebP），请确认下载到的不是网页"
            )
        return str(target)

    # ---------- 命令进程 ----------

    def _spawn_spec(
        self, group_openid: str, command: str
    ) -> tuple[list[str], bytes | None, Path, dict[str, str]]:
        cwd = self._group_dir(group_openid)
        env = clean_env(cwd)
        if os.name == "posix":
            if self.exec_user:
                # sudo 固定命令：以独立用户启动 bash，再从 stdin 读真正要执行的脚本。
                # 这样不会把命令放进目标用户的 argv，也不要求它读得懂机器人目录里的文件。
                script = (
                    f"cd -- {shlex.quote(str(cwd))} || exit 97\n"
                    "umask 002\n"
                    f"export HOME={shlex.quote(str(cwd))}\n"
                    f"export PATH={_DEFAULT_PATH}\n"
                    "export LANG=C.UTF-8 LC_ALL=C.UTF-8 PYTHONUTF8=1 "
                    "PYTHONIOENCODING=utf-8\n"
                    f"exec /bin/bash -lc {shlex.quote(command)}\n"
                )
                return (
                    ["sudo", "-n", "-u", self.exec_user, "--", "/bin/bash", "-s"],
                    script.encode("utf-8"),
                    cwd,
                    env,
                )
            return ["/bin/bash", "-lc", command], None, cwd, env
        comspec = os.environ.get("COMSPEC") or "cmd.exe"
        return [comspec, "/d", "/s", "/c", command], None, cwd, env

    async def _spawn_process(self, group_openid: str, command: str) -> Any:
        argv, stdin_data, cwd, env = self._spawn_spec(group_openid, command)
        if os.name == "nt":
            # Windows 的 cmd 对带引号可执行路径的 argv 解析很挑；交给 shell 模式，
            # subprocess 会用 COMSPEC /c "..." 正确处理。生产环境仍是 POSIX 路径。
            try:
                return await asyncio.create_subprocess_shell(
                    command,
                    cwd=str(cwd),
                    env=env,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.STDOUT,
                    stdin=asyncio.subprocess.DEVNULL,
                )
            except OSError as exc:
                raise WorkspaceError(f"无法启动命令执行器：{exc}") from exc
        kwargs: dict[str, Any] = {
            "cwd": str(cwd),
            "env": env,
            "stdout": asyncio.subprocess.PIPE,
            "stderr": asyncio.subprocess.STDOUT,
            "stdin": asyncio.subprocess.PIPE if stdin_data is not None else asyncio.subprocess.DEVNULL,
        }
        if os.name == "posix":
            kwargs["start_new_session"] = True
        try:
            proc = await asyncio.create_subprocess_exec(*argv, **kwargs)
        except OSError as exc:
            raise WorkspaceError(f"无法启动命令执行器：{exc}") from exc
        if stdin_data is not None and proc.stdin is not None:
            try:
                proc.stdin.write(stdin_data)
                await proc.stdin.drain()
            except (BrokenPipeError, ConnectionResetError):
                pass
            try:
                proc.stdin.close()
            except OSError:
                pass
        return proc

    async def _terminate_process(self, proc: Any) -> None:
        if proc is None or proc.returncode is not None:
            return
        if os.name == "posix":
            try:
                os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
            except (ProcessLookupError, PermissionError, OSError):
                pass
            try:
                await asyncio.wait_for(proc.wait(), timeout=5)
            except (asyncio.TimeoutError, ProcessLookupError):
                pass
            return
        try:
            killer = await asyncio.create_subprocess_exec(
                "taskkill",
                "/PID",
                str(proc.pid),
                "/T",
                "/F",
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            await asyncio.wait_for(killer.wait(), timeout=5)
        except Exception:
            pass
        if proc.returncode is None:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
            try:
                await asyncio.wait_for(proc.wait(), timeout=5)
            except (asyncio.TimeoutError, ProcessLookupError):
                pass

    async def _read_output(
        self,
        proc: Any,
        max_chars: int,
        on_chunk: Callable[[str], None] | None = None,
    ) -> str:
        collected: list[str] = []
        kept = 0
        dropped = 0
        keep_limit = max_chars * 2
        while True:
            chunk = await proc.stdout.read(8192)
            if not chunk:
                break
            text = chunk.decode("utf-8", errors="replace")
            if on_chunk is not None:
                on_chunk(text)
            if kept < keep_limit:
                take = min(len(text), keep_limit - kept)
                collected.append(text[:take])
                kept += take
                dropped += len(text) - take
            else:
                dropped += len(text)
        raw = "".join(collected)
        if dropped:
            raw += f"\n…（后续输出省略 {dropped} 个字符）"
        return raw

    async def _collect_process(
        self,
        proc: Any,
        timeout_seconds: float,
        max_chars: int,
        *,
        on_chunk: Callable[[str], None] | None = None,
    ) -> tuple[int | None, str, bool]:
        reader = asyncio.create_task(self._read_output(proc, max_chars, on_chunk))
        timed_out = False
        try:
            await asyncio.wait_for(proc.wait(), timeout=timeout_seconds)
        except asyncio.TimeoutError:
            timed_out = True
            await self._terminate_process(proc)
        try:
            output = await asyncio.wait_for(reader, timeout=5)
        except asyncio.TimeoutError:
            reader.cancel()
            output = ""
        except Exception:
            logger.exception("failed to read workspace process output")
            output = ""
        return proc.returncode, output, timed_out

    async def run_command(
        self,
        *,
        group_openid: str,
        command: str,
        requester_openid: str = "",
        timeout_seconds: int | None = None,
    ) -> CommandResult:
        self._require_write(requester_openid)
        command = (command or "").strip()
        if not command:
            raise WorkspaceError("命令不能为空")
        max_timeout = self._int_setting("workspace_command_timeout_seconds", 30)
        if timeout_seconds is None:
            timeout = max_timeout
        else:
            timeout = max(1, min(int(timeout_seconds), max_timeout))
        proc = await self._spawn_process(group_openid, command)
        try:
            code, output, timed_out = await self._collect_process(
                proc, timeout, self.max_log_chars()
            )
        except Exception as exc:
            await self._terminate_process(proc)
            raise WorkspaceError(f"执行命令时出错：{exc}") from exc
        output = clip_output(_clean_output(output), self.max_log_chars())
        error = f"命令超过 {timeout} 秒被终止" if timed_out else ""
        return CommandResult(
            exit_code=code if not timed_out else None,
            output=output,
            timed_out=timed_out,
            error=error,
        )

    # ---------- 后台作业 ----------

    def _get_job(self, group_openid: str, job_id: int) -> WorkspaceJob:
        try:
            job = self.store.get_workspace_job(int(job_id))
        except (TypeError, ValueError) as exc:
            raise WorkspaceError("作业编号无效") from exc
        if job is None or job.group_openid != group_openid:
            raise WorkspaceError(f"没有找到后台任务 #{job_id}")
        return job

    def get_job(
        self, group_openid: str, job_id: int, *, requester_openid: str = ""
    ) -> WorkspaceJob:
        self._require_access(requester_openid)
        return self._get_job(group_openid, int(job_id))

    async def start_job(
        self,
        *,
        group_openid: str,
        command: str,
        requester_openid: str = "",
        requester_name: str = "",
        title: str = "",
        timeout_seconds: int | None = None,
        schedule_id: int | None = None,
        reload_after: bool = False,
    ) -> WorkspaceJob:
        self._require_write(requester_openid)
        command = (command or "").strip()
        if not command:
            raise WorkspaceError("命令不能为空")
        if self.store.active_workspace_job_count() >= self.max_jobs():
            raise WorkspaceError(
                f"后台作业已达并发上限（{self.max_jobs()} 个），等已有作业结束或先取消一个"
            )
        max_timeout = self._int_setting("workspace_job_timeout_seconds", 1800)
        if timeout_seconds is None:
            timeout = max_timeout
        else:
            timeout = max(1, min(int(timeout_seconds), max_timeout))
        title = (title or command.splitlines()[0]).strip()[:80]
        job = self.store.create_workspace_job(
            group_openid=group_openid,
            command=command,
            requester_openid=requester_openid,
            requester_name=requester_name,
            title=title,
            timeout_seconds=timeout,
            schedule_id=schedule_id,
            reload_after=reload_after,
            status="queued",
            created_at=self._now_iso(),
        )
        running = _RunningJob()
        self._running[job.id] = running
        running.task = asyncio.create_task(
            self._run_job(
                job_id=job.id,
                group_openid=group_openid,
                command=command,
                timeout=timeout,
                running=running,
                reload_after=reload_after,
            )
        )
        return job

    def _append_live(self, running: _RunningJob, text: str) -> None:
        limit = self.max_log_chars()
        remaining = limit - len(running.live_output)
        if remaining > 0:
            running.live_output += text[:remaining]

    async def _run_job(
        self,
        *,
        job_id: int,
        group_openid: str,
        command: str,
        timeout: int,
        running: _RunningJob,
        reload_after: bool = False,
    ) -> None:
        status = "failed"
        exit_code: int | None = None
        error = ""
        output = ""
        try:
            self.store.mark_workspace_job_running(job_id, self._now_iso())
            proc = await self._spawn_process(group_openid, command)
            running.proc = proc
            if running.cancel_requested:
                await self._terminate_process(proc)
            code, raw, timed_out = await self._collect_process(
                proc,
                timeout,
                self.max_log_chars(),
                on_chunk=lambda text: self._append_live(running, text),
            )
            exit_code = code
            output = clip_output(_clean_output(raw), self.max_log_chars())
            if running.cancel_requested:
                status, error = "cancelled", "用户取消"
            elif timed_out:
                status, error = "timeout", f"超过 {timeout} 秒被终止"
            elif code == 0:
                status, error = "done", ""
            else:
                status, error = "failed", f"退出码 {code}"
        except Exception as exc:
            logger.exception("workspace job %s failed to run", job_id)
            status, error = "failed", f"作业执行异常：{exc}"
            output = clip_output(_clean_output(running.live_output), self.max_log_chars())
        try:
            self.store.finish_workspace_job(
                job_id=job_id,
                status=status,
                exit_code=exit_code,
                output=output,
                error=error,
                finished_at=self._now_iso(),
            )
        except Exception:
            logger.exception("failed to persist finished workspace job %s", job_id)
        self._running.pop(job_id, None)
        if status == "done" and reload_after:
            try:
                self._invoke_reload_handler()
                logger.info("runtime resources reloaded after workspace job %s", job_id)
            except Exception:
                logger.exception("failed to reload runtime resources after job %s", job_id)
        await self._notify_job(job_id)

    def recent_jobs(
        self, group_openid: str, limit: int = 10, *, requester_openid: str = ""
    ) -> list[WorkspaceJob]:
        self._require_access(requester_openid)
        return self.store.recent_workspace_jobs(group_openid, limit)

    def describe_job(self, job: WorkspaceJob, *, show_command: bool = False) -> str:
        label = JOB_STATUS_LABELS.get(job.status, job.status)
        line = f"#{job.id} [{label}] {job.title or job.command.splitlines()[0][:60]}"
        if job.status == "running":
            line += "（运行中，可用 job_logs 看已产生的输出）"
        elif job.status == "queued":
            line += "（正在启动）"
        elif job.status == "done":
            line += "（退出码 0）"
        elif job.error:
            line += f"（{job.error}）"
        if show_command:
            command = job.command.strip()
            if len(command) > 300:
                command = command[:300] + "…"
            line += f"\n命令：{command}"
        return line

    def format_job_list(
        self, group_openid: str, limit: int = 10, *, requester_openid: str = ""
    ) -> str:
        jobs = self.recent_jobs(
            group_openid, limit=limit, requester_openid=requester_openid
        )
        if not jobs:
            return "这个群还没有后台任务。"
        return "\n".join(self.describe_job(job) for job in jobs)

    def job_logs(
        self, group_openid: str, job_id: int, *, requester_openid: str = ""
    ) -> str:
        self._require_access(requester_openid)
        job = self._get_job(group_openid, int(job_id))
        lines = [self.describe_job(job, show_command=True)]
        running = self._running.get(job.id)
        if job.status in ACTIVE_JOB_STATUSES:
            body = running.live_output if running is not None else job.output
            lines.append("—— 运行中的实时输出（可能不完整）——")
        else:
            body = job.output
            lines.append("—— 输出 ——")
        if not body.strip():
            body = "（暂无输出）"
        lines.append(clip_output(_clean_output(body), 3800))
        return "\n".join(lines)

    async def cancel_job(
        self,
        *,
        group_openid: str,
        job_id: int,
        requester_openid: str = "",
    ) -> WorkspaceJob:
        self._require_write(requester_openid)
        job = self._get_job(group_openid, int(job_id))
        if job.status not in ACTIVE_JOB_STATUSES:
            return job
        running = self._running.get(job.id)
        if running is None:
            return job
        running.cancel_requested = True
        if running.proc is not None:
            await self._terminate_process(running.proc)
        return self._get_job(group_openid, job.id)

    async def _notify_job(self, job_id: int) -> None:
        if self._notifier is None:
            return
        async with self._notify_lock:
            job = self.store.get_workspace_job(job_id)
            if job is None or job.notified or job.status in ACTIVE_JOB_STATUSES:
                return
            try:
                result = self._notifier(job)
                if inspect.isawaitable(result):
                    result = await result
            except Exception:
                logger.exception("failed to notify workspace job %s", job_id)
                return
            if result is not False:
                self.store.mark_workspace_job_notified(job_id)

    async def notify_pending_jobs(self) -> None:
        """补发之前没通知成功的作业完成消息；由机器人的后台循环调用。"""
        if self._notifier is None:
            return
        try:
            pending = self.store.unnotified_finished_workspace_jobs(limit=10)
        except Exception:
            logger.exception("failed to load pending workspace notifications")
            return
        for job in pending:
            await self._notify_job(job.id)

    # ---------- 定时执行的命令作业 ----------

    def _describe_schedule(self, schedule: ScheduledJob) -> str:
        status = SCHEDULE_STATUS_LABELS.get(schedule.status, schedule.status)
        label = schedule_label(schedule)  # type: ignore[arg-type]
        command = schedule.command.splitlines()[0][:80]
        line = (
            f"#{schedule.id} [{status}] {label} | {schedule.title} | {command}"
        )
        if schedule.failure_count:
            line += f" | 启动失败 {schedule.failure_count} 次"
        if schedule.last_job_id:
            line += f" | 上次作业 #{schedule.last_job_id}"
        if schedule.reload_after:
            line += " | 成功后重载资源"
        if schedule.status == "active":
            line += f" | 下次 {schedule.next_run_at.replace('T', ' ')[:16]}"
        return line

    def describe_schedule(self, schedule: ScheduledJob) -> str:
        return self._describe_schedule(schedule)

    def format_schedules(
        self, group_openid: str, *, requester_openid: str = ""
    ) -> str:
        self._require_access(requester_openid)
        jobs = self.store.scheduled_jobs(group_openid)
        if not jobs:
            return "这个群还没有定时执行的命令作业。"
        return "\n".join(self._describe_schedule(job) for job in jobs)

    def create_schedule(
        self,
        *,
        group_openid: str,
        title: str,
        command: str,
        schedule_type: str,
        requester_openid: str = "",
        requester_name: str = "",
        now: datetime,
        once_datetime: str | None = None,
        time_of_day: str | None = None,
        weekday: int | None = None,
        month: int | None = None,
        day: int | None = None,
        leap_month: bool = False,
        timeout_seconds: int | None = None,
        reload_after: bool = False,
    ) -> ScheduledJob:
        self._require_write(requester_openid)
        command = (command or "").strip()
        if not command:
            raise WorkspaceError("定时作业必须给出要执行的命令")
        schedule_type = (schedule_type or "").strip()
        if schedule_type not in SCHEDULE_TYPES:
            raise WorkspaceError(
                "定时频率只支持 once、daily、weekly、yearly、lunar_yearly"
            )
        max_schedules = self._int_setting("workspace_max_schedules", 20)
        if self.store.active_scheduled_job_count(group_openid) >= max_schedules:
            raise WorkspaceError(
                f"这个群进行中的定时命令作业最多 {max_schedules} 个，先取消一个吧"
            )
        timezone = str(getattr(self.settings, "timezone", "Asia/Shanghai"))
        try:
            next_run = resolve_next_run(
                schedule_type=schedule_type,
                now=now.astimezone(ZoneInfo(timezone)),
                timezone=timezone,
                once_datetime=once_datetime,
                time_of_day=time_of_day,
                weekday=weekday,
                month=month,
                day=day,
                leap_month=bool(leap_month),
            )
        except ValueError as exc:
            raise WorkspaceError(f"定时设置有问题：{exc}") from exc
        now_local = now.astimezone(ZoneInfo(timezone))
        if next_run <= now_local:
            raise WorkspaceError("这个时间已经过去了，请改成之后的时间")
        max_timeout = self._int_setting("workspace_job_timeout_seconds", 1800)
        if timeout_seconds is None:
            timeout = max_timeout
        else:
            timeout = max(1, min(int(timeout_seconds), max_timeout))
        title = (title or command.splitlines()[0]).strip()[:80]
        return self.store.create_scheduled_job(
            group_openid=group_openid,
            title=title,
            command=command,
            schedule_type=schedule_type,
            next_run_at=next_run.isoformat(timespec="seconds"),
            timezone=timezone,
            time_of_day=time_of_day,
            weekday=weekday,
            month=month,
            day=day,
            leap_month=bool(leap_month),
            timeout_seconds=timeout,
            created_by_openid=requester_openid,
            created_by_name=requester_name,
            reload_after=reload_after,
        )

    def change_schedule(
        self,
        *,
        group_openid: str,
        schedule_id: int,
        op: str,
        requester_openid: str = "",
        now: datetime,
    ) -> str:
        self._require_write(requester_openid)
        schedule = self.store.get_scheduled_job(group_openid, int(schedule_id))
        if schedule is None or schedule.status not in {"active", "paused"}:
            raise WorkspaceError(f"没有找到定时命令作业 #{schedule_id}")
        op = (op or "").strip().lower()
        if op == "cancel":
            self.store.set_scheduled_job_status(group_openid, schedule.id, "deleted")
            return f"已取消定时命令作业 #{schedule.id}。"
        if op == "pause":
            self.store.set_scheduled_job_status(group_openid, schedule.id, "paused")
            return f"已暂停定时命令作业 #{schedule.id}。"
        if op == "resume":
            if schedule.status == "active":
                return f"定时命令作业 #{schedule.id} 本来就在生效中。"
            if schedule.schedule_type == "once":
                try:
                    existing = datetime.fromisoformat(schedule.next_run_at)
                    tz = ZoneInfo(schedule.timezone)
                    if existing.tzinfo is None:
                        existing = existing.replace(tzinfo=tz)
                    if existing <= now.astimezone(tz):
                        raise WorkspaceError("这个单次作业的时间已经过去，不能恢复，请重新创建")
                except ValueError as exc:
                    raise WorkspaceError(f"作业时间无法解析：{exc}") from exc
                next_run = existing
            else:
                try:
                    next_run = resolve_next_run(
                        schedule_type=schedule.schedule_type,
                        now=now.astimezone(ZoneInfo(schedule.timezone)),
                        timezone=schedule.timezone,
                        time_of_day=schedule.time_of_day,
                        weekday=schedule.weekday,
                        month=schedule.month,
                        day=schedule.day,
                        leap_month=schedule.leap_month,
                    )
                except ValueError as exc:
                    raise WorkspaceError(f"恢复失败：{exc}") from exc
            self.store.set_scheduled_job_next_run(
                group_openid, schedule.id, next_run.isoformat(timespec="seconds")
            )
            self.store.set_scheduled_job_status(group_openid, schedule.id, "active")
            return f"已恢复定时命令作业 #{schedule.id}，下次运行 {next_run.isoformat(timespec='seconds')}。"
        raise WorkspaceError("定时作业操作只支持 cancel、pause、resume")

    async def run_due_scheduled_jobs(self, now: datetime) -> int:
        """检查到点的定时命令并启动后台作业；返回本轮启动成功的数量。"""
        self._require_enabled()
        now_iso = now.isoformat(timespec="seconds")
        started_count = 0
        for schedule in self.store.due_scheduled_jobs(now_iso):
            try:
                next_run = advance_task(
                    schedule_type=schedule.schedule_type,
                    from_run_at=schedule.next_run_at,
                    timezone=schedule.timezone,
                    time_of_day=schedule.time_of_day,
                    weekday=schedule.weekday,
                    month=schedule.month,
                    day=schedule.day,
                    leap_month=schedule.leap_month,
                )
                next_iso = next_run.isoformat(timespec="seconds") if next_run else None
            except Exception:
                logger.exception(
                    "scheduled workspace job %s has an invalid schedule; pausing",
                    schedule.id,
                )
                self.store.set_scheduled_job_status(
                    schedule.group_openid, schedule.id, "paused"
                )
                continue
            try:
                job = await self.start_job(
                    group_openid=schedule.group_openid,
                    command=schedule.command,
                    requester_openid=schedule.created_by_openid,
                    requester_name=schedule.created_by_name or "定时作业",
                    title=schedule.title,
                    timeout_seconds=schedule.timeout_seconds,
                    schedule_id=schedule.id,
                    reload_after=schedule.reload_after,
                )
                success = True
                last_job_id: int | None = job.id
                started_count += 1
            except Exception as exc:
                logger.warning(
                    "scheduled workspace job %s failed to start: %s",
                    schedule.id,
                    exc,
                )
                success = False
                last_job_id = None
            finish = next_run is None and success
            self.store.complete_scheduled_job_run(
                group_openid=schedule.group_openid,
                schedule_id=schedule.id,
                success=success,
                now_iso=now_iso,
                next_run_at=next_iso,
                finish=finish,
                last_job_id=last_job_id,
            )
            if (
                not success
                and schedule.schedule_type == "once"
                and schedule.failure_count + 1 >= 3
            ):
                self.store.set_scheduled_job_status(
                    schedule.group_openid, schedule.id, "paused"
                )
        return started_count
