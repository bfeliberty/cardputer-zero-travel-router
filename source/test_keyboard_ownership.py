"""Hardware ownership for the shared APPLaunch/Travel Router built-in keyboard."""

import os
import struct
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, call, patch

import board


class KeyboardOwnership(unittest.TestCase):
    def setUp(self):
        self.internal = board.INTERNAL_KEYBOARDS[0]
        self.ioctl = self.enterContext(patch.object(board, "fcntl", Mock())).ioctl
        self.enterContext(patch.dict(os.environ, {"TRAVELROUTER_INPUT": ""}))
        self.enterContext(patch.object(board.glob, "glob", return_value=["/dev/input/event99"]))
        self.enterContext(patch.object(board.os.path, "realpath", side_effect=lambda path: path))
        self.enterContext(patch.object(board.os.path, "exists", return_value=True))
        self.enterContext(patch.object(os, "O_NONBLOCK", 0x800, create=True))
        self.open_fd = self.enterContext(patch.object(board.os, "open", return_value=7))
        self.close_fd = self.enterContext(patch.object(board.os, "close"))

    def test_builtin_owned_before_poll_and_released_once(self):
        keyboard = board.Keyboard()
        self.open_fd.assert_called_once_with(self.internal, os.O_RDONLY | os.O_NONBLOCK)
        self.ioctl.assert_called_once_with(7, board.EVIOCGRAB, 1)
        keyboard.close()
        keyboard.close()
        self.assertEqual(self.ioctl.call_args_list, [call(7, board.EVIOCGRAB, 1), call(7, board.EVIOCGRAB, 0)])
        self.close_fd.assert_called_once_with(7)

    def test_external_override_is_never_grabbed(self):
        with patch.dict(os.environ, {"TRAVELROUTER_INPUT": "/dev/input/by-id/usb-keyboard"}):
            keyboard = board.Keyboard()
        keyboard.close()
        self.ioctl.assert_not_called()
        self.close_fd.assert_called_once_with(7)

    def test_fallback_for_reader_on_unsupported_device(self):
        self.ioctl.side_effect = OSError("not an evdev input device")
        keyboard = board.Keyboard()
        self.assertEqual(keyboard.fds, [7])
        self.assertIsNone(keyboard.grabbed_fd)
        keyboard.close()
        self.ioctl.assert_called_once_with(7, board.EVIOCGRAB, 1)


class ScreenWake(unittest.TestCase):
    def test_dark_screen_enter_and_chord_only_wake(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        brightness = folder / "brightness"
        brightness.write_text("63")
        keyboard = board.Keyboard.__new__(board.Keyboard)
        keyboard.internal_fds = {7}
        keyboard.symbols = {}
        keyboard.fds, keyboard.dropped, keyboard.wake_keys, keyboard.down_keys = [7], set(), set(), set()
        keyboard.backlight = board.Backlight(folder)
        keyboard.shift = keyboard.caps = False
        self.enterContext(patch.object(board.select, "select", return_value=([7], [], [])))
        reader = self.enterContext(patch.object(board.os, "read"))

        def events(*rows):
            reader.return_value = b"".join(
                struct.pack(board.EV_FMT, 100, 0, 1, code, value) for code, value in rows
            )
            return [key.code for key in keyboard.poll(0)]

        brightness.write_text("0")
        self.assertEqual(events((28, 1), (1, 1), (28, 2)), [-1])
        self.assertEqual(brightness.read_text().strip(), "63")
        self.assertEqual(events((28, 0), (1, 0)), [])
        self.assertEqual(events((28, 1), (28, 0)), [28])

    def test_delayed_wake_press_after_external_relight_is_consumed(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        level = folder / "brightness"
        level.write_text("0")
        backlight = board.Backlight(folder)
        level.write_text("40")
        with patch.object(board.time, "time", return_value=140):
            self.assertTrue(backlight.wake_press(139.9))
            self.assertFalse(backlight.wake_press(140.1))
