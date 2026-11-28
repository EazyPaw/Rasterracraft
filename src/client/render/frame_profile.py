"""Opt-in wall-clock timings for the client render loop."""

import json
import logging
from collections import Counter
from dataclasses import dataclass
from datetime import datetime
from math import ceil
from pathlib import Path
from queue import Full, Queue
from threading import Thread
from time import perf_counter_ns


SECOND = 1_000_000_000
SLOW_FRAME_NS = SECOND // 60


def milliseconds(ns):
    return round(ns / 1_000_000, 3)


@dataclass(slots=True)
class FrameSample:
    index: int
    elapsed: int
    scene: str
    camera: tuple[float, float] | None
    moving: bool
    viewport: tuple[int, int]
    block_size: int | None
    backend: str
    duration: int
    stages: dict[str, int]
    details: dict[str, int]


class FrameProfile:
    def __init__(self, directory=Path("output/frame-profile")):
        directory = Path(directory).resolve()
        directory.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().astimezone().strftime("%Y%m%d-%H%M%S-%f")
        self.path = directory / f"frames-{stamp}.jsonl"
        self.file = self.path.open("x", encoding="utf-8")
        self.queue = Queue(maxsize=8)
        self.writer = Thread(target=self._write_reports, name="FrameProfile")
        self.sequence = self.dropped = 0
        self.samples = []
        self.started = self.window_start = self.previous_end = 0
        self.camera = None
        self.queue_finished = False
        self.writer.start()
        logging.info("Frame profile: %s", self.path)

    def begin(self):
        self.last_mark = perf_counter_ns()
        if not self.started:
            self.started = self.window_start = self.previous_end = self.last_mark
        self.stages = {"between_frames": self.last_mark - self.previous_end}
        self.details = {}

    def mark(self, stage):
        now = perf_counter_ns()
        self.stages[stage] = self.stages.get(stage, 0) + now - self.last_mark
        self.last_mark = now

    def detail(self, stage, start):
        """Accumulate a nested timing without advancing the frame checkpoints."""
        now = perf_counter_ns()
        self.details[stage] = self.details.get(stage, 0) + now - start
        return now

    def finish(self, scene, camera, viewport, block_size, backend):
        self.mark("frame_tail")
        now = self.last_mark
        moving = camera is not None and self.camera is not None and camera != self.camera
        self.camera = camera
        self.sequence += 1
        self.samples.append(FrameSample(
            self.sequence, now - self.started, scene, camera, moving, viewport, block_size,
            backend, now - self.previous_end, self.stages, self.details,
        ))
        self.previous_end = now
        if now - self.window_start >= SECOND:
            try:
                self.queue.put_nowait((self.samples, self.dropped))
            except Full:
                self.dropped += len(self.samples)
            self.samples = []
            self.window_start = now

    def close(self):
        self.queue.put((self.samples, self.dropped))
        self.queue.put(None)
        self.writer.join()

    def _write_reports(self):
        try:
            with self.file:
                self._report()
        except Exception:
            logging.exception("Failed to write frame profile: %s", self.path)
            # Keep the render loop and close() independent of a failed disk.
            if not self.queue_finished:
                while self.queue.get() is not None:
                    pass

    def _report(self):
        frames = slow_frames = duration = dropped = 0
        cumulative = Counter()
        cumulative_details = Counter()

        def write(record):
            self.file.write(json.dumps(record, separators=(",", ":")) + "\n")

        write({"type": "header", "version": 1, "slow_frame_ms": milliseconds(SLOW_FRAME_NS),
               "clock": "render-thread wall time", "nested_details": True})
        self.file.flush()
        while (batch := self.queue.get()) is not None:
            samples, dropped = batch
            if not samples:
                continue
            stages = Counter()
            details = Counter()
            peaks = Counter()
            detail_peaks = Counter()
            times = []
            scenes = Counter()
            slow = 0
            for sample in samples:
                parts, nested = sample.stages, sample.details
                total = sample.duration
                stages.update(parts)
                details.update(nested)
                for name, value in parts.items():
                    peaks[name] = max(peaks[name], value)
                for name, value in nested.items():
                    detail_peaks[name] = max(detail_peaks[name], value)
                times.append(total)
                scenes[sample.scene] += 1
                if total >= SLOW_FRAME_NS:
                    slow += 1
                    write({"type": "slow_frame", "frame": sample.index,
                           "elapsed_ms": milliseconds(sample.elapsed),
                           "scene": sample.scene, "camera": sample.camera, "camera_moving": sample.moving,
                           "viewport": sample.viewport, "block_size": sample.block_size, "backend": sample.backend,
                           "frame_ms": milliseconds(total), "largest_stage": max(parts, key=parts.get),
                           "frame_without_limiter_ms": milliseconds(total - parts.get("fps_limit", 0)),
                           "stages_ms": {k: milliseconds(v) for k, v in parts.items()},
                           "details_ms": {k: milliseconds(v) for k, v in nested.items()}})
            times.sort()
            count = len(times)
            total = sum(times)
            p95 = milliseconds(times[ceil(count * .95) - 1])
            fps = count * SECOND / total
            frames += count
            slow_frames += slow
            duration += total
            cumulative.update(stages)
            cumulative_details.update(details)
            write({"type": "window", "last_frame": samples[-1].index, "frames": count,
                   "fps": round(fps, 1), "p95_ms": p95, "max_ms": milliseconds(times[-1]),
                   "slow_frames": slow, "scenes": dict(scenes), "dropped_frames": dropped,
                   "stages": self._window_stats(stages, peaks, count),
                   "details": self._window_stats(details, detail_peaks, count)})
            self.file.flush()
            top = [f"{name} {milliseconds(value / count):.2f}ms"
                   for name, value in stages.most_common() if name != "fps_limit"]
            logging.info("Frames %.1f FPS | p95 %.2f ms | max %.2f ms | slow %d | %s",
                         fps, p95, milliseconds(times[-1]), slow, ", ".join(top[:3]))

        self.queue_finished = True
        write({"type": "total", "frames": frames, "observed_ms": milliseconds(duration),
               "slow_frames": slow_frames, "dropped_frames": dropped,
               "stages_total_ms": {k: milliseconds(v) for k, v in cumulative.most_common()},
               "details_total_ms": {k: milliseconds(v) for k, v in cumulative_details.most_common()}})
        self.file.flush()
        logging.info("Frame profile saved: %s", self.path)

    @staticmethod
    def _window_stats(totals, peaks, frames):
        return {name: {"total_ms": milliseconds(total), "mean_ms_per_frame": milliseconds(total / frames),
                       "max_ms": milliseconds(peaks[name])} for name, total in totals.most_common()}
