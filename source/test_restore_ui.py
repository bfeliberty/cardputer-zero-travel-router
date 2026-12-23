"""Opening-network capture, the Home exit gesture and verified stop results."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import app
from board import KEY_DOWN, KEY_ENTER, KEY_ESC, Key
from preview import demo


class RestoreUI(unittest.TestCase):
    def setUp(self):
        self.sample = demo()
        self.active = {**self.sample.s, "session_id": "a" * 32, "revision": 1}
        self.idle = {"phase": "Idle"}
        self.current = self.idle
        self.ui = self.sample
        self.ui.root("home")
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(app, "RUN", self.tmp))
        self.enterContext(patch.object(app, "status", side_effect=lambda: self.current.copy()))
        self.enterContext(patch.object(app, "CONFIG", self.tmp / "hotspot.json"))
        self.enterContext(patch.object(app, "load_config", return_value=app.private(self.sample.c)))
        self.poll_hardware = self.enterContext(
            patch.object(
                app,
                "hardware",
                side_effect=lambda *_: (
                    self.sample.d.copy(),
                    self.sample.c.copy(),
                    self.sample.idle.copy(),
                ),
            )
        )
        self.enterContext(patch.object(app, "link", return_value=self.sample.idle.copy()))
        self.enterContext(
            patch.object(
                app.threading.Thread, "start", autospec=True, side_effect=lambda worker: worker.run()
            )
        )
        # Fail on an unintended systemd or NetworkManager call in any test.
        self.command = self.enterContext(
            patch.object(app, "cmd", side_effect=AssertionError("unexpected command"))
        )
        self.opening = {
            "wlan0": {
                "uuid": "4798a170-3e2d-4a58-850e-257b11499f9b",
                "managed": "yes",
                "auto": "yes",
                "wifi": True,
                "hardware": "/fixture/platform/radio",
                "index": "3",
            }
        }
        self.capture = self.enterContext(
            patch.object(app.network_return, "capture", return_value=self.opening)
        )

    def open_display(self):
        self.ui = app.App(*app.opening_state())

    def test_idle_launch_records_once_and_rescans_keep_the_original(self):
        self.open_display()
        self.capture.assert_called_once_with(self.sample.d)
        for kwargs in ({"automatic": True}, {"replan": True}, {}):
            self.ui.refresh(**kwargs)
            self.ui.tick()
        self.assertEqual(self.ui.opening_network, self.opening)
        self.capture.assert_called_once()
        with patch.object(app, "run") as submit:
            self.press("r")
            self.press(KEY_ENTER)
            self.ui.tick()
            self.assertEqual(submit.call_args.args[0]["opening_network"], self.opening)
        self.capture.assert_called_once()

    def test_reopen_uses_service_journal_and_skips_transient_interfaces(self):
        for state in (
            self.active,
            {"phase": "Starting"},
            {"phase": "Stopping"},
            {"phase": "Restore pending", "network_pending": True},
        ):
            with self.subTest(state=state["phase"]):
                self.current = state
                self.open_display()
                self.assertIsNone(self.ui.opening_network)
                self.capture.assert_not_called()
                self.poll_hardware.assert_not_called()
        self.current = {"phase": "Idle"}
        for journal in ("restore.json", "network-return.json"):
            with self.subTest(journal=journal):
                path = self.tmp / journal
                path.write_text("{}", encoding="utf-8")
                self.open_display()
                self.assertIsNone(self.ui.opening_network)
                self.capture.assert_not_called()
                self.poll_hardware.assert_not_called()
                path.unlink()

    def test_service_starting_during_capture_discards_transient_snapshot(self):
        def race(unused_devices):
            self.current = self.active
            return self.opening

        self.capture.side_effect = race
        self.open_display()
        self.assertIsNone(self.ui.opening_network)
        self.assertEqual(self.ui.s, self.active)
        self.assertEqual(self.ui.d, {})

    def test_browsing_and_exiting_does_not_reconnect(self):
        self.open_display()
        self.press(KEY_ENTER)
        if self.ui.page == "busy":
            self.ui.tick()
        self.press(KEY_ESC)
        self.hold()
        self.assertEqual((self.ui.page, self.ui.pos), ("exit_options", -1))
        self.press(KEY_ENTER)
        self.assertFalse(self.ui.quit)
        self.press(KEY_DOWN)
        self.press(KEY_ENTER)
        self.assertTrue(self.ui.quit)
        self.capture.assert_called_once()
        self.command.assert_not_called()

    def test_reopened_display_captures_fresh_only_when_next_session_starts(self):
        self.current = self.active
        self.open_display()
        self.assertIsNone(self.ui.opening_network)
        self.current = {"phase": "Idle", "restore_complete": True}
        self.ui.tick()
        self.ui.tick()
        self.assertEqual(self.ui.page, "home")
        self.capture.assert_not_called()
        with patch.object(app, "run") as submit:
            self.press("r")
            self.press(KEY_ENTER)
            self.ui.tick()
            self.assertEqual(submit.call_args.args[0]["opening_network"], self.opening)
        self.capture.assert_called_once()

    def press(self, key):
        event = Key(key, None) if isinstance(key, int) else Key(0, key)
        self.ui.key(event)
        if key == KEY_ESC:
            self.ui.key(Key(KEY_ESC, None, down=False))
        if self.ui.page == "exit_options":
            self.ui.draw()
            self.ui.displayed()

    def hold(self):
        self.ui.key(Key(KEY_ESC, None, stamp=100))
        self.ui.held_exit(3.05)
        self.ui.key(Key(KEY_ESC, None, down=False, stamp=103.06))
        self.ui.draw()
        self.ui.displayed()

    def show_running(self):
        self.current = self.active.copy()
        self.ui.adopt_status(self.current)
        self.ui.root("home", 3)

    def test_exit_choice_requires_enter_and_return_keeps_focus(self):
        self.show_running()
        self.hold()
        self.assertEqual((self.ui.page, self.ui.pos), ("exit_options", -1))
        self.ui.held_exit(5)
        self.ui.tick()
        self.assertFalse(self.ui.quit)
        self.assertEqual(self.ui.draw().size, (320, 170))
        self.press("f")
        self.press(KEY_ESC)
        self.assertEqual(self.ui.page, "exit_options")
        self.assertEqual(self.ui.menu()[1][self.ui.pos][0], "Return to app")
        self.press(KEY_ENTER)
        self.assertEqual((self.ui.page, self.ui.pos), ("home", 3))
        self.assertFalse(self.ui.quit)
        self.assertEqual(self.ui.s["phase"], "Running")
        self.command.assert_not_called()

    def test_leave_running_skips_stop_and_restoration(self):
        self.show_running()
        with patch.object(self.ui, "task") as task:
            self.hold()
            self.press(KEY_DOWN)
            self.press(KEY_DOWN)
            self.press(KEY_ENTER)
            self.assertTrue(self.ui.quit)
            self.assertEqual(self.ui.s["phase"], "Running")
            task.assert_not_called()
        self.command.assert_not_called()

    def command_result(self, status):
        def finish(*args, **kwargs):
            self.current = {**status}
            return ""

        self.command.side_effect = finish

    def stop(self, exit_after):
        self.show_running()
        if exit_after:
            self.hold()
            self.assertEqual((self.ui.page, self.ui.pos), ("exit_options", -1))
            self.press(KEY_DOWN)
        else:
            self.press(KEY_ENTER)
            self.assertEqual(self.ui.page, "confirm")
        self.press(KEY_ENTER)
        self.ui.tick()

    def test_stop_tile_restores_and_stays_in_app(self):
        self.command_result({"phase": "Idle", "restore_complete": True})
        self.stop(exit_after=False)
        self.assertEqual(self.command.call_args.args[:3], ("systemctl", "stop", app.UNIT))
        self.assertFalse(self.ui.quit)
        self.assertEqual((self.ui.page, self.ui.s["phase"]), ("notice", "Idle"))
        self.press(KEY_ENTER)
        self.assertEqual(self.ui.page, "home")

    def test_stop_restore_and_exit_waits_for_verified_result(self):
        def finish(*args, **kwargs):
            self.assertFalse(self.ui.quit, "display must stay open through restoration")
            self.current = {"phase": "Idle", "restore_complete": True}
            return ""

        self.command.side_effect = finish
        self.stop(exit_after=True)
        self.assertEqual(self.command.call_args.args[:3], ("systemctl", "stop", app.UNIT))
        self.assertTrue(self.ui.quit)

    def test_unavailable_network_stays_on_screen_until_retry_succeeds(self):
        self.command_result(
            {
                "phase": "Restore pending",
                "message": "Reconnect the previous Wi-Fi adapter.",
                "restore_complete": False,
                "network_pending": True,
            }
        )
        self.stop(exit_after=True)
        self.assertFalse(self.ui.quit)
        self.assertEqual(self.ui.page, "restore")
        labels = [row[0] for row in self.ui.menu()[1]]
        self.assertEqual(labels[0], "Retry connection")
        self.assertEqual(self.ui.draw().size, (320, 170))
        self.ui.tick()
        self.assertEqual(self.ui.page, "restore")
        self.assertEqual(self.command.call_count, 1)
        self.command_result({"phase": "Idle", "restore_complete": True})
        self.press(KEY_ENTER)
        self.ui.tick()
        self.assertIn("--retry-network", self.command.call_args.args)
        self.assertTrue(self.ui.quit)

    def test_pending_details_and_exit_require_explicit_confirmation(self):
        self.current = {
            "phase": "Restore pending",
            "restore_complete": False,
            "network_pending": True,
            "time": 7,
            "message": "Reconnect the original adapter on wlan1.",
        }
        self.open_display()
        self.ui.tick()
        self.assertEqual((self.ui.page, self.ui.pos), ("restore", 0))
        self.press(KEY_DOWN)
        self.press(KEY_ENTER)
        self.assertEqual(self.ui.page, "notice")
        self.press(KEY_ESC)
        self.assertEqual((self.ui.page, self.ui.pos), ("restore", 1))
        self.press(KEY_DOWN)
        self.press(KEY_ENTER)
        self.assertEqual((self.ui.page, self.ui.pos), ("exit_options", -1))
        self.press(KEY_ESC)
        self.press(KEY_ENTER)
        self.assertFalse(self.ui.quit)
        self.assertEqual((self.ui.page, self.ui.pos), ("exit_options", -1))
        self.press(KEY_DOWN)
        self.press(KEY_DOWN)
        self.assertEqual(self.ui.menu()[1][self.ui.pos][0], "Exit and retry later")
        self.press(KEY_ENTER)
        self.assertTrue(self.ui.quit)
        self.command.assert_not_called()

    def test_stop_failure_while_service_active_keeps_display_open(self):
        self.command.side_effect = app.Problem("Systemd did not stop the router.")
        self.stop(exit_after=True)
        self.assertFalse(self.ui.quit)
        self.assertEqual((self.ui.page, self.ui.s["phase"]), ("notice", "Running"))
        self.press(KEY_ESC)
        self.assertEqual(self.ui.page, "home")

    def test_failed_start_can_have_verified_rollback(self):
        self.command_result(
            {"phase": "Error", "message": "Access point setup failed.", "restore_complete": True}
        )
        self.stop(exit_after=True)
        self.assertTrue(self.ui.quit)

    def test_exit_needs_positive_verification_even_when_systemctl_succeeds(self):
        self.command_result({"phase": "Idle"})
        self.stop(exit_after=True)
        self.assertFalse(self.ui.quit)
        self.assertNotEqual(self.ui.page, "home")

    def open_detached_recovery(self):
        marker = self.tmp / "network-return.json"
        marker.write_text("{}", encoding="utf-8")
        self.current = {"phase": "Restore pending", "restore_complete": False, "network_pending": True}
        self.open_display()
        self.ui.tick()
        self.assertEqual(self.ui.page, "restore")
        return marker

    def choose_current(self):
        labels = [row[0] for row in self.ui.menu()[1]]
        for _ in range(labels.index("Use current network") - self.ui.pos):
            self.press(KEY_DOWN)
        self.press(KEY_ENTER)
        self.assertEqual(self.ui.page, "confirm")

    def test_current_network_is_available_only_for_detached_baseline(self):
        marker = self.open_detached_recovery()
        self.assertIn("Use current network", [row[0] for row in self.ui.menu()[1]])
        journal = self.tmp / "restore.json"
        journal.write_text("{}", encoding="utf-8")
        self.assertNotIn("Use current network", [row[0] for row in self.ui.menu()[1]])
        marker.unlink()
        self.assertNotIn("Use current network", [row[0] for row in self.ui.menu()[1]])
        self.command.assert_not_called()

    def test_recovery_exit_prompt_keeps_pending_record_without_a_choice(self):
        marker = self.open_detached_recovery()
        self.ui.request_close()
        self.ui.tick()
        self.assertEqual((self.ui.page, self.ui.pos), ("exit_options", -1))
        self.press(KEY_ESC)
        self.press(KEY_ENTER)
        self.ui.request_close()
        self.ui.tick()
        self.assertEqual((self.ui.page, self.ui.pos), ("exit_options", -1))
        self.assertFalse(self.ui.quit)
        self.assertTrue(marker.is_file())
        self.command.assert_not_called()

    def test_confirmed_exit_during_recovery_can_defer_until_later(self):
        marker = self.open_detached_recovery()
        self.ui.request_close()
        self.ui.tick()
        self.press(KEY_ENTER)
        self.press(KEY_DOWN)
        self.press(KEY_DOWN)
        self.assertEqual(self.ui.pos, 1)
        self.press(KEY_ENTER)
        self.assertTrue(self.ui.quit)
        self.assertTrue(marker.is_file())
        self.command.assert_not_called()

    def test_exit_recovery_retries_before_closing(self):
        marker = self.open_detached_recovery()
        self.ui.request_close()
        self.ui.tick()
        self.press(KEY_ENTER)
        self.press(KEY_DOWN)
        self.assertEqual(self.ui.pos, 0)
        self.command.assert_not_called()

        def finish(*args, **kwargs):
            self.assertIn("--retry-network", args)
            self.assertFalse(self.ui.quit)
            marker.unlink()
            self.current = {"phase": "Idle", "restore_complete": True}
            return ""

        self.command.side_effect = finish
        self.press(KEY_ENTER)
        self.ui.tick()
        self.assertTrue(self.ui.quit)
        self.command.assert_called_once()

    def test_close_queued_while_starting_never_stops_or_quits(self):
        self.open_display()
        self.ui.task("Starting router", lambda: None, lambda result: self.ui.root())
        self.ui.start_status = self.current.copy()
        self.ui.request_close()
        for _ in range(3):
            self.ui.tick()
        self.assertEqual((self.ui.page, self.ui.pos), ("exit_options", -1))
        self.assertFalse(self.ui.quit)
        self.command.assert_not_called()

    def test_confirmed_current_network_releases_baseline_and_next_start_captures_afresh(self):
        marker = self.open_detached_recovery()
        self.choose_current()
        self.press(KEY_ESC)
        self.assertEqual(self.ui.page, "restore")
        self.command.assert_not_called()
        self.assertTrue(marker.is_file())
        self.choose_current()

        def release(*args, **kwargs):
            self.assertIn("--keep-current-network", args)
            marker.unlink()
            self.current = {
                "phase": "Idle",
                "baseline_released": True,
                "restore_complete": False,
                "network_pending": False,
            }
            return ""

        self.command.side_effect = release
        self.press(KEY_ENTER)
        for _ in range(4):
            self.ui.tick()
        if self.ui.page == "notice":
            self.press(KEY_ENTER)
            self.ui.tick()
            self.ui.tick()
        self.assertEqual((self.ui.page, self.ui.s["phase"]), ("home", "Idle"))
        self.assertFalse(self.ui.quit)
        self.capture.assert_not_called()
        with patch.object(app, "run") as submit:
            self.press("r")
            self.press(KEY_ENTER)
            self.ui.tick()
            self.assertEqual(submit.call_args.args[0]["opening_network"], self.opening)
        self.capture.assert_called_once()

    def test_keep_current_requires_positive_receipt_and_removed_journal(self):
        marker = self.open_detached_recovery()
        self.choose_current()
        self.command_result({"phase": "Idle", "baseline_released": True})
        self.press(KEY_ENTER)
        self.ui.tick()
        self.assertEqual(self.ui.page, "restore")
        self.choose_current()

        def no_receipt(*args, **kwargs):
            marker.unlink()
            self.current = {"phase": "Idle"}
            return ""

        self.command.side_effect = no_receipt
        self.press(KEY_ENTER)
        self.ui.tick()
        self.assertEqual(self.ui.page, "restore")
        self.assertFalse(self.ui.quit)

    def simulate_launcher_signal(self, sig, *, during_startup=False):
        handlers = {}
        clock = 1
        polls = 0
        frames = []
        display = Mock()
        display.show.side_effect = lambda image: frames.append((self.ui.page, self.ui.pos, image.copy()))
        opening_state = app.opening_state

        def probe_at_launch():
            if during_startup:
                self.assertIn(sig, handlers, "a close during hardware probing must reach the exit prompt")
                handlers[sig](sig, None)
                self.command.assert_not_called()
            return opening_state()

        def poll(_timeout):
            nonlocal clock, polls
            clock += 0.6
            polls += 1
            self.assertLess(polls, 12, "the confirmed exit must complete through the display loop")
            if polls == 1:
                if during_startup:
                    self.assertEqual(frames[-1][:2], ("exit_options", -1))
                else:
                    handlers[sig](sig, None)
                self.command.assert_not_called()
                # Already-queued input belongs to the old framebuffer page.
                return [Key(KEY_ENTER, None), Key(KEY_ENTER, None)]
            if polls == 2:
                self.assertEqual(frames[-1][:2], ("exit_options", -1))
                handlers[sig](sig, None)
                # Esc has no meaning here, and Enter has no selection to confirm.
                return [Key(KEY_ESC, None), Key(KEY_ESC, None, down=False), Key(KEY_ENTER, None)]
            if polls == 3:
                self.assertEqual((self.ui.page, self.ui.pos), ("exit_options", -1))
                # The highlighted row needs a separate frame before Enter can commit it.
                return [Key(KEY_DOWN, None), Key(KEY_ENTER, None)]
            if polls == 4:
                self.assertEqual(frames[-1][:2], ("exit_options", 0))
                self.assertFalse(self.ui.quit)
                self.command.assert_not_called()
                handlers[sig](sig, None)
                return []
            if polls == 5:
                self.assertFalse(self.ui.quit)
                self.command.assert_not_called()
                self.assertEqual((self.ui.page, self.ui.pos), ("exit_options", 0))
                return [Key(KEY_ENTER, None)]
            return []

        keyboard = Mock(fds=[1])
        keyboard.poll.side_effect = poll
        with (
            patch.object(app, "Framebuffer", return_value=display),
            patch.object(app, "find_fb", return_value="mock"),
            patch.object(app, "Keyboard", return_value=keyboard),
            patch.object(app.os, "geteuid", return_value=0, create=True),
            patch.object(app.os, "umask"),
            patch.object(app.signal, "signal", side_effect=handlers.__setitem__),
            patch.object(app, "opening_state", side_effect=probe_at_launch),
            patch.object(app.time, "monotonic", side_effect=lambda: clock),
            patch.object(app, "App", return_value=self.ui),
        ):
            app.main()
        self.assertEqual(set(handlers), {app.signal.SIGTERM, app.signal.SIGINT})
        keyboard.close.assert_called_once()
        self.assertGreaterEqual(polls, 5)
        self.assertTrue(self.ui.quit)
        unselected = next(image for page, pos, image in frames if (page, pos) == ("exit_options", -1))
        selected = next(image for page, pos, image in frames if (page, pos) == ("exit_options", 0))
        self.assertNotEqual(unselected.crop((0, 25, 320, 120)).tobytes(),
                            selected.crop((0, 25, 320, 120)).tobytes())

    def test_launcher_sigterm_during_sharing_waits_for_visible_choice(self):
        self.show_running()
        self.command_result({"phase": "Idle", "restore_complete": True})
        self.simulate_launcher_signal(app.signal.SIGTERM)
        self.assertEqual(self.command.call_args.args[:3], ("systemctl", "stop", app.UNIT))
        self.assertEqual(self.ui.s.get("restore_complete"), True)

    def test_launcher_sigint_while_browsing_waits_for_visible_choice(self):
        self.open_display()
        self.simulate_launcher_signal(app.signal.SIGINT)
        self.command.assert_not_called()

    def test_signal_during_initial_hardware_probe_waits_for_visible_choice(self):
        self.show_running()
        self.command_result({"phase": "Idle", "restore_complete": True})
        self.simulate_launcher_signal(app.signal.SIGTERM, during_startup=True)
        self.assertEqual(self.command.call_args.args[:3], ("systemctl", "stop", app.UNIT))
