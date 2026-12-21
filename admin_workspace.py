"""File commands for the administrator's private QQ workspace."""

from codecs import getincrementaldecoder
from contextlib import contextmanager
import os
from pathlib import Path
import shlex
import stat
from uuid import uuid4

import chat_history
import media_tools

ROOT = Path(__file__).resolve().parent / "admin-workspace"
MAX_COPY_BYTES = 2 * 1024 * 1024
MAX_REPLY_CHARS = 1600
HELP = """管理员工作区（路径都相对于工作区）：
/work ls [目录]
/work read 文件
/work write 文件
下一行开始写入 UTF-8 文本（覆盖同名文件）
/work mkdir 目录
/work cp 原文件 目标文件（不覆盖；带空格的路径用英文双引号）"""


class WorkspaceError(ValueError):
    pass


def matches(text):
    return text.split(None, 1)[:1] == ["/work"]


def names(path):
    parts = path.split("/")
    if any(p in ("", ".", "..") or p.startswith(".") for p in parts) or any(
        c in "\\:" or ord(c) < 32 for c in path
    ):
        raise WorkspaceError("请使用工作区相对路径；不接受绝对路径、隐藏路径或 ..。")
    return parts


@contextmanager
def directory(parts):
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open(ROOT, flags)
    try:
        for part in parts:
            child = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


def read_file(path, limit):
    *parent, name = names(path)
    with directory(parent) as fd:
        with os.fdopen(os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd), "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise WorkspaceError("只能读取工作区中的普通文件。")
            return stream.read(limit)


def write_file(path, data, *, replace):
    *parent, name = names(path)
    with directory(parent) as fd:
        temp = "." + uuid4().hex
        with os.fdopen(os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=fd), "wb") as out:
            try:
                out.write(data)
                out.flush()
                if replace:
                    os.replace(temp, name, src_dir_fd=fd, dst_dir_fd=fd)
                    return
                os.link(temp, name, src_dir_fd=fd, dst_dir_fd=fd, follow_symlinks=False)
            except BaseException:
                os.unlink(temp, dir_fd=fd)
                raise
        os.unlink(temp, dir_fd=fd)


def run(text):
    command, _, body = text.lstrip().partition("\n")
    fields = command.split(None, 2)
    if len(fields) == 1 or fields[1] == "help":
        return HELP
    op = fields[1]
    arg = fields[2].strip() if len(fields) == 3 else ""
    if op == "ls":
        with directory(names(arg) if arg else ()) as fd:
            entries = sorted(os.listdir(fd))
            listing = "\n".join(name for name in entries if not name.startswith("."))
        return (listing or "目录为空。")[:MAX_REPLY_CHARS]
    if op == "read":
        data = read_file(arg, MAX_REPLY_CHARS * 4 + 1)
        truncated = len(data) > MAX_REPLY_CHARS * 4
        content = getincrementaldecoder("utf-8")().decode(data[:MAX_REPLY_CHARS * 4], final=not truncated)
        return (content[:MAX_REPLY_CHARS] or "文件为空。") + (
            "\n（只显示文件开头）" if len(content) > MAX_REPLY_CHARS or truncated else ""
        )
    if op == "write" and body:
        write_file(arg, body.encode("utf-8"), replace=True)
        return f"已写入：{arg}"
    if op == "mkdir":
        *parent, name = names(arg)
        with directory(parent) as fd:
            os.mkdir(name, 0o700, dir_fd=fd)
        return f"已建立目录：{arg}"
    if op == "cp":
        try:
            source, target = shlex.split(arg)
        except ValueError as exc:
            raise WorkspaceError('用法：/work cp "原文件" "目标文件"') from exc
        data = read_file(source, MAX_COPY_BYTES + 1)
        if len(data) > MAX_COPY_BYTES:
            raise WorkspaceError("复制上限为 2 MiB。")
        write_file(target, data, replace=False)
        return f"已复制：{target}"
    return HELP


def execute(text, event, ctx, call_api):
    chat_history.exclude_context_message(ctx["chat_key"], event.get("message_id"))
    try:
        result = run(text)
    except WorkspaceError as error:
        result = str(error)
    except UnicodeDecodeError:
        result = "只能预览 UTF-8 文本；二进制文件可以复制。"
    except FileNotFoundError:
        result = "工作区中找不到该文件或目录。"
    except FileExistsError:
        result = "目标已存在。"
    except OSError as error:
        result = f"工作区操作失败：{error.strerror or '文件不可访问'}。"
    ok, data, _ = media_tools.send_text(ctx, f"{chat_history.WORKSPACE_REPLY_PREFIX}\n{result}", call_api)
    if not ok:
        raise RuntimeError("QQ 未确认工作区回复。")
    chat_history.exclude_context_message(ctx["chat_key"], data["message_id"])
