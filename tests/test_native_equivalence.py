import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "_tools" / "course_production"))
from native_equivalence import compare


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "requires FFmpeg and FFprobe")
class NativeEquivalenceTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.workspace = Path(directory.name).resolve()
        self.source = self.workspace / "original.mp4"
        self.converted = self.workspace / "converted.mp4"
        self.encode(self.source, "-f", "lavfi", "-i", "testsrc2=size=96x64:rate=25:duration=1",
                    "-f", "lavfi", "-i", "sine=frequency=280:sample_rate=48000:duration=1",
                    "-c:v", "libx264", "-qp", "0", "-c:a", "alac")

    def encode(self, path, *args):
        subprocess.run(["ffmpeg", "-v", "error", "-nostdin", *args, str(path)], check=True,
                       capture_output=True, timeout=30)

    def test_reencoding_and_file_alias_are_distinct_evidence(self):
        self.encode(self.converted, "-i", str(self.source), "-c:v", "libx264", "-preset", "ultrafast", "-qp", "0",
                    "-c:a", "alac")
        result = compare(self.workspace, self.source, self.converted, timeout=30)
        self.assertTrue(result["matched"])
        self.assertTrue(result["separate_physical_files"])
        self.assertFalse(result["same_file_bytes"])
        self.assertFalse(result["retirement_allowed"])
        alias = self.workspace / "alias.mp4"
        os.link(self.source, alias)
        result = compare(self.workspace, self.source, alias, timeout=30)
        self.assertTrue(result["same_file_bytes"])
        self.assertFalse(result["separate_physical_files"])

    def test_audio_and_timeline_changes_each_break_match(self):
        self.encode(self.converted, "-i", str(self.source), "-af", "volume=0.5", "-c:v", "copy", "-c:a", "alac")
        result = compare(self.workspace, self.source, self.converted, timeout=30)
        self.assertEqual(result["mismatched_sections"], ["decoded"])
        self.assertEqual(result["source"]["decoded"]["video_sha256"], result["candidate"]["decoded"]["video_sha256"])
        delay = self.workspace / "delay.mp4"
        self.encode(delay, "-i", str(self.source), "-itsoffset", "0.125", "-i", str(self.source),
                    "-map", "0:v:0", "-map", "1:a:0", "-c", "copy")
        result = compare(self.workspace, self.source, delay, timeout=30)
        self.assertEqual(result["mismatched_sections"], ["timeline"])

    def test_silent_and_multitrack_carriers_are_outside_scope(self):
        self.encode(self.converted, "-i", str(self.source), "-an", "-c:v", "copy")
        with self.assertRaisesRegex(ValueError, "一条普通图像轨和一条声音轨"):
            compare(self.workspace, self.source, self.converted, timeout=30)
        multitrack = self.workspace / "multitrack.mp4"
        self.encode(multitrack, "-i", str(self.source), "-map", "0:v", "-map", "0:a", "-map", "0:a", "-c", "copy")
        with self.assertRaisesRegex(ValueError, "一条普通图像轨和一条声音轨"):
            compare(self.workspace, self.source, multitrack, timeout=30)
