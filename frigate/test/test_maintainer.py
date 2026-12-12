import datetime
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

# Mock complex imports before importing maintainer, saving originals so we can
# restore them after import and avoid polluting sys.modules for other tests.
_MOCKED_MODULES = [
    "frigate.comms.inter_process",
    "frigate.comms.detections_updater",
    "frigate.comms.recordings_updater",
    "frigate.config.camera.updater",
]
_originals = {name: sys.modules.get(name) for name in _MOCKED_MODULES}
for name in _MOCKED_MODULES:
    sys.modules[name] = MagicMock()

# Now import the class under test
from frigate.config import FrigateConfig, RetainModeEnum  # noqa: E402
from frigate.record.maintainer import (  # noqa: E402
    RecordingMaintainer,
    is_segment_being_written,
)
from frigate.util.services import get_video_properties  # noqa: E402

# Restore original modules (or remove mock if there was no original)
for name, orig in _originals.items():
    if orig is None:
        sys.modules.pop(name, None)
    else:
        sys.modules[name] = orig


@unittest.skipUnless(os.name == "nt", "Windows file sharing")
class TestWindowsRecordingSegment(unittest.TestCase):
    def test_detects_unfinalized_segment(self):
        with tempfile.TemporaryDirectory() as directory:
            segment = Path(directory) / "segment.mp4"
            with segment.open("wb") as writer:
                writer.write(b"segment")
                self.assertTrue(is_segment_being_written(str(segment)))
            self.assertFalse(is_segment_being_written(str(segment)))


