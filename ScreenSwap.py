"""
ScreenSwap.py — Windows 一键互换两块屏幕上的窗口（带托盘图标 + 自动开机自启）
灵感来源：macOS 的 ScreenSwap.spoon；本程序为 Windows 原创实现（由 AI 辅助编写）。

依赖：只用 Python 自带标准库（ctypes + winreg），不需要 pip 安装任何东西。
默认热键：Ctrl + Alt + 空格  （互换两块屏的窗口）
         Ctrl + Alt + Q     （退出后台程序）
其他操作：右下角托盘图标右键菜单 → 可开关“开机自启动”、立即互换、退出。
"""

import ctypes
from ctypes import wintypes
import datetime
import os
import sys
import time
import traceback
import winreg

# 无窗口模式下 sys.stdout 为 None，重定向防止报错
if sys.stdout is None:
    sys.stdout = open(os.devnull, "w", encoding="utf-8")
if sys.stderr is None:
    sys.stderr = open(os.devnull, "w", encoding="utf-8")

LOG_PATH = os.path.join(os.environ.get("TEMP", r"C:\Windows\Temp"), "ScreenSwap.log")


def log(msg):
    """写一行带时间的日志到临时目录，排查问题时用；日志写失败不影响功能"""
    try:
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write(f"[{datetime.datetime.now():%Y-%m-%d %H:%M:%S}] {msg}\n")
    except Exception:
        pass


# ============================================================
# 1. 可调配置（想改快捷键就改这几行）
# ============================================================
# MOD_CONTROL=0x0002, MOD_ALT=0x0001, MOD_SHIFT=0x0004, MOD_WIN=0x0008
SWAP_MODIFIERS = 0x0002 | 0x0001   # Ctrl + Alt（不用 Ctrl+Alt+A，避开 QQ 截图）
SWAP_VK = 0x20                     # 0x20 = 空格键（VK_SPACE）
QUIT_MODIFIERS = 0x0002 | 0x0001   # Ctrl + Alt
QUIT_VK = ord("Q")                 # Q 键

APP_REG_NAME = "ScreenSwap"        # 注册表自启项的名称
HOTKEY_ID_SWAP = 1
HOTKEY_ID_QUIT = 2
WM_HOTKEY = 0x0312                 # 系统热键消息编号

# 托盘消息与菜单命令编号
WM_APP = 0x0400
WM_TRAY = WM_APP + 1               # 自定义：托盘图标回调消息
WM_RBUTTONUP = 0x0205              # 鼠标右键松开
WM_COMMAND = 0x0111                # 菜单项被点击
WM_DESTROY = 0x0002                # 窗口销毁
WM_NULL = 0x0000
ID_MENU_SWAP = 1001                # 菜单：立即互换一次
ID_MENU_AUTOSTART = 1002           # 菜单：开关“开机自启动”
ID_MENU_EXIT = 1003                # 菜单：退出

# ============================================================
# 2. Win32 结构体与函数声明（ctypes 桥接 C 接口）
# ============================================================
user32 = ctypes.windll.user32
dwmapi = ctypes.windll.dwmapi
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
shell32 = ctypes.windll.shell32

# LRESULT 在 64 位系统是 64 位整数，用 c_ssize_t 自动适配 32/64 位，防止指针被截断
LRESULT = ctypes.c_ssize_t
# 定义窗口过程（WndProc）回调函数类型：Windows 每收到发给本窗口的消息就调用它
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
# 全局变量保存 WNDPROC 引用，防止被 Python 垃圾回收（回收后 Windows 再回调会崩溃）
_G_WNDPROC_REF = None


class MONITORINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("rcMonitor", wintypes.RECT),  # 整块屏幕范围（含任务栏）
        ("rcWork", wintypes.RECT),     # 工作区（扣掉任务栏）
        ("dwFlags", wintypes.DWORD),
    ]


class WNDCLASSW(ctypes.Structure):
    """注册窗口类用的结构体（托盘需要一个隐藏的“消息窗口”来接收菜单点击事件）"""
    _fields_ = [
        ("style", wintypes.UINT),
        ("lpfnWndProc", ctypes.c_void_p),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", wintypes.HINSTANCE),
        ("hIcon", wintypes.HANDLE),
        ("hCursor", wintypes.HANDLE),
        ("hbrBackground", wintypes.HANDLE),
        ("lpszMenuName", wintypes.LPCWSTR),
        ("lpszClassName", wintypes.LPCWSTR),
    ]


