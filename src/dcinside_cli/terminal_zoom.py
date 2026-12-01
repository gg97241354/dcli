"""Temporarily return the wheel to the Windows terminal while Ctrl is held."""

class TerminalZoomBridge:
    def __init__(self, control_down, set_mouse):
        self.control_down = control_down
        self.set_mouse = set_mouse
        self.released = False

    def poll(self, focused=True):
        release = focused and self.control_down()
        if release != self.released:
            self.set_mouse(not release)
            self.released = release

    def close(self):
        if self.released:
            self.set_mouse(True)
            self.released = False


def windows_zoom_bridge(driver):
    import ctypes
    from ctypes import wintypes
    from textual.drivers.windows_driver import WindowsDriver

    if not isinstance(driver, WindowsDriver):
        return None
    # Read only the Ctrl modifier; no keyboard hook, input injection, or
    # terminal font/settings changes. The terminal handles its native zoom.
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    key_state = user32.GetAsyncKeyState
    key_state.argtypes = [ctypes.c_int]
    key_state.restype = wintypes.SHORT

    def set_mouse(enabled):
        if enabled:
            driver.write("\x1b[?1007h")
            driver._enable_mouse_support()
        else:
            driver._disable_mouse_support()
            driver.write("\x1b[?1007l")

    return TerminalZoomBridge(lambda: bool(key_state(0x11) & 0x8000), set_mouse)


class ConsoleFontZoom:
    """Change the active console font through the same API as conhost's zoom."""
    def __init__(self):
        import ctypes
        from ctypes import wintypes
        class Coord(ctypes.Structure):
            _fields_ = [("X", wintypes.SHORT), ("Y", wintypes.SHORT)]
        class FontInfo(ctypes.Structure):
            _fields_ = [("cbSize", wintypes.ULONG), ("nFont", wintypes.DWORD),
                        ("dwFontSize", Coord), ("FontFamily", wintypes.UINT),
                        ("FontWeight", wintypes.UINT), ("FaceName", wintypes.WCHAR * 32)]
        self.ctypes, self.FontInfo = ctypes, FontInfo
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        # STD_OUTPUT_HANDLE can refer to an inactive screen buffer. CONOUT$
        # resolves the currently displayed buffer, including after a switch.
        self.handle = None
        self.open_active = kernel.CreateFileW
        self.open_active.argtypes = [wintypes.LPCWSTR,wintypes.DWORD,wintypes.DWORD,
                                    wintypes.LPVOID,wintypes.DWORD,wintypes.DWORD,wintypes.HANDLE]
        self.open_active.restype = wintypes.HANDLE
        self.close_handle = kernel.CloseHandle
        self.close_handle.argtypes = [wintypes.HANDLE]
        self.close_handle.restype = wintypes.BOOL
        self.get_font = kernel.GetCurrentConsoleFontEx
        self.set_font = kernel.SetCurrentConsoleFontEx
        for function in (self.get_font, self.set_font):
            function.argtypes = [wintypes.HANDLE, wintypes.BOOL, ctypes.POINTER(FontInfo)]
            function.restype = wintypes.BOOL

    def current(self):
        active = self.open_active('CONOUT$',0xC0000000,3,None,3,0,None)
        if active in (None, self.ctypes.c_void_p(-1).value):
            raise OSError(self.ctypes.get_last_error(), "활성 콘솔 화면을 열지 못했습니다.")
        self.close()
        self.handle = active
        font = self.FontInfo()
        font.cbSize = self.ctypes.sizeof(font)
        if not self.get_font(self.handle, False, self.ctypes.byref(font)):
            raise OSError(self.ctypes.get_last_error(), "콘솔 글꼴 정보를 읽지 못했습니다.")
        return font

    def close(self):
        if self.handle is not None:
            self.close_handle(self.handle)
            self.handle = None

    def adjust(self, direction):
        font = self.current()
        height = max(6, min(48, font.dwFontSize.Y + direction))
        if height != font.dwFontSize.Y:
            font.dwFontSize.Y = height
            if not self.set_font(self.handle, False, self.ctypes.byref(font)):
                raise OSError(self.ctypes.get_last_error(), "콘솔 글자 크기를 변경하지 못했습니다.")
        return self.current().dwFontSize.Y


def native_console_zoom():
    """Exclude Windows Terminal/ConPTY's invisible message-only console."""
    import ctypes
    from ctypes import wintypes
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    user = ctypes.WinDLL("user32", use_last_error=True)
    kernel.GetConsoleWindow.restype = wintypes.HWND
    user.IsWindowVisible.argtypes = [wintypes.HWND]
    user.IsWindowVisible.restype = wintypes.BOOL
    user.GetForegroundWindow.restype = wintypes.HWND
    user.GetAncestor.argtypes = [wintypes.HWND,wintypes.UINT]
    user.GetAncestor.restype = wintypes.HWND
    user.GetClassNameW.argtypes = [wintypes.HWND,wintypes.LPWSTR,ctypes.c_int]
    window = kernel.GetConsoleWindow()
    name = ctypes.create_unicode_buffer(128)
    user.GetClassNameW(window,name,len(name))
    foreground = user.GetAncestor(user.GetForegroundWindow(),2)
    if not is_native_console_window(window,foreground,name.value,bool(user.IsWindowVisible(window))):
        return None
    zoom = ConsoleFontZoom()
    try:
        zoom.current()
    except OSError:
        zoom.close()
        return None
    return zoom


def is_native_console_window(console,foreground,class_name,visible):
    # A visible proxy console is still not the window rendering the terminal.
    # Never interpret its fixed compatibility font (often 16px) as the UI font.
    return bool(console and console == foreground and visible and class_name == 'ConsoleWindowClass')