class TestMaintainer(unittest.IsolatedAsyncioTestCase):
    async def test_windows_probes_recording_with_ffprobe_without_opening_opencv(self):
        config = MagicMock(spec=FrigateConfig)
        config.ffmpeg = MagicMock(ffprobe_path="ffprobe")
        config.cameras = {"camera": MagicMock()}
        maintainer = RecordingMaintainer(config, MagicMock())
        start = datetime.datetime(2026, 1, 1, tzinfo=datetime.UTC)
        probe_result = {
            "streams": [
                {
                    "codec_type": "video",
                    "codec_name": "hevc",
                    "width": 1920,
                    "height": 1080,
                }
            ],
            "format": {"duration": "8.25"},
        }
        process = MagicMock(returncode=0)
        process.communicate = AsyncMock(
            return_value=(json.dumps(probe_result).encode(), b"")
        )

        with (
            patch("frigate.record.maintainer.WINDOWS", True),
            patch(
                "frigate.util.services.asyncio.create_subprocess_exec",
                return_value=process,
            ) as start_process,
            patch("frigate.util.services.cv2.VideoCapture") as capture,
        ):
            await maintainer.validate_and_move_segment(
                "camera", [], {"cache_path": "segment.mp4", "start_time": start}
            )

        start_process.assert_awaited_once()
        capture.assert_not_called()
        self.assertEqual(
            maintainer.end_time_cache["segment.mp4"],
            (start + datetime.timedelta(seconds=8.25), 8.25),
        )

    async def test_ffprobe_timeout_terminates_and_reaps_the_process(self):
        process = MagicMock()
        process.communicate = AsyncMock(side_effect=[TimeoutError, (b"", b"")])
        ffmpeg = MagicMock(ffprobe_path="ffprobe")

        with (
            patch(
                "frigate.util.services.asyncio.create_subprocess_exec",
                return_value=process,
            ),
            patch("frigate.util.services.cv2.VideoCapture") as capture,
        ):
            result = await get_video_properties(
                ffmpeg, "segment.mp4", get_duration=True, ffprobe_only=True
            )

        self.assertEqual(result, {"has_valid_video": False, "duration": -1})
        process.kill.assert_called_once_with()
        self.assertEqual(process.communicate.await_count, 2)
        capture.assert_not_called()

    async def test_windows_checks_segment_sharing_without_scanning_process_handles(self):
        config = MagicMock(spec=FrigateConfig)
        config.cameras = {"camera": MagicMock()}
        maintainer = RecordingMaintainer(config, MagicMock())

        with tempfile.TemporaryDirectory() as directory:
            segment = Path(directory) / "camera@20261208185047+0000.mp4"
            segment.touch()
            with (
                patch("frigate.record.maintainer.WINDOWS", True),
                patch("frigate.record.maintainer.CACHE_DIR", directory),
                patch("frigate.record.maintainer.psutil.process_iter") as process_iter,
                patch(
                    "frigate.record.maintainer.is_segment_being_written",
                    return_value=True,
                ) as is_being_written,
                patch.object(maintainer, "validate_and_move_segment") as move_segment,
            ):
                await maintainer.move_files()

            process_iter.assert_not_called()
            is_being_written.assert_called_once_with(str(segment))
            move_segment.assert_not_called()

    async def test_segment_waits_for_first_processed_frame(self):
        config = MagicMock(spec=FrigateConfig)
        config.cameras = {"camera": MagicMock()}
        maintainer = RecordingMaintainer(config, MagicMock())
        start = datetime.datetime(2026, 1, 1, tzinfo=datetime.UTC)
        path = "segment.mp4"
        maintainer.end_time_cache[path] = (start + datetime.timedelta(seconds=10), 10)

        segment = {"cache_path": path, "start_time": start}
        result = await maintainer.validate_and_move_segment("camera", [], segment)

        self.assertIsNone(result)

    async def test_move_files_survives_bad_filename(self):
        config = MagicMock(spec=FrigateConfig)
        config.cameras = {}
        stop_event = MagicMock()

        maintainer = RecordingMaintainer(config, stop_event)

        # We need to mock end_time_cache to avoid key errors if logic proceeds
        maintainer.end_time_cache = {}

        # Mock filesystem
        # One bad file, one good file
        files = ["bad_filename.mp4", "camera@20210101000000+0000.mp4"]

        with patch("os.listdir", return_value=files):
            with patch("os.path.isfile", return_value=True):
                with patch(
                    "frigate.record.maintainer.psutil.process_iter", return_value=[]
                ):
                    with patch("frigate.record.maintainer.logger.warning") as warn:
                        # Mock validate_and_move_segment to avoid further logic
                        maintainer.validate_and_move_segment = MagicMock()

                        try:
                            await maintainer.move_files()
                        except ValueError as e:
                            if "not enough values to unpack" in str(e):
                                self.fail("move_files() crashed on bad filename!")
                            raise e
                        except Exception:
                            # Ignore other errors (like DB connection) as we only care about the unpack crash
                            pass

                        # The bad filename is encountered in multiple loops, but should only warn once.
                        matching = [
                            c
                            for c in warn.call_args_list
                            if c.args
                            and isinstance(c.args[0], str)
                            and "Skipping unexpected files in cache" in c.args[0]
                        ]
                        self.assertEqual(
                            1,
                            len(matching),
                            f"Expected a single warning for unexpected files, got {len(matching)}",
                        )

    async def test_drops_quiet_segment_when_only_motion_retention(self):
        # Regression: when motion retention is enabled but a segment has no
        # motion and no review overlaps it, the segment must still be dropped.
        # Otherwise it sits in cache forever, accumulates, and triggers the
        # "Unable to keep up with recording segments in cache" warning every
        # ~10s as the overflow trim in move_files discards the oldest one.
        config = MagicMock(spec=FrigateConfig)

        camera_config = MagicMock()
        camera_config.record.enabled = True
        camera_config.record.continuous.days = 0
        camera_config.record.motion.days = 1
        camera_config.record.event_pre_capture = 5
        config.cameras = {"test_cam": camera_config}

        stop_event = MagicMock()
        maintainer = RecordingMaintainer(config, stop_event)

        now = datetime.datetime.now(datetime.UTC)
        start_time = now - datetime.timedelta(seconds=20)
        end_time = now - datetime.timedelta(seconds=10)
        cache_path = "/tmp/cache/test_cam@20260417150000+0000.mp4"

        maintainer.end_time_cache = {cache_path: (end_time, 10.0)}
        # Single processed frame well past end_time with no motion/objects.
        maintainer.object_recordings_info["test_cam"] = [(now.timestamp(), [], [], [])]
        maintainer.audio_recordings_info["test_cam"] = []

        maintainer.drop_segment = MagicMock()
        maintainer.recordings_publisher = MagicMock()

        result = await maintainer.validate_and_move_segment(
            "test_cam",
            reviews=[],
            recording={"start_time": start_time, "cache_path": cache_path},
        )

        self.assertIsNone(result)
        maintainer.drop_segment.assert_called_once_with(cache_path)

    async def test_defers_review_overlap_segment_until_metadata_catches_up(self):
        # Regression: a segment overlapping an active_objects review must not
        # be dropped while detection metadata lags behind the segment end,
        # the missing frames may hold the active objects (or continuous
        # retention would keep it anyway).
        config = MagicMock(spec=FrigateConfig)

        camera_config = MagicMock()
        camera_config.record.enabled = True
        camera_config.record.continuous.days = 7
        camera_config.record.motion.days = 0
        camera_config.record.alerts.retain.mode = RetainModeEnum.active_objects
        camera_config.record.get_review_pre_capture.return_value = 5
        camera_config.record.get_review_post_capture.return_value = 5
        config.cameras = {"test_cam": camera_config}

        stop_event = MagicMock()
        maintainer = RecordingMaintainer(config, stop_event)

        now = datetime.datetime.now(datetime.UTC)
        start_time = now - datetime.timedelta(seconds=20)
        end_time = now - datetime.timedelta(seconds=10)
        cache_path = "/tmp/cache/test_cam@20260417150000+0000.mp4"

        maintainer.end_time_cache = {cache_path: (end_time, 10.0)}
        # Metadata has only reached partway into the segment.
        maintainer.object_recordings_info["test_cam"] = [
            (end_time.timestamp() - 8, [], [], [])
        ]
        maintainer.audio_recordings_info["test_cam"] = []

        maintainer.drop_segment = MagicMock()
        maintainer.move_segment = AsyncMock(return_value=None)
        maintainer.recordings_publisher = MagicMock()

        review = MagicMock()
        review.severity = "alert"
        review.start_time = start_time.timestamp() - 30
        review.end_time = None

        result = await maintainer.validate_and_move_segment(
            "test_cam",
            reviews=[review],
            recording={"start_time": start_time, "cache_path": cache_path},
        )

        self.assertIsNone(result)
        maintainer.drop_segment.assert_not_called()
        maintainer.move_segment.assert_not_awaited()

        # Once metadata passes the segment end, continuous retention keeps it.
        maintainer.object_recordings_info["test_cam"].append(
            (now.timestamp(), [], [], [])
        )

        await maintainer.validate_and_move_segment(
            "test_cam",
            reviews=[review],
            recording={"start_time": start_time, "cache_path": cache_path},
        )

        maintainer.drop_segment.assert_not_called()
        maintainer.move_segment.assert_awaited_once()

    async def test_expire_stale_recordings_info_drops_only_absent_cameras(self):
        config = MagicMock(spec=FrigateConfig)
        config.cameras = {}
        stop_event = MagicMock()
        maintainer = RecordingMaintainer(config, stop_event)

        now = datetime.datetime.now().timestamp()
        ancient = now - 86400
        recent = now - 1

        maintainer.object_recordings_info["present_cam"] = [(ancient, [], [], [])]
        maintainer.audio_recordings_info["present_cam"] = [(ancient, 0, [])]

        maintainer.object_recordings_info["absent_cam"] = [
            (ancient, [], [], []),
            (recent, [], [], []),
        ]
        maintainer.audio_recordings_info["absent_cam"] = [
            (ancient, 0, []),
            (recent, 0, []),
        ]

        grouped_recordings = {"present_cam": [{"start_time": ancient}]}

        maintainer._expire_stale_recordings_info(grouped_recordings)

        self.assertEqual(
            maintainer.object_recordings_info["present_cam"], [(ancient, [], [], [])]
        )
        self.assertEqual(
            maintainer.audio_recordings_info["present_cam"], [(ancient, 0, [])]
        )

        self.assertEqual(
            maintainer.object_recordings_info["absent_cam"], [(recent, [], [], [])]
        )
        self.assertEqual(
            maintainer.audio_recordings_info["absent_cam"], [(recent, 0, [])]
        )


if __name__ == "__main__":
    unittest.main()