class POINT(ctypes.Structure):
    _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]


class MSG(ctypes.Structure):
    _fields_ = [
        ("hwnd", wintypes.HWND),
        ("message", wintypes.UINT),
        ("wParam", wintypes.WPARAM),
        ("lParam", wintypes.LPARAM),
        ("time", wintypes.DWORD),
        ("pt", POINT),
    ]


class NOTIFYICONDATAW(ctypes.Structure):
    """系统托盘图标（气泡图标）的数据结构"""
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("hWnd", wintypes.HWND),
        ("uID", wintypes.UINT),
        ("uFlags", wintypes.DWORD),
        ("uCallbackMessage", wintypes.UINT),
        ("hIcon", wintypes.HICON),
        ("szTip", wintypes.WCHAR * 128),
        ("dwState", wintypes.DWORD),
        ("dwStateMask", wintypes.DWORD),
        ("szInfo", wintypes.WCHAR * 256),
        ("uVersion", wintypes.UINT),
        ("szInfoTitle", wintypes.WCHAR * 64),
        ("dwInfoFlags", wintypes.DWORD),
        ("guidItem", ctypes.c_byte * 16),
        ("hBalloonIcon", wintypes.HICON),
    ]


# 常用 Win32 常量
SWP_NOZORDER = 0x0004
SWP_NOACTIVATE = 0x0010
SWP_FRAMECHANGED = 0x0020
SW_RESTORE = 9
SW_MAXIMIZE = 3
SW_HIDE = 0
GWL_EXSTYLE = -20
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_APPWINDOW = 0x00040000
DWMWA_CLOAKED = 14
DWMWA_EXTENDED_FRAME_BOUNDS = 9
MONITOR_DEFAULTTONEAREST = 2

NIM_ADD = 0
NIM_DELETE = 2
NIF_MESSAGE = 0x0001
NIF_ICON = 0x0002
NIF_TIP = 0x0004

# 菜单样式标志
MF_STRING = 0x0000
MF_CHECKED = 0x0008
MF_SEPARATOR = 0x0800
TPM_RIGHTBUTTON = 0x0002

ERROR_ALREADY_EXISTS = 183

