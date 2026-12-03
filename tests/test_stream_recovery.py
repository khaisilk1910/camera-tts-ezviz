"""Regression coverage for a stale persistent HCNetSDK VoiceTalk session."""
import io
import threading
import unittest
from unittest.mock import MagicMock, patch

from test_server_queue_race import _import_server_without_web_dependencies


class FakeInput:
    def __init__(self):
        self.writes = []

    def write(self, text):
        self.writes.append(text)

    def flush(self):
        pass


class FakeProc:
    def __init__(self, pid):
        self.pid = pid
        self.stdin = FakeInput()


class StreamRecoveryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = _import_server_without_web_dependencies()

    def make_sender(self, replies):
        server = self.server
        sender = object.__new__(server.PersistentCameraSender)
        sender.camera_id = "cong"
        sender.command_lock = threading.Lock()
        sender.stop_requested = threading.Event()
        sender.last_error = None
        sender.last_forced_stop_at = None
        sender.restarts = []
        sender.processes = []
        iterator = iter(replies)

        def ensure_started():
            if sender.processes and sender.proc is not None:
                return
            sender.proc = FakeProc(100 + len(sender.processes))
            sender.processes.append(sender.proc)

        def stop_process():
            sender.restarts.append(sender.proc)
            sender.proc = None

        sender.proc = None
        sender._ensure_started = ensure_started
        sender._stop_process = stop_process
        sender._next_response = lambda _proc, _timeout: next(iterator)
        return sender

    def test_error_29_reconnects_with_new_worker_and_succeeds(self):
        sender = self.make_sender([
            "ERR\tSTREAM_BEGIN\tvoice start failed error=29",
            "STREAM_READY",
        ])
        with patch.object(self.server.time, "sleep", lambda *_args: None):
            result = sender._start_stream_locked()
        self.assertIs(result, sender.processes[1])
        self.assertEqual(len(sender.restarts), 1)
        self.assertEqual(sender.last_error, None)
        self.assertEqual(sender.processes[0].stdin.writes, ["STREAM_BEGIN\n"])
        self.assertEqual(sender.processes[1].stdin.writes, ["STREAM_BEGIN\n"])

    def test_double_failure_closes_worker_and_reports_device_error(self):
        sender = self.make_sender([
            "ERR\tSTREAM_BEGIN\tvoice start failed error=29",
            "ERR\tSTREAM_BEGIN\tvoice start failed error=29",
        ])
        with patch.object(self.server.time, "sleep", lambda *_args: None):
            with self.assertRaisesRegex(RuntimeError, r"after reconnect: .*error=29"):
                sender._start_stream_locked()
        self.assertEqual(len(sender.restarts), 2)
        self.assertIsNone(sender.proc)

    def test_stop_prevents_restarting_voice_session(self):
        sender = self.make_sender([])
        sender.stop_requested.set()
        with self.assertRaises(self.server.PlaybackStopped):
            sender._start_stream_locked()
        self.assertFalse(sender.processes)

    def test_http_media_stream_uses_ffmpeg_44_compatible_options(self):
        source = self.server.StreamingMediaSource({
            "url": "http://127.0.0.1:8123/api/tts_proxy/sample.mp3",
            "gain_db": 4,
            "sample_rate": 16000,
        })
        fake = MagicMock()
        fake.stderr = io.BytesIO(b"")
        fake.stdout = io.BytesIO(b"")
        fake.poll.return_value = 0
        with patch.object(self.server.subprocess, "Popen", return_value=fake) as popen:
            source.start()
            argv = popen.call_args.args[0]
            self.assertNotIn("-reconnect_max_retries", argv)
            for option in ("-reconnect", "-reconnect_streamed", "-reconnect_on_http_error", "-reconnect_delay_max"):
                self.assertIn(option, argv)
        source.stop()

    def test_empty_ffmpeg_output_waits_for_stderr_before_reporting(self):
        source = self.server.StreamingMediaSource({})

        class FakeExited:
            stdout = io.BytesIO(b"")

            def wait(self, timeout=None):
                return 1

            def poll(self):
                return None

        source.proc = FakeExited()
        source.start = lambda: None
        source._error_text = lambda: "HTTP Error 500: Internal Server Error"
        with self.assertRaisesRegex(RuntimeError, "HTTP Error 500"):
            source.first_chunk()


if __name__ == "__main__":
    unittest.main()
