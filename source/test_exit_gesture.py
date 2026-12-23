"""Physical key sequences across the transition from Home to the exit prompt."""

import struct
import unittest
from unittest.mock import patch

import app
import board
from preview import demo


class ExitGesture(unittest.TestCase):
    def setUp(self):
        self.ui = demo()
        self.ui.root("home", 3)
        self.restore = self.enterContext(patch.object(self.ui, "restore"))
        self.status = self.enterContext(patch.object(app, "status", side_effect=lambda: self.ui.s.copy()))
        self.clock = self.enterContext(patch.object(app.time, "monotonic", return_value=100.0))
        # Deliver packed Linux EV_KEY records through the display's real decoder.
        # Only the descriptor and clock are synthetic.
        with patch.object(board.glob, "glob", return_value=[]), patch.object(board.os.path, "exists", return_value=False):
            self.keyboard = board.Keyboard()
        self.keyboard.fds = [7, 8]
        self.select_fds = self.enterContext(patch.object(board.select, "select"))
        self.read = self.enterContext(patch.object(board.os, "read"))

    def paint(self):
        self.ui.draw()
        self.ui.displayed()

    def raw(self, *records, fd=7):
        sec = int(self.clock.return_value)
        usec = round((self.clock.return_value - sec) * 1_000_000)
        self.select_fds.return_value = ([fd], [], [])
        self.read.return_value = b"".join(struct.pack(board.EV_FMT, sec, usec, *record) for record in records)
        for key in self.keyboard.poll(0):
            self.ui.key(key)
        self.ui.held_exit()
        self.paint()

    def events(self, *events):
        self.raw(*((1, code, value) for code, value in events))

    def tap(self, code):
        self.events((code, 1), (code, 0))

    def hold_to_prompt(self):
        self.events((board.KEY_ESC, 1))
        self.clock.return_value += 1.5
        self.events((board.KEY_ESC, 2))
        self.clock.return_value += 1.5
        self.ui.held_exit()
        self.paint()
        self.assert_awaiting_choice()

    def assert_awaiting_choice(self):
        self.assertEqual((self.ui.page, self.ui.pos), ("exit_options", -1))
        self.assertFalse(self.ui.quit)
        self.restore.assert_not_called()

    def test_duplicate_esc_down_and_repeat_cannot_cancel_the_prompt(self):
        self.hold_to_prompt()
        self.clock.return_value += 4.0
        self.events((board.KEY_ESC, 2), (board.KEY_ESC, 1), (board.KEY_ESC, 2))
        self.assert_awaiting_choice()
        self.events((board.KEY_ESC, 0), (board.KEY_ESC, 0))
        self.assert_awaiting_choice()
        self.events((board.KEY_ESC, 1), (board.KEY_ESC, 0))
        self.assert_awaiting_choice()
        self.tap(board.KEY_UP)
        self.assertEqual(self.ui.menu()[1][self.ui.pos][0], "Return to app")
        self.tap(board.KEY_ESC)
        self.tap(board.KEY_ENTER)
        self.assertEqual((self.ui.page, self.ui.pos), ("home", 3))
        self.assertFalse(self.ui.quit)
        self.restore.assert_not_called()

    def test_enter_during_opening_hold_cannot_restore_even_if_it_stays_down(self):
        self.hold_to_prompt()
        self.events((board.KEY_ENTER, 1))
        self.assert_awaiting_choice()
        self.events((board.KEY_ESC, 0), (board.KEY_ENTER, 2), (board.KEY_ENTER, 1), (board.KEY_ENTER, 0))
        self.assert_awaiting_choice()
        self.events((board.KEY_ENTER, 1), (board.KEY_ENTER, 2), (board.KEY_ENTER, 0))
        self.assert_awaiting_choice()
        self.tap(board.KEY_DOWN)
        self.tap(board.KEY_ENTER)
        self.restore.assert_called_once_with(exit_after=True, retry=False)

    def test_down_and_enter_while_esc_is_held_never_leave_sharing_running(self):
        self.hold_to_prompt()
        self.events((board.KEY_DOWN, 1), (board.KEY_DOWN, 0), (board.KEY_ENTER, 1), (board.KEY_ENTER, 0))
        self.assert_awaiting_choice()
        self.events((board.KEY_ESC, 0), (board.KEY_DOWN, 1), (board.KEY_DOWN, 0))
        self.assertEqual((self.ui.page, self.ui.pos), ("exit_options", 0))
        self.tap(board.KEY_DOWN)
        self.assertEqual((self.ui.page, self.ui.pos), ("exit_options", 1))
        self.events((board.KEY_ENTER, 1), (board.KEY_ENTER, 0))
        self.assertTrue(self.ui.quit)
        self.restore.assert_not_called()

    def test_navigation_held_across_release_requires_a_new_down_press(self):
        self.hold_to_prompt()
        self.events((board.KEY_DOWN, 1), (board.KEY_ESC, 0))
        self.events((board.KEY_DOWN, 2), (board.KEY_DOWN, 1), (board.KEY_DOWN, 0))
        self.assert_awaiting_choice()
        self.events((board.KEY_DOWN, 1), (board.KEY_DOWN, 0))
        self.assertEqual((self.ui.page, self.ui.pos), ("exit_options", 0))

    def test_dropped_frame_cannot_release_the_gesture_and_confirm(self):
        self.hold_to_prompt()
        # Kernel EV_SYN/SYN_DROPPED, followed by stale data across two reads.
        self.raw((0, 3, 0), (1, board.KEY_ESC, 0))
        self.raw((1, board.KEY_ENTER, 1), (1, board.KEY_ENTER, 0), (0, 0, 0))
        self.assert_awaiting_choice()
        self.events((board.KEY_ESC, 0), (board.KEY_ENTER, 1), (board.KEY_ENTER, 0))
        self.assert_awaiting_choice()
        self.tap(board.KEY_DOWN)
        self.tap(board.KEY_ENTER)
        self.restore.assert_called_once_with(exit_after=True, retry=False)

    def test_second_keyboard_cannot_release_the_opening_key(self):
        self.hold_to_prompt()
        self.raw((1, board.KEY_ESC, 1), (1, board.KEY_ESC, 0), fd=8)
        self.events((board.KEY_ENTER, 1), (board.KEY_ENTER, 0))
        self.assert_awaiting_choice()
        self.events((board.KEY_ESC, 0), (board.KEY_ENTER, 1), (board.KEY_ENTER, 0))
        self.assert_awaiting_choice()
        self.tap(board.KEY_DOWN)
        self.tap(board.KEY_ENTER)
        self.restore.assert_called_once_with(exit_after=True, retry=False)

    def test_same_session_finishing_startup_does_not_dismiss_prompt(self):
        running = dict(self.ui.s, session_id="a" * 32)
        for starting_id in (None, running["session_id"]):
            with self.subTest(starting_id=starting_id), patch.object(app, "status") as status:
                self.ui.root("home", 3)
                self.ui.s = {"phase": "Starting"}
                if starting_id:
                    self.ui.s["session_id"] = starting_id
                status.return_value = self.ui.s.copy()
                self.hold_to_prompt()
                status.return_value = dict(self.ui.s, message="Joining network")
                self.ui.tick()
                self.assert_awaiting_choice()
                status.return_value = running
                self.ui.tick()
                self.events((board.KEY_ESC, 2), (board.KEY_ESC, 0))
                self.assert_awaiting_choice()
                self.events((board.KEY_ESC, 1), (board.KEY_ESC, 0))
                self.assert_awaiting_choice()
                self.tap(board.KEY_UP)
                self.tap(board.KEY_ENTER)
                self.assertEqual((self.ui.page, self.ui.pos), ("home", 3))

    def test_prompt_does_not_transfer_to_a_different_known_session(self):
        self.ui.s = dict(self.ui.s, session_id="a" * 32)
        self.hold_to_prompt()
        self.events((board.KEY_ESC, 0))
        self.tap(board.KEY_DOWN)
        self.assertEqual(self.ui.pos, 0)
        with patch.object(app, "status", return_value=dict(self.ui.s, session_id="b" * 32)):
            self.ui.tick()
        self.tap(board.KEY_ENTER)
        self.assert_awaiting_choice()
        self.assertFalse(self.ui.quit)
        self.restore.assert_not_called()

    def test_long_hold_detected_on_key_up_accepts_next_deliberate_press(self):
        self.events((board.KEY_ESC, 1))
        # A slow frame can deliver the release before held_exit checks the timer.
        self.clock.return_value += 3.1
        self.events((board.KEY_ESC, 0))
        self.assert_awaiting_choice()
        self.events((board.KEY_ENTER, 1), (board.KEY_ENTER, 0))
        self.assert_awaiting_choice()
        self.tap(board.KEY_DOWN)
        self.tap(board.KEY_ENTER)
        self.restore.assert_called_once_with(exit_after=True, retry=False)

    def test_buffered_events_cannot_choose_an_unseen_prompt_or_row(self):
        self.events((board.KEY_ESC, 1))
        self.clock.return_value += 3.5
        self.raw((1, board.KEY_ESC, 0), (1, board.KEY_DOWN, 1), (1, board.KEY_DOWN, 0),
                 (1, board.KEY_ENTER, 1), (1, board.KEY_ENTER, 0))
        self.assert_awaiting_choice()
        self.events((board.KEY_DOWN, 1), (board.KEY_DOWN, 0),
                    (board.KEY_ENTER, 1), (board.KEY_ENTER, 0))
        self.assertEqual((self.ui.page, self.ui.pos), ("exit_options", 0))
        self.restore.assert_not_called()
        self.tap(board.KEY_ENTER)
        self.restore.assert_called_once_with(exit_after=True, retry=False)

    def test_e_shortcut_opens_same_unselected_prompt_and_preserves_focus(self):
        self.events((18, 1), (18, 0), (board.KEY_DOWN, 1), (board.KEY_DOWN, 0),
                    (board.KEY_ENTER, 1), (board.KEY_ENTER, 0))
        self.assert_awaiting_choice()
        self.tap(board.KEY_ESC)
        self.assert_awaiting_choice()
        self.tap(33)  # F wraps to Return to app from the empty selection.
        self.assertEqual(self.ui.menu()[1][self.ui.pos][0], "Return to app")
        self.tap(board.KEY_ENTER)
        self.assertEqual((self.ui.page, self.ui.pos), ("home", 3))
        self.assertFalse(self.ui.quit)
        self.restore.assert_not_called()

    def test_empty_selection_renders_no_highlight_on_either_exit_action(self):
        self.tap(18)
        neutral = self.ui.draw()
        self.tap(board.KEY_DOWN)
        stop = self.ui.draw()
        self.tap(board.KEY_DOWN)
        leave = self.ui.draw()
        first = (4, 24, 316, 48)
        second = (4, 49, 316, 73)
        self.assertNotEqual(neutral.crop(first).tobytes(), stop.crop(first).tobytes())
        self.assertEqual(neutral.crop(second).tobytes(), stop.crop(second).tobytes())
        self.assertEqual(neutral.crop(first).tobytes(), leave.crop(first).tobytes())
        self.assertNotEqual(neutral.crop(second).tobytes(), leave.crop(second).tobytes())

    def test_confirmation_rechecks_running_session_before_the_next_status_tick(self):
        self.ui.s = dict(self.ui.s, session_id="a" * 32)
        self.tap(18)
        self.tap(board.KEY_DOWN)
        self.assertEqual(self.ui.pos, 0)
        self.status.side_effect = None
        self.status.return_value = dict(self.ui.s, session_id="b" * 32)
        self.tap(board.KEY_ENTER)
        self.assert_awaiting_choice()

    def test_restart_without_session_id_in_transition_cannot_inherit_selection(self):
        original = dict(self.ui.s, session_id="a" * 32)
        self.ui.s = original.copy()
        self.tap(18)
        self.tap(board.KEY_DOWN)
        self.assertEqual(self.ui.pos, 0)
        self.status.side_effect = None
        self.status.return_value = {"phase": "Starting"}
        self.ui.tick()
        self.status.return_value = dict(original, session_id="b" * 32)
        self.ui.tick()
        self.paint()
        self.tap(board.KEY_ENTER)
        self.assert_awaiting_choice()

    def test_fresh_escape_hold_and_shortcuts_leave_selection_in_place(self):
        self.hold_to_prompt()
        self.events((board.KEY_ESC, 0))
        self.tap(45)  # X selects Stop.
        self.assertEqual(self.ui.pos, 0)
        self.events((board.KEY_ESC, 1))
        self.clock.return_value += 4
        self.events((board.KEY_ESC, 2), (board.KEY_ESC, 0))
        for code in (board.KEY_TAB, 19, 31):  # Tab, R and S
            self.tap(code)
        self.assertEqual((self.ui.page, self.ui.pos), ("exit_options", 0))
        self.restore.assert_not_called()
        self.tap(board.KEY_KPENTER)
        self.restore.assert_called_once_with(exit_after=True, retry=False)

    def test_short_home_press_and_hold_from_child_have_no_exit_action(self):
        self.events((board.KEY_ESC, 1))
        self.clock.return_value += 2.99
        self.events((board.KEY_ESC, 0))
        self.assertEqual((self.ui.page, self.ui.pos), ("home", 3))
        self.ui.push("settings")
        self.events((board.KEY_ESC, 1))
        self.clock.return_value += 4
        self.events((board.KEY_ESC, 2), (board.KEY_ESC, 1), (board.KEY_ESC, 0))
        self.assertEqual((self.ui.page, self.ui.pos), ("home", 3))
        self.assertFalse(self.ui.quit)
        self.restore.assert_not_called()
