"""Windows 底層：找遊戲視窗、抓畫面、點擊、拖曳、熱鍵。

所有座標都以 1920x1080 的遊戲畫面為基準；視窗不是這個大小時會自動換算。
"""
import ctypes
import time
from ctypes import wintypes as wt

import cv2
import numpy as np

REF_W, REF_H = 1920, 1080

user32 = ctypes.WinDLL("user32", use_last_error=True)
gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)

# 座標一律用螢幕實體像素，避免螢幕縮放 (125%/150%) 造成點歪
try:
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
except Exception:
    user32.SetProcessDPIAware()

WNDENUMPROC = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
PPOINT = ctypes.POINTER(wt.POINT)


def _sig(func, argtypes, restype=wt.BOOL):
    func.argtypes, func.restype = argtypes, restype


_sig(user32.EnumWindows, [WNDENUMPROC, wt.LPARAM])
_sig(user32.GetWindowTextLengthW, [wt.HWND], ctypes.c_int)
_sig(user32.GetWindowTextW, [wt.HWND, wt.LPWSTR, ctypes.c_int], ctypes.c_int)
_sig(user32.IsWindowVisible, [wt.HWND])
_sig(user32.IsWindow, [wt.HWND])
_sig(user32.IsIconic, [wt.HWND])
_sig(user32.GetClientRect, [wt.HWND, ctypes.POINTER(wt.RECT)])
_sig(user32.ClientToScreen, [wt.HWND, PPOINT])
_sig(user32.GetDC, [wt.HWND], wt.HDC)
_sig(user32.ReleaseDC, [wt.HWND, wt.HDC], ctypes.c_int)
_sig(user32.WindowFromPoint, [wt.POINT], wt.HWND)
_sig(user32.GetAncestor, [wt.HWND, wt.UINT], wt.HWND)
_sig(user32.GetForegroundWindow, [], wt.HWND)
_sig(user32.SetForegroundWindow, [wt.HWND])
_sig(user32.SetCursorPos, [ctypes.c_int, ctypes.c_int])
_sig(user32.GetCursorPos, [PPOINT])
_sig(user32.mouse_event, [wt.DWORD, wt.DWORD, wt.DWORD, wt.DWORD, ctypes.c_size_t], None)
_sig(user32.keybd_event, [wt.BYTE, wt.BYTE, wt.DWORD, ctypes.c_size_t], None)
_sig(user32.MapVirtualKeyW, [wt.UINT, wt.UINT], wt.UINT)
_sig(user32.GetAsyncKeyState, [ctypes.c_int], ctypes.c_short)
_sig(gdi32.CreateCompatibleDC, [wt.HDC], wt.HDC)
_sig(gdi32.CreateCompatibleBitmap, [wt.HDC, ctypes.c_int, ctypes.c_int], wt.HBITMAP)
_sig(gdi32.SelectObject, [wt.HDC, wt.HGDIOBJ], wt.HGDIOBJ)
_sig(gdi32.BitBlt, [wt.HDC] + [ctypes.c_int] * 4 + [wt.HDC, ctypes.c_int, ctypes.c_int, wt.DWORD])
_sig(gdi32.GetDIBits, [wt.HDC, wt.HBITMAP, wt.UINT, wt.UINT, ctypes.c_void_p, ctypes.c_void_p, wt.UINT], ctypes.c_int)
_sig(gdi32.DeleteObject, [wt.HGDIOBJ])
_sig(gdi32.DeleteDC, [wt.HDC])

GA_ROOT = 2
SRCCOPY = 0x00CC0020
MOUSEEVENTF_MOVE, MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP = 0x0001, 0x0002, 0x0004
KEYEVENTF_KEYUP, KEYEVENTF_SCANCODE = 0x0002, 0x0008
VK_MENU, VK_ESCAPE, VK_F8, VK_F9 = 0x12, 0x1B, 0x77, 0x78


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wt.DWORD), ("biWidth", wt.LONG), ("biHeight", wt.LONG),
        ("biPlanes", wt.WORD), ("biBitCount", wt.WORD), ("biCompression", wt.DWORD),
        ("biSizeImage", wt.DWORD), ("biXPelsPerMeter", wt.LONG), ("biYPelsPerMeter", wt.LONG),
        ("biClrUsed", wt.DWORD), ("biClrImportant", wt.DWORD),
    ]


class WindowGone(Exception):
    """遊戲視窗關了或縮小了。"""