# --- 声明参数与返回值类型（64 位下不声明句柄类 restype 会导致截断崩溃）---
user32.EnumWindows.argtypes = [ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM), wintypes.LPARAM]
user32.EnumDisplayMonitors.argtypes = [wintypes.HDC, ctypes.c_void_p, ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HMONITOR, wintypes.HDC, ctypes.POINTER(wintypes.RECT), wintypes.LPARAM), wintypes.LPARAM]
user32.GetMonitorInfoW.argtypes = [wintypes.HMONITOR, ctypes.POINTER(MONITORINFO)]
user32.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
user32.MonitorFromWindow.restype = wintypes.HMONITOR
user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
user32.IsWindowVisible.argtypes = [wintypes.HWND]
user32.IsIconic.argtypes = [wintypes.HWND]
user32.IsZoomed.argtypes = [wintypes.HWND]
user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
user32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.UINT]
user32.BeginDeferWindowPos.argtypes = [ctypes.c_int]
user32.BeginDeferWindowPos.restype = wintypes.HANDLE
user32.DeferWindowPos.argtypes = [wintypes.HANDLE, wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.UINT]
user32.DeferWindowPos.restype = wintypes.HANDLE
user32.EndDeferWindowPos.argtypes = [wintypes.HANDLE]
user32.RegisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT]
user32.UnregisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int]
user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
user32.DefWindowProcW.restype = LRESULT
user32.RegisterClassW.argtypes = [ctypes.POINTER(WNDCLASSW)]
user32.CreateWindowExW.argtypes = [wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, ctypes.c_void_p]
user32.CreateWindowExW.restype = wintypes.HWND
user32.DestroyWindow.argtypes = [wintypes.HWND]
user32.GetMessageW.argtypes = [ctypes.POINTER(MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
user32.TranslateMessage.argtypes = [ctypes.POINTER(MSG)]
user32.DispatchMessageW.argtypes = [ctypes.POINTER(MSG)]
user32.PostQuitMessage.argtypes = [ctypes.c_int]
user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
user32.SetForegroundWindow.argtypes = [wintypes.HWND]
user32.CreatePopupMenu.restype = wintypes.HMENU
user32.AppendMenuW.argtypes = [wintypes.HMENU, wintypes.UINT, ctypes.c_size_t, wintypes.LPCWSTR]
user32.TrackPopupMenu.argtypes = [wintypes.HMENU, wintypes.UINT, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.HWND, ctypes.c_void_p]
user32.DestroyMenu.argtypes = [wintypes.HMENU]
user32.LoadIconW.argtypes = [wintypes.HINSTANCE, ctypes.c_void_p]
user32.LoadIconW.restype = wintypes.HICON
user32.GetCursorPos.argtypes = [ctypes.POINTER(POINT)]
dwmapi.DwmGetWindowAttribute.argtypes = [wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD]
shell32.Shell_NotifyIconW.argtypes = [wintypes.DWORD, ctypes.POINTER(NOTIFYICONDATAW)]
kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
kernel32.GetModuleHandleW.restype = wintypes.HINSTANCE
kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
kernel32.CreateMutexW.restype = wintypes.HANDLE
kernel32.GetConsoleWindow.argtypes = []
kernel32.GetConsoleWindow.restype = wintypes.HWND


def set_dpi_awareness():
    """开启高分屏物理像素坐标（防止 125%/150% 缩放导致位置计算偏差）"""
    try:
        user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    except Exception:
        pass


# ============================================================
# 3. 开机自启动管理（写入当前用户的 Run 注册表项，无需管理员权限）
# ============================================================
def get_launch_command():
    """
    生成开机自启时要执行的命令行。
    - 如果是打包好的 exe：直接运行 exe 自己。
    - 如果是 Python 脚本：优先找旁边的 pythonw.exe（无窗口），找不到再用当前解释器。
    """
    if getattr(sys, "frozen", False):
        return f'"{sys.executable}"'
    py_dir = os.path.dirname(sys.executable)
    pythonw = os.path.join(py_dir, "pythonw.exe")
    exe = pythonw if os.path.exists(pythonw) else sys.executable
    script_path = os.path.abspath(__file__)
    return f'"{exe}" "{script_path}"'


def is_autostart_enabled():
    """读取注册表，判断“开机自启动”是否已开启"""
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Run", 0, winreg.KEY_READ) as key:
            val, _ = winreg.QueryValueEx(key, APP_REG_NAME)
            return bool(val)
    except OSError:
        return False


def set_autostart(enabled):
    """开启或关闭开机自启动；写入失败记日志不崩溃"""
    try:
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Run", 0, winreg.KEY_SET_VALUE) as key:
            if enabled:
                winreg.SetValueEx(key, APP_REG_NAME, 0, winreg.REG_SZ, get_launch_command())
            else:
                try:
                    winreg.DeleteValue(key, APP_REG_NAME)
                except FileNotFoundError:
                    pass
        log(f"开机自启动已{'开启' if enabled else '关闭'}")
        return True
    except OSError as e:
        log(f"修改开机自启动失败: {e}")
        return False


# ============================================================
# 4. 读取显示器和窗口（纯只读）
# ============================================================
def get_monitors():
    monitors = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HMONITOR, wintypes.HDC, ctypes.POINTER(wintypes.RECT), wintypes.LPARAM)
    def monitor_callback(hmon, hdc, rect_ptr, lparam):
        mi = MONITORINFO()
        mi.cbSize = ctypes.sizeof(MONITORINFO)
        user32.GetMonitorInfoW(hmon, ctypes.byref(mi))
        monitors.append({
            "handle": int(hmon),
            "work_left": mi.rcWork.left,
            "work_top": mi.rcWork.top,
            "work_width": mi.rcWork.right - mi.rcWork.left,
            "work_height": mi.rcWork.bottom - mi.rcWork.top,
            "mon_left": mi.rcMonitor.left,
            "mon_top": mi.rcMonitor.top,
            "mon_width": mi.rcMonitor.right - mi.rcMonitor.left,
            "mon_height": mi.rcMonitor.bottom - mi.rcMonitor.top,
            "is_primary": bool(mi.dwFlags & 1),
        })
        return True

    user32.EnumDisplayMonitors(None, None, monitor_callback, 0)
    monitors.sort(key=lambda m: (not m["is_primary"], m["work_left"]))
    return monitors


def is_cloaked(hwnd):
    cloaked = wintypes.DWORD(0)
    hr = dwmapi.DwmGetWindowAttribute(wintypes.HWND(hwnd), DWMWA_CLOAKED, ctypes.byref(cloaked), ctypes.sizeof(cloaked))
    return hr == 0 and cloaked.value != 0


def collect_swappable_windows():
    handles = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def enum_callback(hwnd, lparam):
        hwnd_val = int(hwnd)
        if not user32.IsWindowVisible(hwnd) or user32.IsIconic(hwnd):
            return True
        if user32.GetWindowTextLengthW(hwnd) == 0 or is_cloaked(hwnd):
            return True
        buf = ctypes.create_unicode_buffer(256)
        user32.GetClassNameW(hwnd, buf, 256)
        if buf.value in ("Shell_TrayWnd", "Shell_SecondaryTrayWnd", "Progman", "WorkerW", "Windows.UI.Core.CoreWindow"):
            return True
        ex_style = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
        if (ex_style & WS_EX_TOOLWINDOW) and not (ex_style & WS_EX_APPWINDOW):
            return True
        handles.append(hwnd_val)
        return True

    user32.EnumWindows(enum_callback, 0)
    return handles


# ============================================================
# 5. 生成移动计划 & 执行（先算快照再统一批量移动，互不干扰）
# ============================================================
def scale_rect(rect_left, rect_top, rect_w, rect_h, src_mon, dst_mon):
    rel_x = (rect_left - src_mon["work_left"]) / src_mon["work_width"]
    rel_y = (rect_top - src_mon["work_top"]) / src_mon["work_height"]
    rel_w = rect_w / src_mon["work_width"]
    rel_h = rect_h / src_mon["work_height"]
    new_x = dst_mon["work_left"] + round(rel_x * dst_mon["work_width"])
    new_y = dst_mon["work_top"] + round(rel_y * dst_mon["work_height"])
    new_w = max(50, round(rel_w * dst_mon["work_width"]))
    new_h = max(50, round(rel_h * dst_mon["work_height"]))
    return new_x, new_y, new_w, new_h


def get_visible_rect(hwnd):
    """用 DWM 可见边框计算，避开 Win10/11 四周隐形拖拽边框带来的累积偏移"""
    rc = wintypes.RECT()
    hwnd_c = hwnd if isinstance(hwnd, wintypes.HWND) else wintypes.HWND(hwnd)
    hr = dwmapi.DwmGetWindowAttribute(hwnd_c, DWMWA_EXTENDED_FRAME_BOUNDS, ctypes.byref(rc), ctypes.sizeof(rc))
    if hr != 0:
        user32.GetWindowRect(hwnd_c, ctypes.byref(rc))
    return rc


def make_swap_plan(monitors):
    if len(monitors) != 2:
        raise RuntimeError(f"当前检测到 {len(monitors)} 块屏幕，本工具只支持 2 块屏幕互换。")
    mon0, mon1 = monitors[0], monitors[1]
    plan = []

    for hwnd in collect_swappable_windows():
        hwnd_c = wintypes.HWND(hwnd)
        hmon = int(user32.MonitorFromWindow(hwnd_c, MONITOR_DEFAULTTONEAREST))
        if hmon == mon0["handle"]:
            src, dst = mon0, mon1
        elif hmon == mon1["handle"]:
            src, dst = mon1, mon0
        else:
            continue

        outer = wintypes.RECT()
        if not user32.GetWindowRect(hwnd_c, ctypes.byref(outer)):
            continue
        outer_w = outer.right - outer.left
        outer_h = outer.bottom - outer.top
        if outer_w <= 0 or outer_h <= 0:
            continue

        is_max = bool(user32.IsZoomed(hwnd_c))
        is_fullscreen = (not is_max
                         and outer.left <= src["mon_left"] + 3
                         and outer.top <= src["mon_top"] + 3
                         and outer_w >= src["mon_width"] - 3
                         and outer_h >= src["mon_height"] - 3)

        if is_fullscreen:
            kind = "fullscreen"
            pos = (dst["mon_left"], dst["mon_top"], dst["mon_width"], dst["mon_height"])
            extra_flags = SWP_FRAMECHANGED
        elif is_max:
            kind = "maximized"
            pos = (dst["work_left"], dst["work_top"], dst["work_width"], dst["work_height"])
            extra_flags = 0
        else:
            kind = "normal"
            vis = get_visible_rect(hwnd_c)
            vis_w, vis_h = vis.right - vis.left, vis.bottom - vis.top
            new_vx, new_vy, new_vw, new_vh = scale_rect(vis.left, vis.top, vis_w, vis_h, src, dst)
            margin_x = min(80, new_vw // 4)
            new_vx = max(dst["work_left"] - (new_vw - margin_x), min(new_vx, dst["work_left"] + dst["work_width"] - margin_x))
            new_vy = max(dst["work_top"], min(new_vy, dst["work_top"] + dst["work_height"] - margin_x))
            pad_left, pad_top = outer.left - vis.left, outer.top - vis.top
            pos = (new_vx - pad_left, new_vy - pad_top, new_vw + (outer_w - vis_w), new_vh + (outer_h - vis_h))
            extra_flags = 0

        plan.append({"hwnd": hwnd, "was_maximized": is_max, "pos": pos, "extra_flags": extra_flags})
    return plan


def apply_swap_plan(plan):
    for item in plan:
        if item["was_maximized"]:
            user32.ShowWindow(wintypes.HWND(item["hwnd"]), SW_RESTORE)

    if plan:
        hdwp = user32.BeginDeferWindowPos(len(plan))
        if hdwp:
            for item in plan:
                x, y, w, h = item["pos"]
                flags = SWP_NOZORDER | SWP_NOACTIVATE | item["extra_flags"]
                new_hdwp = user32.DeferWindowPos(hdwp, wintypes.HWND(item["hwnd"]), None, x, y, w, h, flags)
                if new_hdwp:
                    hdwp = new_hdwp
            user32.EndDeferWindowPos(hdwp)
        else:
            for item in plan:
                x, y, w, h = item["pos"]
                user32.SetWindowPos(wintypes.HWND(item["hwnd"]), None, x, y, w, h, SWP_NOZORDER | SWP_NOACTIVATE | item["extra_flags"])

    for item in plan:
        if item["was_maximized"]:
            user32.ShowWindow(wintypes.HWND(item["hwnd"]), SW_MAXIMIZE)


def do_swap_safely():
    """执行一次互换，捕获异常写日志，供热键和托盘菜单共用"""
    try:
        plan = make_swap_plan(get_monitors())
        apply_swap_plan(plan)
        log(f"已互换 {len(plan)} 个窗口。")
    except Exception:
        log("互换出错:\n" + traceback.format_exc())


# ============================================================
# 6. 托盘图标与右键菜单（让开关自启和退出像普通软件一样直观）
# ============================================================
def create_tray_icon(hwnd):
    nid = NOTIFYICONDATAW()
    nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
    nid.hWnd = hwnd
    nid.uID = 1
    nid.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP
    nid.uCallbackMessage = WM_TRAY
    # LoadIconW(NULL, 1)：加载系统自带的 IDI_APPLICATION 图标（数字 1 用指针形式传入）
    nid.hIcon = user32.LoadIconW(None, ctypes.c_void_p(1))
    nid.szTip = "ScreenSwap - Ctrl+Alt+空格 互换双屏"
    shell32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(nid))


def remove_tray_icon(hwnd):
    nid = NOTIFYICONDATAW()
    nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
    nid.hWnd = hwnd
    nid.uID = 1
    shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(nid))


