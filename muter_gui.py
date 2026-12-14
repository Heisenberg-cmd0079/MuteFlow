#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
后台静音助手 · 配置管理器（GUI）

解决痛点：以前添加一个进程要「打开 yaml + 任务管理器找 exe 名 + 手写配置」。
现在：打开本工具 → 列表里勾选正在运行的进程 → 点一下就写进 config.yaml。

用法：
    双击「后台静音助手.exe」，或   pythonw muter_gui.py
自检：
    python muter_gui.py --selftest
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes
import json
import os
import re
import shutil
import sys
import winreg
import time
import win32api
import win32event

WINDOW_TITLE = "后台静音助手"
MANAGER_SHOW_EVENT = r'Local\AutoMuteBG.Manager.Show.v5'

def fast_activate_existing():
    """Warm reopen before importing Tk, Pillow, YAML and process utilities."""
    try:
        handle=win32event.OpenEvent(0x0002,False,MANAGER_SHOW_EVENT)
    except Exception:
        handle=None
    if handle is not None:
        try: win32event.SetEvent(handle)
        finally: win32api.CloseHandle(handle)
        return True
    user32=ctypes.windll.user32
    user32.FindWindowW.argtypes=[ctypes.wintypes.LPCWSTR,ctypes.wintypes.LPCWSTR]
    user32.FindWindowW.restype=ctypes.wintypes.HWND
    user32.ShowWindow.argtypes=[ctypes.wintypes.HWND,ctypes.c_int]
    user32.IsIconic.argtypes=[ctypes.wintypes.HWND]
    user32.SetForegroundWindow.argtypes=[ctypes.wintypes.HWND]
    hwnd=user32.FindWindowW(None,WINDOW_TITLE)
    if not hwnd: return False
    user32.ShowWindow(hwnd,9 if user32.IsIconic(hwnd) else 5)
    user32.SetForegroundWindow(hwnd)
    return True

if __name__=='__main__' and '--selftest' not in sys.argv and fast_activate_existing():
    raise SystemExit(0)

if __name__=='__main__' and '--selftest' not in sys.argv:
    # Keep the handle alive for this manager's lifetime, including its hidden cache.
    _manager_mutex=win32event.CreateMutex(None,False,r'Local\AutoMuteBG.Manager.v4')
    if win32api.GetLastError()==183:
        for _ in range(100):
            if fast_activate_existing(): break
            time.sleep(.05)
        raise SystemExit(0)

MUTEX_NAME = r'Local\AutoMuteBG.Controller.v3'
STOP_NAME = r'Local\AutoMuteBG.Stop.v3'

def is_running():
    try:
        handle = win32event.OpenMutex(0x100000, False, MUTEX_NAME)
        win32api.CloseHandle(handle)
        return True
    except Exception:
        return False

def request_stop():
    try:
        handle = win32event.OpenEvent(0x0002, False, STOP_NAME)
        try:
            win32event.SetEvent(handle)
        finally:
            win32api.CloseHandle(handle)
        return True
    except Exception:
        return False

def supervisor_running():
    try:
        handle = win32event.OpenMutex(0x100000, False, r'Local\AutoMuteBG.Supervisor.v3')
        win32api.CloseHandle(handle)
        return True
    except Exception:
        return False

from datetime import datetime
import tkinter as tk

try:
    import psutil
except ImportError:  # pragma: no cover
    psutil = None


# --------------------------------------------------------------------------- #
# 路径与常量
# --------------------------------------------------------------------------- #
def enable_dpi_awareness() -> None:
    """必须在创建 Tk 窗口之前调用，否则高 DPI 屏幕上界面会糊/尺寸失控。"""
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


def _app_dir() -> str:
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.abspath(__file__))


APP_DIR = _app_dir()
CONFIG_PATH = os.path.join(APP_DIR, "config.yaml")
BACKUP_DIR = os.path.join(APP_DIR, "config_backups")
SETTINGS_PATH = os.path.join(APP_DIR, "muter_gui_settings.json")
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_VALUE = "BackgroundMuter"
STARTUP_DIR = os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")),
                           r"Microsoft\Windows\Start Menu\Programs\Startup")
