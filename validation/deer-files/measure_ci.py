"""Measure preview outcomes during a regular four-worker backend shard."""

import collections
import ctypes
import json
import os
import struct
import subprocess
import tempfile
import time
import zipfile
from pathlib import Path

from deerflow.skills import export
from deerflow.skills.storage.local_skill_storage import LocalSkillStorage


class Counter:
    def __init__(self, path):
        libc = ctypes.CDLL(None, use_errno=True)
        self.fd = libc.inotify_init1(os.O_NONBLOCK | os.O_CLOEXEC)
        assert self.fd >= 0
        assert libc.inotify_add_watch(self.fd, os.fsencode(path), 0x40 | 0x80 | 0x100 | 0x200) >= 0
        self.events = 0

    def flush(self):
        while True:
            try:
                data = os.read(self.fd, 65536)
            except BlockingIOError:
                return
            start = 0
            while start < len(data):
                _, mask, _, length = struct.unpack_from("iIII", data, start)
                assert not mask & 0x4000
                start += 16 + length
                self.events += 1

    def close(self):
        os.close(self.fd)


class Sample:
    def __init__(self, root, name):
        self.name = name
        self.root = Path(tempfile.mkdtemp(dir=root, prefix="ci-control-"))
        self.file = self.root / "case/custom/note/SKILL.md"
        self.file.parent.mkdir(parents=True)
        self.content = b"---\nname: note\ndescription: Ordinary notes\n---\nhello\n"
        self.file.write_bytes(self.content)
        self.storage = LocalSkillStorage(host_path=str(self.root / "case"))
        current = export.export_manifest(self.storage, "note")
        assert current["can_export"]
        self.revision = current["revision"]
        self.attempts = 0
        self.failures = collections.Counter()
        self.ancestors = collections.Counter()
        self.refresh = []
        self.activity = Counter(root)

    def read(self, kind):
        try:
            if kind == "download":
                a = export.build_skill_export(self.storage, "note", self.revision)
                try:
                    with zipfile.ZipFile(a.file) as z:
                        assert z.read("note/SKILL.md") == self.content
                finally:
                    a.close()
            else:
                r = export.export_manifest(self.storage, "note")
                assert r["can_export"] and r["revision"] == self.revision
        except export.SkillExportError as error:
            assert error.status == 409 and error.code == "skill_changed"
            tb = error.__traceback__
            while tb:
                frame = tb.tb_frame
                if frame.f_code.co_name == "_open_directory_chain":
                    component = frame.f_locals.get("component")
                    if component == "tmp":
                        key = "system_tmp"
                    elif component == self.root.parent.name:
                        key = "own_temp_parent"
                    elif component == self.root.name:
                        key = "fixture_directory"
                    else:
                        key = "other_ancestor"
                    self.ancestors[key] += 1
                    return "chain"
                tb = tb.tb_next
            return "other"
        return None

    def probe(self, kind):
        self.activity.flush()
        self.attempts += 1
        conflict = self.read(kind)
        if conflict:
            self.failures[kind + "." + conflict] += 1
            t0 = time.monotonic()
            refresh = self.read("manifest")
            if not refresh:
                refresh = self.read("download")
            self.refresh.append(
                dict(ms=round((time.monotonic() - t0) * 1000, 2), success=not refresh)
            )

    def final(self, elapsed):
        self.activity.flush()
        self.activity.close()
        assert self.file.read_bytes() == self.content
        print(
            "CI_SAMPLE",
            json.dumps(
                dict(
                    location=self.name,
                    attempts=self.attempts,
                    elapsed=round(elapsed, 2),
                    conflicts=self.failures,
                    directory_events=self.activity.events,
                    events_per_second=round(self.activity.events / elapsed, 3),
                    ancestor=self.ancestors,
                    manual_refresh=self.refresh,
                ),
                sort_keys=True,
            ),
            flush=True,
        )
        import shutil

        shutil.rmtree(self.root)
        assert not self.root.exists()


def main():
    tmp = Path(tempfile.gettempdir())
    assert tmp == Path("/tmp")
    with tempfile.TemporaryDirectory(prefix="isolated-", dir=Path.home()) as independent:
        assert os.stat(independent).st_dev == os.stat(tmp).st_dev
        samples = [Sample(tmp, "shared"), Sample(Path(independent), "isolated")]
        n = 0
        started = time.monotonic()
        env = dict(
            os.environ,
            GITHUB_SHA=subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip(),
        )
        with open(os.environ["WORKER_LOG"], "wb") as stream:
            proc = subprocess.Popen(
                ["uv", "run", "--no-sync", "python", "scripts/ci_test_workers.py", "2", "4"],
                stdout=stream,
                stderr=subprocess.STDOUT,
                env=env,
            )
            try:
                while proc.poll() is None:
                    until = time.monotonic() + 0.04
                    for sample in samples[:: 1 if n % 2 == 0 else -1]:
                        sample.probe("manifest" if n % 4 < 2 else "download")
                    n += 1
                    time.sleep(max(0, until - time.monotonic()))
            finally:
                if proc.poll() is None:
                    proc.terminate()
                proc.wait(timeout=10)
                elapsed = time.monotonic() - started
                for sample in samples:
                    sample.final(elapsed)
            assert proc.returncode == 0
    print("CI_TEMP_CLEANUP OK", flush=True)


if __name__ == "__main__":
    main()