def show_tray_menu(hwnd):
    """在鼠标当前位置弹出托盘右键菜单"""
    menu = user32.CreatePopupMenu()
    user32.AppendMenuW(menu, MF_STRING, ID_MENU_SWAP, "立即互换一次")
    # 根据当前注册表状态决定是否打勾（MF_CHECKED）
    flags = MF_STRING | (MF_CHECKED if is_autostart_enabled() else 0)
    user32.AppendMenuW(menu, flags, ID_MENU_AUTOSTART, "开机自动启动")
    user32.AppendMenuW(menu, MF_SEPARATOR, 0, None)
    user32.AppendMenuW(menu, MF_STRING, ID_MENU_EXIT, "退出 ScreenSwap")

    pt = POINT()
    user32.GetCursorPos(ctypes.byref(pt))
    # Windows 规定弹右键菜单前先把本窗口设为前台窗口，否则点击别处菜单不消失
    user32.SetForegroundWindow(hwnd)
    user32.TrackPopupMenu(menu, TPM_RIGHTBUTTON, pt.x, pt.y, 0, hwnd, None)
    user32.PostMessageW(hwnd, WM_NULL, 0, 0)
    user32.DestroyMenu(menu)


# WndProc 用到的共享状态（保存 hwnd 供热键线程查找退出）
_TRAY_STATE = {"hwnd": None, "last_swap": 0.0}