class NotForeground(Exception):
    """遊戲視窗不在最前面（使用者切到別的視窗了）。"""


def find_window(title):
    """找標題「完全等於」title 的視窗（避免抓到同名的瀏覽器分頁）。"""
    found = []

    def callback(hwnd, _):
        if user32.IsWindowVisible(hwnd):
            length = user32.GetWindowTextLengthW(hwnd)
            if length:
                buf = ctypes.create_unicode_buffer(length + 1)
                user32.GetWindowTextW(hwnd, buf, length + 1)
                if buf.value == title:
                    found.append(hwnd)
        return True

    user32.EnumWindows(WNDENUMPROC(callback), 0)
    return found[0] if found else None


class Timing:
    """滑鼠每個動作要停多久（秒）。

    遊戲每一幀（60fps 約 0.017 秒）才讀一次滑鼠，每個狀態至少要撐過一兩幀它才看得到；
    太短的話點擊會被漏掉。下面是實測不漏的最短值再加一點餘裕，想更穩就調大。
    """
    settle = 0.04      # 滑鼠移到定位後，等多久才按下
    press = 0.04       # 按下後多久放開（點擊）
    release = 0.05     # 放開後在原地停多久（馬上移走的話，遊戲會以為是在別處放開）
    drag_hold = 0.06   # 拖曳：按住後多久開始移動
    drag_steps = 4     # 拖曳：路上分幾步走
    drag_step = 0.02   # 拖曳：每一步停多久
    drag_drop = 0.06   # 拖曳：到終點後多久放開

    # 更短的一組。還沒實測到「完全不漏」，所以不是預設；
    # jade.Bot(fast=True) 會先用這組，動作被漏掉兩次就自動換回上面那組。
    FAST = dict(settle=0.03, press=0.03, release=0.035, drag_hold=0.04, drag_steps=3, drag_step=0.018, drag_drop=0.04)


