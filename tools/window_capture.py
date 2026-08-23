# -*- coding: utf-8 -*-
"""
Capture a live picture of a desktop window (the ETABS window) for the web UI.

A browser cannot read another application's window, so the frames are grabbed
here and served as images the page polls.

Windows are identified by their owning **process executable**, not by title:
titles are written by the user's own documents, so "ETABS" happily matches an
editor with an ETABS file open, while the executable name cannot.

PrintWindow with PW_RENDERFULLCONTENT is used rather than a screen-region grab
so the capture keeps working when the window is behind others. A minimised
window has nothing to render and is reported as such instead of returning a
blank frame.
"""

from __future__ import annotations

import io
from ctypes import windll

# ETABS's main window belongs to this executable.
DEFAULT_PROCESS = "ETABS.exe"

PW_RENDERFULLCONTENT = 2


def _imports():
    import win32gui, win32ui, win32process  # noqa: E401
    from PIL import Image
    return win32gui, win32ui, win32process, Image


def _process_name(pid: int) -> str:
    try:
        import psutil
        return psutil.Process(pid).name()
    except Exception:
        return ""


def list_windows() -> list[dict]:
    """Every visible, titled top-level window, with its owning process."""
    win32gui, _, win32process, _ = _imports()
    found: list[dict] = []

    def _cb(hwnd, _):
        if not win32gui.IsWindowVisible(hwnd):
            return
        title = win32gui.GetWindowText(hwnd).strip()
        if not title:
            return
        try:
            _, pid = win32process.GetWindowThreadProcessId(hwnd)
        except Exception:
            pid = 0
        left, top, right, bottom = win32gui.GetWindowRect(hwnd)
        found.append({
            "hwnd": hwnd,
            "title": title,
            "process": _process_name(pid),
            "width": right - left,
            "height": bottom - top,
            "minimized": bool(win32gui.IsIconic(hwnd)),
        })

    win32gui.EnumWindows(_cb, None)
    # Skip 0-size and tool windows that would only clutter the picker.
    return [w for w in found if w["width"] > 200 and w["height"] > 200]


def find_window(process: str = DEFAULT_PROCESS, title_contains: str = "") -> dict | None:
    """The largest window belonging to `process` (largest = the main window)."""
    wanted = process.lower()
    matches = [w for w in list_windows() if w["process"].lower() == wanted]
    if title_contains:
        needle = title_contains.lower()
        matches = [w for w in matches if needle in w["title"].lower()]
    if not matches:
        return None
    return max(matches, key=lambda w: w["width"] * w["height"])


def capture_window(hwnd: int, max_width: int = 1280, quality: int = 70) -> bytes:
    """Grab one frame of `hwnd` as JPEG bytes.

    Downscaled and JPEG-encoded because these frames are polled: a full-size
    PNG of a 1900px window is megabytes per frame and makes the pane lag.
    """
    win32gui, win32ui, _, Image = _imports()

    if win32gui.IsIconic(hwnd):
        raise RuntimeError("window is minimized - restore it to see the view")

    left, top, right, bottom = win32gui.GetWindowRect(hwnd)
    width, height = right - left, bottom - top
    if width <= 0 or height <= 0:
        raise RuntimeError("window has no drawable area")

    window_dc = mfc_dc = save_dc = bitmap = None
    try:
        window_dc = win32gui.GetWindowDC(hwnd)
        mfc_dc = win32ui.CreateDCFromHandle(window_dc)
        save_dc = mfc_dc.CreateCompatibleDC()
        bitmap = win32ui.CreateBitmap()
        bitmap.CreateCompatibleBitmap(mfc_dc, width, height)
        save_dc.SelectObject(bitmap)

        if not windll.user32.PrintWindow(hwnd, save_dc.GetSafeHdc(), PW_RENDERFULLCONTENT):
            raise RuntimeError("PrintWindow refused to render this window")

        info = bitmap.GetInfo()
        image = Image.frombuffer(
            "RGB", (info["bmWidth"], info["bmHeight"]),
            bitmap.GetBitmapBits(True), "raw", "BGRX", 0, 1,
        )
    finally:
        # These are OS handles, not Python objects - leaking them on every
        # polled frame exhausts the GDI handle quota and freezes the desktop.
        try:
            if bitmap is not None:
                win32gui.DeleteObject(bitmap.GetHandle())
            if save_dc is not None:
                save_dc.DeleteDC()
            if mfc_dc is not None:
                mfc_dc.DeleteDC()
            if window_dc is not None:
                win32gui.ReleaseDC(hwnd, window_dc)
        except Exception:
            pass

    if image.width > max_width:
        ratio = max_width / image.width
        image = image.resize((max_width, max(1, int(image.height * ratio))), Image.BILINEAR)

    buffer = io.BytesIO()
    image.save(buffer, format="JPEG", quality=quality)
    return buffer.getvalue()
