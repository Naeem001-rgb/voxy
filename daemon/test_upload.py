import io
import os
import struct
import subprocess
import tempfile
import unittest
import wave
from pathlib import Path
from unittest.mock import patch

import voxyd


def wav_bytes(frames):
    buf = io.BytesIO()
    with wave.open(buf, "wb") as writer:
        writer.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
        writer.writeframes(frames)
    return buf.getvalue()


class UploadTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "clip.wav"
        self.frames = struct.pack("<h", 2048) * 4096

    def test_only_validated_audio_is_sent(self):
        audio = wav_bytes(self.frames)
        self.path.write_bytes(audio + b"local recording notes")

        def inspect_upload(argv, **options):
            self.path.unlink()  # the network client must use the validated copy
            fd, = options["pass_fds"]
            self.assertEqual(os.pread(fd, len(audio) + 100, 0), audio)
            self.assertNotIn("local-test-key", " ".join(argv))
            self.assertEqual(options["input"], "Authorization: Bearer local-test-key\n")
            return subprocess.CompletedProcess(argv, 0, '{"text":"one\\ntwo\\u0000"}', "")

        with patch("voxyd.subprocess.run", side_effect=inspect_upload):
            self.assertEqual(voxyd.transcribe(self.path, "local-test-key", "whisper"), "one two")

    def test_invalid_recordings_never_reach_transport(self):
        audio = wav_bytes(self.frames)
        with patch("voxyd.subprocess.run") as transport:
            for name, data in (
                ("wrong format", b"test notes" * 800),
                ("truncated", audio[:-128]),
                ("silent", wav_bytes(bytes(len(self.frames)))),
            ):
                with self.subTest(name=name):
                    self.path.write_bytes(data)
                    with self.assertRaises(RuntimeError):
                        voxyd.transcribe(self.path, "local-test-key", "whisper")
            with self.path.open("wb") as clip:
                clip.truncate(voxyd.MAX_AUDIO_BYTES + 1)
            with self.assertRaises(RuntimeError):
                voxyd.transcribe(self.path, "local-test-key", "whisper")
            transport.assert_not_called()