class Game:
    def __init__(self, title):
        self.timing = Timing()
        self.title = title
        self.hwnd = find_window(title)
        if not self.hwnd:
            raise WindowGone(f"找不到視窗「{title}」，請先開啟遊戲。")

    # ---- 畫面 ----

    def _client(self):
        if not user32.IsWindow(self.hwnd):
            raise WindowGone("遊戲視窗已關閉。")
        if user32.IsIconic(self.hwnd):
            raise WindowGone("遊戲視窗被最小化了。")
        rect = wt.RECT()
        user32.GetClientRect(self.hwnd, ctypes.byref(rect))
        origin = wt.POINT(0, 0)
        user32.ClientToScreen(self.hwnd, ctypes.byref(origin))
        return origin.x, origin.y, rect.right, rect.bottom

    def is_foreground(self):
        return user32.GetAncestor(user32.GetForegroundWindow(), GA_ROOT) == user32.GetAncestor(self.hwnd, GA_ROOT)

    def require_foreground(self):
        """送輸入前的檢查：遊戲不在最前面就不動手，免得點到別的視窗。"""
        self._client()
        if not self.is_foreground():
            raise NotForeground("遊戲視窗不在最前面。")

    def focus(self):
        """把遊戲拉到最前面；拉不動就丟 NotForeground。"""
        self._client()
        if self.is_foreground():
            return
        for _ in range(3):
            # Windows 只讓「剛收到輸入」的程式搶前景，先點一下 Alt 才搶得到
            user32.keybd_event(VK_MENU, 0, 0, 0)
            user32.keybd_event(VK_MENU, 0, KEYEVENTF_KEYUP, 0)
            user32.SetForegroundWindow(self.hwnd)
            time.sleep(0.3)
            if self.is_foreground():
                time.sleep(0.3)  # 等遊戲回神
                return
        raise NotForeground("遊戲視窗不在最前面，而且拉不上來。")

    def capture(self):
        """抓遊戲畫面（直接抓螢幕上那一塊，所以遊戲不能被擋住），回傳寬 1920 的 BGR 影像。

        一律等比例縮放：16:9 的視窗會得到 1920x1080，16:10（例如 2560x1600）會得到 1920x1200。
        圖示大小因此跟 1920x1080 時一樣，範本可以共用；多出來的高度由 jade.Screen 處理。
        """
        x0, y0, w, h = self._client()
        if w <= 0 or h <= 0:
            raise WindowGone("遊戲視窗沒有畫面。")
        hdc_scr = user32.GetDC(None)
        hdc_mem = gdi32.CreateCompatibleDC(hdc_scr)
        bmp = gdi32.CreateCompatibleBitmap(hdc_scr, w, h)
        old = gdi32.SelectObject(hdc_mem, bmp)
        try:
            gdi32.BitBlt(hdc_mem, 0, 0, w, h, hdc_scr, x0, y0, SRCCOPY)
            bmi = BITMAPINFOHEADER()
            bmi.biSize = ctypes.sizeof(BITMAPINFOHEADER)
            bmi.biWidth, bmi.biHeight = w, -h  # 負值 = 由上往下
            bmi.biPlanes, bmi.biBitCount = 1, 32
            img = np.empty((h, w, 4), np.uint8)
            gdi32.SelectObject(hdc_mem, old)  # GetDIBits 要求點陣圖不能還掛在 DC 上
            gdi32.GetDIBits(hdc_mem, bmp, 0, h, img.ctypes.data_as(ctypes.c_void_p), ctypes.byref(bmi), 0)
        finally:
            gdi32.SelectObject(hdc_mem, old)
            gdi32.DeleteObject(bmp)
            gdi32.DeleteDC(hdc_mem)
            user32.ReleaseDC(None, hdc_scr)
        frame = np.ascontiguousarray(img[:, :, :3])
        if w != REF_W:
            frame = cv2.resize(frame, (REF_W, round(h * REF_W / w)), interpolation=cv2.INTER_AREA)
        return frame

    # ---- 輸入 ----

    def _to_screen(self, x, y):
        x0, y0, w, h = self._client()
        scale = w / REF_W   # 跟 capture() 一樣等比例，所以座標就是 capture() 那張圖上的座標
        return x0 + round(x * scale), y0 + round(y * scale)

    def _move(self, x, y):
        sx, sy = self._to_screen(x, y)
        user32.SetCursorPos(sx, sy)
        # 補一個 0 位移的滑鼠事件，讓遊戲確實收到「滑鼠動了」
        user32.mouse_event(MOUSEEVENTF_MOVE, 0, 0, 0, 0)

    def move(self, x, y):
        self.require_foreground()
        self._move(x, y)

    def click(self, x, y):
        t = self.timing
        self.require_foreground()
        self._move(x, y)
        time.sleep(t.settle)
        user32.mouse_event(MOUSEEVENTF_LEFTDOWN, 0, 0, 0, 0)
        time.sleep(t.press)
        user32.mouse_event(MOUSEEVENTF_LEFTUP, 0, 0, 0, 0)
        time.sleep(t.release)

    def drag(self, x1, y1, x2, y2):
        """按住 (x1, y1) 拖到 (x2, y2) 放開。中途出錯也一定會放開左鍵。"""
        t = self.timing
        self.require_foreground()
        self._move(x1, y1)
        time.sleep(t.settle)
        user32.mouse_event(MOUSEEVENTF_LEFTDOWN, 0, 0, 0, 0)
        try:
            time.sleep(t.drag_hold)
            for i in range(1, t.drag_steps + 1):
                k = i / t.drag_steps
                self._move(x1 + (x2 - x1) * k, y1 + (y2 - y1) * k)
                time.sleep(t.drag_step)
            time.sleep(t.drag_drop)
        finally:
            user32.mouse_event(MOUSEEVENTF_LEFTUP, 0, 0, 0, 0)
        time.sleep(t.release)

    def press(self, vk):
        self.require_foreground()
        scan = user32.MapVirtualKeyW(vk, 0)
        user32.keybd_event(vk, scan, 0, 0)
        time.sleep(0.06)
        user32.keybd_event(vk, scan, KEYEVENTF_KEYUP, 0)


class Hotkeys:
    """輪詢 F8/F9，只在「剛按下」那一刻回報一次。"""

    def __init__(self):
        self.down = {VK_F8: False, VK_F9: False}

    def pressed(self):
        hits = []
        for vk in self.down:
            now = bool(user32.GetAsyncKeyState(vk) & 0x8000)
            if now and not self.down[vk]:
                hits.append(vk)
            self.down[vk] = now
        return hits


def read_image(path):
    # cv2.imread 讀不了中文路徑，改走 imdecode
    return cv2.imdecode(np.fromfile(str(path), np.uint8), cv2.IMREAD_COLOR)


def write_image(path, img):
    path.parent.mkdir(parents=True, exist_ok=True)
    cv2.imencode(path.suffix, img)[1].tofile(str(path))
