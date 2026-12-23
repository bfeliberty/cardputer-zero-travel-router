"""Cardputer symbol layers travel from raw input events to the real profile editor."""

import os
import struct
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import board
from preview import demo


class SymbolEntry(unittest.TestCase):
    def setUp(self):
        self.keymap = Path(self.enterContext(tempfile.TemporaryDirectory())) / "keymap"
        self.enterContext(patch.object(board, "SYMBOL_KEYMAP", self.keymap))
        self.enterContext(patch.dict(os.environ, {"TRAVELROUTER_INPUT": ""}))
        nodes = {"/dev/input/event2": 7, "/dev/input/event9": 9}
        self.enterContext(patch.object(board.glob, "glob", return_value=list(nodes)))
        self.enterContext(patch.object(board.os.path, "realpath", side_effect=lambda path: path))
        self.enterContext(patch.object(board.os.path, "exists", side_effect=nodes.__contains__))
        self.enterContext(patch.object(os, "O_NONBLOCK", 0x800, create=True))
        self.enterContext(patch.object(board.os, "open", side_effect=lambda path, flags: nodes[path]))
        read = Path.read_text

        def read_text(path, *args, **kwargs):
            if path.parent.name == "device" and path.name == "name":
                return {"event2": "tca8418_keypad\n", "event9": "USB Keyboard\n"}[path.parent.parent.name]
            return read(path, *args, **kwargs)

        self.enterContext(patch.object(Path, "read_text", read_text))

    def events(self, keyboard, fd, edges):
        packet = b"".join(struct.pack(board.EV_FMT, 50, 0, 1, code, edge) for code, edge in edges)
        with (
            patch.object(board.select, "select", return_value=([fd], [], [])),
            patch.object(board.os, "read", return_value=packet),
        ):
            return keyboard.poll(0)

    def taps(self, keyboard, fd, codes):
        return self.events(keyboard, fd, [(code, edge) for code in codes for edge in (1, 0)])

    def test_both_firmware_symbol_sets(self):
        keyboard = board.Keyboard()
        expected = "!@#$%^&*()~`_-+=[]{};:'\"<>\\|,./?"
        layouts = [
            (26, 27, 39, 40, 41, 43, 51, 52, 53, 94, 55, 69, 70, 71, 72, 73, 74, 75, 76, 77,
             79, 80, 81, 82, 83, 85, 86, 89, 90, 91, 92, 93),
            (183, 184, 185, 186, 187, 188, 189, 190, 191, 192, 193, 194, 212, 196, 195, 209, 201, 202,
             199, 200, 211, 210, 216, 217, 214, 215, 198, 233, 231, 232, 197, 213),
        ]
        for layout in layouts:
            with self.subTest(period=layout[-3]):
                self.assertEqual("".join(k.char or "" for k in self.taps(keyboard, 7, layout)), expected)
        self.assertEqual([k.char for k in self.taps(keyboard, 9, [26, 52, 71])], ["[", ".", "7"])

    def test_keymap_override_resolves_right_shift_only_on_early_internal_keyboard(self):
        self.keymap.write_text("keycode 54 = parenright # early board\n", encoding="ascii")
        keyboard = board.Keyboard()
        chord = [(54, 1), (48, 1), (48, 0), (54, 0)]
        self.assertEqual([key.char for key in self.events(keyboard, 7, chord)], [")", "b"])
        self.assertEqual([key.char for key in self.events(keyboard, 9, chord)], ["B"])
        self.keymap.unlink()
        self.assertEqual([key.char for key in self.events(board.Keyboard(), 7, chord)], ["B"])

    def test_sym_b_commits_dotted_address_to_pc_share_form(self):
        keyboard = board.Keyboard()
        ui = demo()
        for dot in (91, 232):
            with self.subTest(dot=dot):
                ui.sharing.homes.editor({})
                ui.sharing.homes.select("home_share_edit", 1)
                self.assertEqual((ui.page, ui.title), ("edit", "Tailscale IPv4"))
                codes = [2, 11, 11, dot, 7, 5, dot, 11, dot, 3, 4, board.KEY_ENTER]
                for key in self.taps(keyboard, 7, codes):
                    ui.key(key)
                self.assertEqual((ui.page, ui.sharing.homes.draft["ip"]), ("home_share_edit", "100.64.0.23"))
                ui.back()

    def test_caret_masking_and_mapped_fn_in_live_editor(self):
        from screen import Screen
        ui = demo()
        keyboard = board.Keyboard()
        committed = []
        ui.edit("Test key", "", 64, committed.append, value="aBc", secret=True, mask_only=True)
        def tap(*codes):
            for key in self.taps(keyboard, 7, codes):
                ui.key(key)
        tap(board.KEY_HOME, board.KEY_RIGHT, board.KEY_DELETE, 91)
        self.assertEqual((ui.value, ui.caret), ("a.c", 2))
        tap(board.KEY_END, board.KEY_LEFT, board.KEY_BACKSPACE, 44, 45, 46, 33)
        self.assertEqual((ui.value, ui.caret), ("azxcfc", 5))
        tap(board.KEY_TAB)
        self.assertFalse(ui.show)
        screen = Screen()
        with patch.object(screen, "txt", wraps=screen.txt) as draw:
            self.assertEqual(screen.render(ui).size, (320, 170))
        self.assertTrue(any(args.args[2] == "•" * len(ui.value) for args in draw.call_args_list))
        self.assertFalse(any(ui.value in str(args.args[2]) for args in draw.call_args_list))
        tap(board.KEY_ENTER)
        self.assertEqual(committed, ["azxcfc"])
        ui.edit("Test key", "", 16, committed.append, value="cancel")
        tap(board.KEY_HOME, board.KEY_DELETE, board.KEY_ESC)
        self.assertEqual(committed, ["azxcfc"])
        self.assertEqual(ui.value, "")

    def test_logical_shift_release_follows_ordinary_release(self):
        keyboard = board.Keyboard()
        one_shot = [(42, 1), (48, 1), (48, 0), (42, 0), (48, 1), (48, 0)]
        self.assertEqual([k.char for k in self.events(keyboard, 7, one_shot)], ["B", "b"])
        both_shifts = [(42, 1), (54, 1), (54, 0), (48, 1), (48, 0), (42, 0)]
        self.assertEqual([k.char for k in self.events(keyboard, 9, both_shifts)], ["B"])
