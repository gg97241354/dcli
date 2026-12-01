import unittest
from unittest.mock import Mock
from textual import events
from textual.widgets import Static
from dcinside_cli.tui import DCInsideApp

from dcinside_cli.terminal_zoom import TerminalZoomBridge, is_native_console_window


class TerminalZoomTests(unittest.TestCase):
    def test_proxy_console_is_not_mistaken_for_visible_terminal_font(self):
        self.assertTrue(is_native_console_window(10,10,'ConsoleWindowClass',True))
        self.assertFalse(is_native_console_window(10,20,'ConsoleWindowClass',True))
        self.assertFalse(is_native_console_window(10,10,'CASCADIA_HOSTING_WINDOW_CLASS',True))
        self.assertFalse(is_native_console_window(10,10,'ConsoleWindowClass',False))
    def test_control_releases_mouse_and_release_or_focus_loss_restores_it(self):
        key = Mock(return_value=False)
        mouse = Mock()
        bridge = TerminalZoomBridge(key,mouse)
        bridge.poll()
        mouse.assert_not_called()
        key.return_value = True
        bridge.poll(); bridge.poll()
        mouse.assert_called_once_with(False)
        bridge.poll(focused=False)
        self.assertEqual(mouse.call_args.args,(True,))
        bridge.poll()
        self.assertEqual(mouse.call_args.args,(False,))
        key.return_value = False
        bridge.poll()
        self.assertEqual(mouse.call_args.args,(True,))
        bridge.close()
        self.assertEqual(mouse.call_count,4)

    def test_shutdown_restore_and_windows_driver_reporting_sequences(self):
        import sys
        if sys.platform != 'win32': self.skipTest('Windows driver')
        from textual.drivers.windows_driver import WindowsDriver
        driver = object.__new__(WindowsDriver)
        driver._mouse = True
        driver.write = Mock()
        driver.flush = Mock()
        bridge = TerminalZoomBridge(lambda:True,
            lambda enabled: driver._enable_mouse_support() if enabled else driver._disable_mouse_support())
        bridge.poll()
        self.assertEqual([c.args[0] for c in driver.write.call_args_list],
            ['\x1b[?1000l','\x1b[?1003l','\x1b[?1015l','\x1b[?1006l'])
        driver.write.reset_mock()
        bridge.close()
        self.assertEqual([c.args[0] for c in driver.write.call_args_list],
            ['\x1b[?1000h','\x1b[?1003h','\x1b[?1015h','\x1b[?1006h'])


class NativeWheelTests(unittest.IsolatedAsyncioTestCase):
    async def test_ctrl_wheel_intercepted_before_widget_dispatch_and_errors_visible(self):
        class EmptyClient:
            def __enter__(self): return self
            def __exit__(self,*_): pass
            def entries(self,*_): return []
        app = DCInsideApp(client_factory=EmptyClient)
        async with app.run_test(size=(120,40)) as pilot:
            await pilot.pause()
            await app.workers.wait_for_complete()
            zoom = Mock()
            zoom.adjust.return_value = 17
            app._console_zoom = zoom
            def wheel(cls, ctrl=True, shift=False):
                return cls(app.query_one('#reader'), x=2,y=2,delta_x=0,delta_y=0,button=0,
                           shift=shift,meta=False,ctrl=ctrl)
            app.post_message(wheel(events.MouseScrollUp))
            await pilot.pause()
            zoom.adjust.assert_called_once_with(1)
            self.assertIn('17px',str(app.query_one('#status',Static).content))
            app.post_message(wheel(events.MouseScrollDown))
            await pilot.pause()
            self.assertEqual(zoom.adjust.call_args.args,(-1,))
            app.post_message(wheel(events.MouseScrollUp,ctrl=False))
            app.post_message(wheel(events.MouseScrollUp,shift=True))
            await pilot.pause()
            self.assertEqual(zoom.adjust.call_count,2)
            zoom.adjust.side_effect = OSError('모의 글꼴 오류')
            app.post_message(wheel(events.MouseScrollUp))
            await pilot.pause()
            self.assertIn('모의 글꼴 오류',str(app.query_one('#status',Static).content))