AUTOSTART_LNK = os.path.join(STARTUP_DIR, "静音工具.lnk")
DEFAULT_SETTINGS = {    "auto_start_muter": True,     # 打开管理器时自动把静音工具带起来
    "restart_after_add": True,    # 写入配置后重启静音工具
    "template": "standard",
    "filter_mode": "window",
    "auto_refresh": False,
}


def load_settings() -> dict:
    s = dict(DEFAULT_SETTINGS)
    try:
        with open(SETTINGS_PATH, encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            s.update({k: v for k, v in data.items() if k in DEFAULT_SETTINGS})
    except Exception:
        pass
    return s


def save_settings(data: dict) -> None:
    try:
        with open(SETTINGS_PATH, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
    except Exception:
        pass


def boot_autostart_exe() -> str:
    """读取启动文件夹里那个自启快捷方式指向的目标（没有则空串）。"""
    if not os.path.exists(AUTOSTART_LNK):
        return ""
    try:
        import win32com.client
        shell = win32com.client.Dispatch("WScript.Shell")
        return str(shell.CreateShortcut(AUTOSTART_LNK).TargetPath or "")
    except Exception:
        return ""


def set_boot_autostart(exe: str | None) -> bool:
    """开关开机自启（exe 为 None 时关闭）。

    用「启动文件夹里的快捷方式」而不是注册表 Run，原因很重要：
    这个程序是按 **工作目录** 去找 config.yaml 的，
    而注册表 Run 启动它时工作目录是 System32 —— 会读不到自己的配置，
    然后在那里重新生成一份默认配置，你的规则就全不生效了。
    快捷方式里写好「起始位置」，就能保证工作目录 = 程序所在目录。
    """
    # 顺手清理早期版本可能留下的注册表启动项
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
            try:
                winreg.DeleteValue(k, RUN_VALUE)
            except FileNotFoundError:
                pass
    except Exception:
        pass

    try:
        import win32com.client
        shell = win32com.client.Dispatch("WScript.Shell")
        if not exe:
            if os.path.exists(AUTOSTART_LNK):
                os.remove(AUTOSTART_LNK)
            return True
        os.makedirs(STARTUP_DIR, exist_ok=True)
        sc = shell.CreateShortcut(AUTOSTART_LNK)
        sc.TargetPath = exe
        sc.WorkingDirectory = os.path.dirname(exe)     # ★ 关键
        sc.IconLocation = f"{exe},0"
        sc.Description = "后台静音助手（开机自动启动）"
        sc.WindowStyle = 1
        sc.Save()
        return os.path.exists(AUTOSTART_LNK)
    except Exception:
        return False

TEMPLATE_STANDARD = {
    "mode": "standard",
    "fg_volume": "auto",
    "bg_volume": "0",
    "easing": "null",
}
TEMPLATE_DEFAULT = {"mode": "null"}


def find_muter_exe() -> str | None:
    """在当前目录里找 background_muter*.exe（排除本工具自身）。"""
    try:
        names = os.listdir(APP_DIR)
    except OSError:
        return None
    candidates = sorted(n for n in names if n.lower().startswith("background_muter")
                        and n.lower().endswith(".exe") and os.path.isfile(os.path.join(APP_DIR, n)))
    return os.path.join(APP_DIR, candidates[0]) if candidates else None


# --------------------------------------------------------------------------- #
# config.yaml 文本级读写（保留原有格式、注释、空行，只动 processes 段）
# --------------------------------------------------------------------------- #
def yaml_key(name: str) -> str:
    # Some valid Windows filenames are YAML tags, aliases or comments.
    if not name or name[0] in "!&*#%{}[]@|>'\"-?," or " #" in name:
        return json.dumps(name, ensure_ascii=False)
    return name


class Entry:
    __slots__ = ("name", "start", "end", "inline", "body")

    def __init__(self, name: str, start: int, inline: str = ""):
        self.name = name
        self.start = start          # 该条目首行在 lines 中的下标
        self.end = start + 1        # 该条目结束（不含）行下标
        self.inline = inline        # 形如 "  StarRail.exe: null" 里的 null
        self.body = []              # 缩进更深的行（原始文本）

    def summary(self) -> str:
        if self.inline:
            return "null（使用 default 设置）" if self.inline == "null" else self.inline
        text = "\n".join(self.body)
        fg = re.search(r"fg_volume\s*:\s*([^#\n]+)", text)
        bg = re.search(r"bg_volume\s*:\s*([^#\n]+)", text)
        ea = re.search(r"easing\s*:\s*([^#\n]+)", text)
        parts = []
        if fg:
            parts.append(f"前台 {fg.group(1).strip()}")
        if bg:
            parts.append(f"后台 {bg.group(1).strip()}")
        if ea:
            parts.append(f"easing {ea.group(1).strip()}")
        return " / ".join(parts) if parts else "（自定义）"

    def render(self) -> str:
        if self.inline:
            return f"  {yaml_key(self.name)}: {self.inline}"
        body = self.body if self.body else ["    fg_volume: auto", "", "    bg_volume: 0", "", "    easing: null"]
        return "\n".join([f"  {yaml_key(self.name)}:"] + body)


class ConfigDoc:
    """极简 YAML 片段管理：只解析 processes 段，其余内容原样保留。"""

    def __init__(self, path: str, *, empty=False):
        self.path = path
        self.bom = False
        self.newline = "\n"
        self.lines: list[str] = []
        self.proc_start: int | None = None
        self.proc_end: int | None = None
        self.entries: list[Entry] = []
        self.exists = not empty and os.path.exists(path)
        self.stamp = None
        self.load()

    # -- 读 ---------------------------------------------------------------- #
    def load(self) -> None:
        if not self.exists:
            self.lines = ["setting:", "  bg_scan_interval: 1", "  max_log_files: 3", "  setup_msg: false",
                          "default:", "  ignore: []", "  loop_interval: 0.2", "  fg_volume: 1",
                          "  bg_volume: 0", "  easing:", "    duration: 0.5",
                          "    steps: 50", "", "processes: {}", ""]
            self._parse()
            return
        with open(self.path, "rb") as f:
            data = f.read()
            self.stamp = os.fstat(f.fileno()).st_mtime_ns
        if data.startswith(b"\xef\xbb\xbf"):
            self.bom = True
            data = data[3:]
        text = data.decode("utf-8")
        self.newline = "\r\n" if "\r\n" in text else "\n"
        self.lines = text.replace("\r\n", "\n").split("\n")
        self._parse()

    def _parse(self) -> None:
        lines = self.lines
        self.entries = []
        self.proc_start = None
        self.proc_end = None
        for i, ln in enumerate(lines):
            if re.match(r"^processes\s*:\s*(?:\{\s*\}\s*)?(?:#.*)?$", ln):
                self.proc_start = i
                break
        if self.proc_start is None:                       # 没有 processes 段
            self.proc_start = len(lines)
            self.proc_end = len(lines)
            return
        end = len(lines)
        for i in range(self.proc_start + 1, len(lines)):
            ln = lines[i]
            if not ln.strip() or ln.lstrip().startswith("#"):
                continue
            if not ln[0].isspace():                       # 下一个顶层键
                end = i
                break
        self.proc_end = end

        base = None
        cur = None
        for i in range(self.proc_start + 1, end):
            ln = lines[i]
            if not ln.strip():
                continue
            indent = len(ln) - len(ln.lstrip())
            m = re.match(r"^\s*([^#\s][^:]*?)\s*:\s*(.*)$", ln)
            if m and (base is None or indent == base):
                if base is None:
                    base = indent
                if cur is not None:
                    cur.end = i
                name = m.group(1).strip()
                if name.startswith(('"', "'")):
                    import yaml
                    name = yaml.safe_load(name)
                cur = Entry(name, i, m.group(2).strip())
                self.entries.append(cur)
            elif cur is not None:
                cur.body.append(ln)
        if cur is not None:
            cur.end = end

    # -- 查 ---------------------------------------------------------------- #
    def names_lower(self) -> set[str]:
        return {e.name.lower() for e in self.entries}

    def find(self, name: str) -> Entry | None:
        low = name.lower()
        for e in self.entries:
            if e.name.lower() == low:
                return e
        return None

    # -- 写 ---------------------------------------------------------------- #
    def _ensure_section(self) -> None:
        if self.proc_start is None or self.proc_start >= len(self.lines):
            if self.lines and self.lines[-1].strip():
                self.lines.append("")
            if any(re.match(r"^processes\s*:", line) for line in self.lines):
                raise ValueError("请先把 processes 展开为多行规则。")
            self.lines.append("processes:")
            self.lines.append("")
            self._parse()

    def _block_lines(self, entry: Entry) -> list[str]:
        """把条目渲染成行（末尾带一个空行做分隔）。"""
        return entry.render().split("\n") + [""]

    def _commit(self) -> None:
        text = "\n".join(self.lines)
        data = text.encode("utf-8")
        if self.bom:
            data = b"\xef\xbb\xbf" + data
        if self.newline == "\r\n":
            data = data.replace(b"\n", b"\r\n")
        os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
        temp_path = self.path + ".tmp"
        with open(temp_path, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(temp_path, self.path)
        self.exists = True
        self.load()

    def backup(self) -> str | None:
        if not os.path.exists(self.path):
            return None
        os.makedirs(BACKUP_DIR, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
        dst = os.path.join(BACKUP_DIR, f"config_{stamp}.yaml")
        shutil.copy2(self.path, dst)
        return dst

    def add(self, name: str, template: dict) -> bool:
        return bool(self.add_many([name], template))

    @staticmethod
    def _make_entry(name, template):
        if template.get("mode") == "null":
            return Entry(name, 0, "null")
        entry = Entry(name, 0)
        entry.body = [
            f"    fg_volume: {template.get('fg_volume', 'auto')}", "",
            f"    bg_volume: {template.get('bg_volume', '0')}", "",
            f"    easing: {template.get('easing', 'null')}",
        ]
        return entry

    def add_many(self, names, template):
        known = self.names_lower()
        added, block = [], []
        for name in names:
            if name.lower() in known:
                continue
            known.add(name.lower())
            added.append(name)
            block.extend(self._block_lines(self._make_entry(name, template)))
        if not added:
            return []
        self._ensure_section()
        header = self.lines[self.proc_start]
        self.lines[self.proc_start] = re.sub(r"^(processes\s*:)\s*\{\s*\}", r"\1", header)
        insert_at = self.proc_end if self.proc_end is not None else len(self.lines)
        if insert_at > 0 and self.lines[insert_at - 1].strip():
            block.insert(0, "")          # 和上一条之间留个空行，跟手写的配置风格一致
        self.lines[insert_at:insert_at] = block
        self._commit()
        return added

    def remove(self, names: list[str]) -> int:
        """删除若干条目。"""
        lows = {n.lower() for n in names}
        targets = [e for e in self.entries if e.name.lower() in lows]
        if not targets:
            return 0
        # 按行号倒序删除，避免下标错乱
        for e in sorted(targets, key=lambda x: x.start, reverse=True):
            del self.lines[e.start:e.end]
        if len(targets) == len(self.entries):
            header = self.lines[self.proc_start]
            self.lines[self.proc_start] = header.replace(":", ": {}", 1)
        self._commit()
        return len(targets)

    def rename(self, old: str, new: str) -> bool:
        """只改名字，保留原有参数（用于修正大小写）。"""
        e = self.find(old)
        if e is None:
            return False
        other = self.find(new)
        if other is not None and other is not e:
            return False
        line = self.lines[e.start]
        indent = len(line) - len(line.lstrip())
        self.lines[e.start] = line[:indent] + f"{yaml_key(new)}:" + (f" {e.inline}" if e.inline else "")
        self._commit()
        return True

    def duplicates(self) -> list[str]:
        seen, dup = set(), []
        for e in self.entries:
            low = e.name.lower()
            if low in seen:
                dup.append(e.name)
            seen.add(low)
        return dup

    def update(self, name: str, template: dict) -> bool:
        e = self.find(name)
        if e is None:
            return False
        new = self._make_entry(e.name, template)
        self.lines[e.start:e.end] = self._block_lines(new)
        self._commit()
        return True


# --------------------------------------------------------------------------- #
# 进程枚举
# --------------------------------------------------------------------------- #
def window_titles_by_pid() -> dict[int, list[str]]:
    """枚举可见顶层窗口，返回 pid -> [标题] 映射。"""
    user32 = ctypes.windll.user32
    result: dict[int, list[str]] = {}
    WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.wintypes.HWND, ctypes.wintypes.LPARAM)

    def _cb(hwnd, _lparam):
        try:
            if not user32.IsWindowVisible(hwnd):
                return True
            n = user32.GetWindowTextLengthW(hwnd)
            if n <= 0:
                return True
            buf = ctypes.create_unicode_buffer(n + 1)
            user32.GetWindowTextW(hwnd, buf, n + 1)
            title = buf.value.strip()
            if not title:
                return True
            pid = ctypes.wintypes.DWORD(0)
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            result.setdefault(int(pid.value), [])
            if title not in result[int(pid.value)]:
                result[int(pid.value)].append(title)
        except Exception:
            pass
        return True

    try:
        user32.EnumWindows(WNDENUMPROC(_cb), 0)
    except Exception:
        pass
    return result


def _is_system_path(path: str) -> bool:
    if not path:
        return False
    low = path.lower()
    win = os.environ.get("SystemRoot", r"C:\Windows").lower()
    return low.startswith(win + "\\") or "\\windowsapps\\" in low


def collect_processes(window_only=False) -> list[dict]:
    """汇总当前进程（同名合并），带窗口标题、内存、路径、是否系统进程。"""
    if psutil is None:
        return []
    titles = window_titles_by_pid()
    rows: dict[str, dict] = {}
    if window_only:
        processes=[]
        for pid in titles:
            try: processes.append(psutil.Process(pid))
            except (psutil.NoSuchProcess,psutil.AccessDenied): pass
    else:
        processes = list(psutil.process_iter(["pid", "name", "exe", "memory_info"]))
    discovered = {proc.pid for proc in processes}
    # Window owners can be absent from a cached/filtered process enumeration.
    # Resolve these known PIDs separately before grouping by executable name.
    for pid in titles:
        if pid not in discovered:
            try:
                processes.append(psutil.Process(pid))
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                pass
    for proc in processes:
        try:
            info = getattr(proc, 'info', None) or proc.as_dict(["pid", "name", "exe", "memory_info"], ad_value=None)
            name = info.get("name") or ""
            if not name:
                continue
            pid = int(info["pid"])
            exe = info.get("exe") or ""
            mem = 0
            mi = info.get("memory_info")
            if mi is not None:
                mem = int(getattr(mi, "rss", 0) or 0)
        except Exception:
            continue
        key = name.lower()
        row = rows.get(key)
        if row is None:
            row = rows[key] = {
                "name": name, "pids": [], "titles": [], "mem": 0, "path": "",
                "system": _is_system_path(exe),
            }
        row["pids"].append(pid)
        row["mem"] += mem
        if exe and not row["path"]:
            row["path"] = exe
        for t in titles.get(pid, []):
            if t not in row["titles"]:
                row["titles"].append(t)
    out = []
    for row in rows.values():
        row["has_window"] = bool(row["titles"])
        out.append(row)
    return out


def fmt_mem(n: int) -> str:
    if not n:
        return ""
    f = float(n)
    for unit in ("B", "KB", "MB", "GB"):
        if f < 1024 or unit == "GB":
            return f"{f:.0f} {unit}" if unit in ("B", "KB", "MB") else f"{f:.1f} GB"
        f /= 1024
    return f"{f:.1f} GB"


# --------------------------------------------------------------------------- #
# 主界面
# --------------------------------------------------------------------------- #
from modern_ui import build_app
App = build_app(sys.modules[__name__])


def selftest() -> int:
    import tempfile
    with tempfile.TemporaryDirectory() as folder:
        path = os.path.join(folder, "config.yaml")
        if os.path.isfile(CONFIG_PATH):
            shutil.copyfile(CONFIG_PATH, path)
        return _test_copy(path)


def _test_copy(path):
    doc = ConfigDoc(path)
    before = [e.name for e in doc.entries]
    print(f"解析到 {len(before)} 个条目：{before[:5]}{' ...' if len(before) > 5 else ''}")
    print(f"processes 段: 第 {doc.proc_start} 行 ~ 第 {doc.proc_end} 行")

    fake = "__selftest_dummy__.exe"
    if not doc.add(fake, TEMPLATE_STANDARD): raise AssertionError("新增失败")
    doc2 = ConfigDoc(path)
    assert fake in [e.name for e in doc2.entries], "写入后读不到新条目"
    got = doc2.find(fake)
    print(f"新增成功，摘要: {got.summary()}")

    if not doc2.update(fake, TEMPLATE_DEFAULT): raise AssertionError("更新失败")
    doc3 = ConfigDoc(path)
    assert doc3.find(fake).inline == "null", "更新为 null 失败"
    print("更新为 null 成功")

    assert doc3.remove([fake]) == 1, "删除失败"
    doc4 = ConfigDoc(path)
    assert fake not in [e.name for e in doc4.entries], "删除后仍在"
    after = [e.name for e in doc4.entries]
    print(f"删除成功，剩余 {len(after)} 个条目")
    assert before == after, f"条目顺序/内容被破坏：{before} != {after}"

    # 大小写重命名（体检修正用）
    assert doc4.add("CaseTest.exe", TEMPLATE_STANDARD), "新增大小写测试条目失败"
    d5 = ConfigDoc(path)
    assert d5.rename("CaseTest.exe", "casetest.exe"), "重命名失败"
    d6 = ConfigDoc(path)
    e6 = d6.find("casetest.exe")
    assert e6 is not None, "重命名后找不到新名字"
    assert e6.summary() == "前台 auto / 后台 0 / easing null", f"重命名丢了参数：{e6.summary()}"
    assert d6.remove(["casetest.exe"]) == 1, "清理大小写测试条目失败"
    print("大小写重命名测试通过（参数保留）")

    try:
        import yaml
        with open(path, encoding="utf-8") as f:
            data = yaml.safe_load(f)
        assert "processes" in data and len(data["processes"]) == len(after), "PyYAML 校验不一致"
        print(f"PyYAML 校验通过，processes 条目数 = {len(data['processes'])}")
    except ImportError:
        print("（未安装 PyYAML，跳过 YAML 校验）")

    print("SELFTEST OK")
    return 0


def main() -> int:
    if "--selftest" in sys.argv:
        return selftest()
    import logging
    from logging.handlers import RotatingFileHandler
    os.makedirs(os.path.join(APP_DIR, 'logs'), exist_ok=True)
    logger = logging.getLogger('muter.manager')
    logger.setLevel(logging.INFO)
    handler = RotatingFileHandler(os.path.join(APP_DIR, 'logs', 'manager.log'), maxBytes=262144, backupCount=1, encoding='utf-8')
    handler.setFormatter(logging.Formatter('%(asctime)s %(levelname)s %(message)s'))
    logger.addHandler(handler)
    logger.info('Starting modern manager: %s', APP_DIR)
    if psutil is None:
        logger.warning('psutil unavailable')
    enable_dpi_awareness()
    root = tk.Tk()
    root.withdraw()
    root.attributes('-alpha',0.0)
    app = App(root)
    def callback_error(exc, value, tb):
        logger.error('UI callback failed', exc_info=(exc, value, tb))
        app.toast('操作未完成，请查看 logs/manager.log。', error=True)
    root.report_callback_exception = callback_error
    app.present_window()
    logger.info('Modern interface ready')
    root.mainloop()
    logger.info('Manager closed')
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