@WNDPROC
def _wnd_proc(hwnd, msg, wparam, lparam):
    global _G_WNDPROC_REF
    if msg == WM_TRAY:
        # lParam 是鼠标在托盘图标上的消息类型（右键抬起就弹菜单）
        if lparam == WM_RBUTTONUP:
            show_tray_menu(hwnd)
        return 0
    elif msg == WM_COMMAND:
        cmd_id = wparam & 0xFFFF  # 低 16 位是菜单项 ID
        if cmd_id == ID_MENU_SWAP:
            do_swap_safely()
        elif cmd_id == ID_MENU_AUTOSTART:
            set_autostart(not is_autostart_enabled())
        elif cmd_id == ID_MENU_EXIT:
            log("用户从托盘菜单选择退出。")
            user32.DestroyWindow(hwnd)
        return 0
    elif msg == WM_DESTROY:
        remove_tray_icon(hwnd)
        user32.PostQuitMessage(0)  # 发出退出信号让 GetMessageW 循环结束
        return 0
    return user32.DefWindowProcW(hwnd, msg, wparam, lparam)


def create_message_window():
    """创建并注册一个隐藏窗口专门接收托盘回调和菜单点击消息"""
    global _G_WNDPROC_REF
    _G_WNDPROC_REF = _wnd_proc  # 保存引用防 GC
    wc = WNDCLASSW()
    wc.lpfnWndProc = ctypes.cast(_G_WNDPROC_REF, ctypes.c_void_p).value
    wc.hInstance = kernel32.GetModuleHandleW(None)
    wc.lpszClassName = "ScreenSwapTrayClass"
    user32.RegisterClassW(ctypes.byref(wc))
    # 窗口样式传 0（不带 WS_VISIBLE），所以它永远不会显示在屏幕上
    hwnd = user32.CreateWindowExW(0, wc.lpszClassName, "ScreenSwap", 0, 0, 0, 0, 0, None, None, wc.hInstance, None)
    _TRAY_STATE["hwnd"] = hwnd
    create_tray_icon(hwnd)
    return hwnd


