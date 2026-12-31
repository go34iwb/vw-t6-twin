import unittest
import sys
import os
import time
from unittest.mock import patch, MagicMock

# Import the module first; RPi.GPIO is not installed here so GPIO will be None.
sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from pi import ignition_watch

# Inject a mock GPIO into the module's namespace so _on_edge/_poll_once use it.
mock_gpio = MagicMock()
mock_gpio.BCM = "BCM"
mock_gpio.IN = "IN"
mock_gpio.PUD_UP = "PUD_UP"
mock_gpio.BOTH = "BOTH"
ignition_watch.GPIO = mock_gpio


class IgnitionWatchDefaultsTests(unittest.TestCase):
    def test_service_defaults_match_installed_unit_names(self):
        self.assertEqual(ignition_watch.COLLECTOR_SERVICE, "collector.service")
        self.assertEqual(ignition_watch.SYNC_SERVICE, "sync.service")

    def test_default_delay_and_poll(self):
        self.assertEqual(ignition_watch.IGN_DELAY, 180.0)
        self.assertEqual(ignition_watch.POLL_INTERVAL_S, 2.0)
        self.assertFalse(ignition_watch.IGN_DRYRUN)


class IgnitionWatchTimerTests(unittest.TestCase):
    def setUp(self):
        mock_gpio.reset_mock()
        mock_gpio.input.return_value = 1  # HIGH = ignition off
        ignition_watch._state = {
            "timer": None,
            "high_since": None,
            "shutting_down": False,
        }

    def test_start_shutdown_timer_arms_timer_and_records_high_since(self):
        with patch.object(ignition_watch.threading, "Timer") as mock_timer:
            mock_t = MagicMock()
            mock_timer.return_value = mock_t
            ignition_watch._start_shutdown_timer()
            self.assertIsNotNone(ignition_watch._state["high_since"])
            mock_timer.assert_called_once_with(
                ignition_watch.IGN_DELAY, ignition_watch._run_shutdown)
            mock_t.start.assert_called_once()
            self.assertIs(ignition_watch._state["timer"], mock_t)

    def test_start_shutdown_timer_when_already_timing_does_not_restart(self):
        mock_timer = MagicMock()
        ignition_watch._state["high_since"] = time.time()
        ignition_watch._state["timer"] = mock_timer
        with patch.object(ignition_watch.threading, "Timer") as mock_timer_cls:
            ignition_watch._start_shutdown_timer()
            mock_timer_cls.assert_not_called()

    def test_on_edge_high_starts_timer(self):
        mock_gpio.input.return_value = 1
        with patch.object(ignition_watch.threading, "Timer") as mock_timer:
            mock_t = MagicMock()
            mock_timer.return_value = mock_t
            ignition_watch._on_edge(None)
            self.assertIsNotNone(ignition_watch._state["high_since"])
            mock_t.start.assert_called_once()

    def test_on_edge_low_cancels_timer_and_resets_state(self):
        mock_timer = MagicMock()
        ignition_watch._state["high_since"] = time.time()
        ignition_watch._state["timer"] = mock_timer
        ignition_watch._state["shutting_down"] = True
        mock_gpio.input.return_value = 0  # LOW = ignition on
        ignition_watch._on_edge(None)
        mock_timer.cancel.assert_called_once()
        self.assertIsNone(ignition_watch._state["high_since"])
        self.assertIsNone(ignition_watch._state["timer"])
        self.assertFalse(ignition_watch._state["shutting_down"])

    def test_on_edge_high_when_already_timing_does_not_restart(self):
        mock_timer = MagicMock()
        ignition_watch._state["high_since"] = time.time()
        ignition_watch._state["timer"] = mock_timer
        mock_gpio.input.return_value = 1
        with patch.object(ignition_watch.threading, "Timer") as mock_timer_cls:
            ignition_watch._on_edge(None)
            mock_timer_cls.assert_not_called()


class IgnitionWatchPollTests(unittest.TestCase):
    def setUp(self):
        mock_gpio.reset_mock()
        ignition_watch._state = {
            "timer": None,
            "high_since": None,
            "shutting_down": False,
        }

    def test_poll_once_starts_timer_when_high_and_none_running(self):
        mock_gpio.input.return_value = 1
        with patch.object(ignition_watch.threading, "Timer") as mock_timer:
            mock_t = MagicMock()
            mock_timer.return_value = mock_t
            ignition_watch._poll_once()
            self.assertIsNotNone(ignition_watch._state["high_since"])
            mock_t.start.assert_called_once()

    def test_poll_once_cancels_timer_when_low(self):
        mock_timer = MagicMock()
        ignition_watch._state["high_since"] = time.time()
        ignition_watch._state["timer"] = mock_timer
        mock_gpio.input.return_value = 0
        ignition_watch._poll_once()
        mock_timer.cancel.assert_called_once()
        self.assertIsNone(ignition_watch._state["high_since"])
        self.assertFalse(ignition_watch._state["shutting_down"])

    def test_poll_once_does_not_restart_timer_when_high_and_already_timing(self):
        mock_timer = MagicMock()
        ignition_watch._state["high_since"] = time.time()
        ignition_watch._state["timer"] = mock_timer
        mock_gpio.input.return_value = 1
        with patch.object(ignition_watch.threading, "Timer") as mock_timer_cls:
            ignition_watch._poll_once()
            mock_timer_cls.assert_not_called()


if __name__ == "__main__":
    unittest.main()