# ============================================================
# 7. 主程序：单实例保护 + 自动开启自启 + 消息循环
# ============================================================
def main():
    set_dpi_awareness()

    # 单实例锁：已有一个在跑就直接退出，避免重复双击抢热键
    mutex = kernel32.CreateMutexW(None, False, "Local\\ScreenSwap_SingleInstance_Mutex")
    if ctypes.get_last_error() == ERROR_ALREADY_EXISTS:
        log("检测到已有实例在运行，本次启动忽略。")
        return

    # 如果是双击 .py 弹出了黑色控制台窗口，立刻把它藏起来（后台运行更干净）
    console_hwnd = kernel32.GetConsoleWindow()
    if console_hwnd:
        user32.ShowWindow(console_hwnd, SW_HIDE)

    log("=== ScreenSwap 启动 ===")
    # 像普通软件一样：运行即默认开启开机自启，可在托盘菜单里关掉
    set_autostart(True)

    if not user32.RegisterHotKey(None, HOTKEY_ID_SWAP, SWAP_MODIFIERS, SWAP_VK):
        log("热键 Ctrl+Alt+Space 注册失败，可能被其他软件占用！")
    if not user32.RegisterHotKey(None, HOTKEY_ID_QUIT, QUIT_MODIFIERS, QUIT_VK):
        log("退出热键 Ctrl+Alt+Q 注册失败。")

    hwnd = create_message_window()
    log(f"托盘与热键就绪，进入消息循环（hwnd={hwnd}）。")

    msg = MSG()
    last_swap_time = 0.0
    while True:
        ret = user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
        if ret <= 0:
            log(f"消息循环收到退出信号（ret={ret}）。")
            break
        if msg.message == WM_HOTKEY:
            if msg.wParam == HOTKEY_ID_SWAP:
                now = time.monotonic()
                if now - last_swap_time >= 0.35:  # 0.35 秒防抖
                    last_swap_time = now
                    do_swap_safely()
            elif msg.wParam == HOTKEY_ID_QUIT:
                log("收到退出热键，正常退出。")
                if _TRAY_STATE["hwnd"]:
                    remove_tray_icon(_TRAY_STATE["hwnd"])
                break
        user32.TranslateMessage(ctypes.byref(msg))
        user32.DispatchMessageW(ctypes.byref(msg))

    user32.UnregisterHotKey(None, HOTKEY_ID_SWAP)
    user32.UnregisterHotKey(None, HOTKEY_ID_QUIT)


if __name__ == "__main__":
    try:
        main()
    except BaseException:
        log("未捕获的致命异常:\n" + traceback.format_exc())
        raise
