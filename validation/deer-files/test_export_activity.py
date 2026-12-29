"""Measure ordinary temporary-directory traffic during isolated custom skill exports."""

import io
import json
import multiprocessing
import tempfile
import time
import traceback
import zipfile
from collections import Counter
from contextlib import contextmanager

from deerflow.skills import export
from deerflow.skills.storage.local_skill_storage import LocalSkillStorage
from fastapi.testclient import TestClient
from test_gateway_skill_export import app as app


def churn(directory, rate, ready, stop, counts):
    # Create and remove empty temporary directories at the stated rate.
    n = 0
    ready.set()
    start = time.monotonic()
    while not stop.is_set():
        with tempfile.TemporaryDirectory(dir=directory, prefix="parallel-"):
            pass
        n += 1
        delay = n / rate - (time.monotonic() - start)
        if delay > 0:
            stop.wait(delay)
    counts.value = n


@contextmanager
def traffic(folder, rate):
    ctx = multiprocessing.get_context("spawn")
    stop = ctx.Event()
    ready = ctx.Event()
    counts = ctx.Value("l")
    proc = None
    if rate:
        proc = ctx.Process(target=churn, args=(folder, rate, ready, stop, counts))
        proc.start()
        assert ready.wait(30)
    try:
        yield counts
    finally:
        if proc:
            stop.set()
            proc.join(8)
            if proc.is_alive():
                proc.terminate()
                proc.join(2)
            assert proc.exitcode == 0 and counts.value > 0
        assert not list(folder.glob("parallel-*"))


def show(**fields):
    print("\nEXPORT_SAMPLE", json.dumps(fields, sort_keys=True), flush=True)


def read_zip(file, name, expected):
    with zipfile.ZipFile(file) as z:
        assert z.namelist() == [name + "/", name + "/SKILL.md"]
        assert z.read(name + "/SKILL.md") == expected


def run(label, shared, nested, attempt, n):
    for case, folder, rate in [
        ("quiet", shared, 0),
        ("separate", nested, 250),
        ("shared25", shared, 25),
        ("shared250", shared, 250),
    ]:
        bad = Counter()
        recovered = []
        with traffic(folder, rate) as counter:
            t0 = time.monotonic()
            for i in range(n):
                kind = "manifest" if i % 2 == 0 else "download"
                problem = attempt(kind)
                if problem:
                    bad[kind + ":" + problem] += 1
                    before = time.monotonic()
                    # Mimic the UI's explicit refresh and next download.
                    for tries in range(1, 4):
                        if not attempt("manifest") and not attempt("download"):
                            recovered.append(
                                (tries, round((time.monotonic() - before) * 1000, 3))
                            )
                            break
            elapsed = round(time.monotonic() - t0, 3)
        with_no_activity = not attempt("manifest") and not attempt("download")
        assert with_no_activity
        show(
            interface=label,
            case=case,
            attempts=n,
            per_operation=n // 2,
            elapsed_s=elapsed,
            temporary_dirs=counter.value,
            observed_per_s=round(counter.value / elapsed, 1),
            conflicts=bad,
            recovered=recovered,
            post_control=with_no_activity,
        )


def test_controlled_calls(tmp_path):
    shared = tmp_path / "data"
    home = shared / "store"
    nested = shared / "scratch"
    nested.mkdir(parents=True)
    storage = LocalSkillStorage(host_path=str(home))
    package = home / "custom" / "sample"
    package.mkdir(parents=True)
    content = b"---\nname: sample\ndescription: Example\n---\nJust a note.\n"
    (package / "SKILL.md").write_bytes(content)
    manifest = export.export_manifest(storage, "sample")
    assert manifest["can_export"]

    def attempt(kind):
        try:
            if kind == "manifest":
                current = export.export_manifest(storage, "sample")
                assert (
                    current["revision"] == manifest["revision"]
                    and current["can_export"]
                )
            else:
                archive = export.build_skill_export(
                    storage, "sample", manifest["revision"]
                )
                try:
                    read_zip(archive.file, "sample", content)
                finally:
                    archive.close()
        except export.SkillExportError as error:
            assert error.status == 409 and error.code == "skill_changed"
            frames = traceback.extract_tb(error.__traceback__)
            return frames[-2].name + "." + str(frames[-2].lineno)
        return None

    run("storage", shared, nested, attempt, 3000)
    assert (package / "SKILL.md").read_bytes() == content


def test_gateway_routes(app, tmp_path):
    active = app.state.stores["alice"].get_custom_skill_dir("demo")
    assert tmp_path in active.parents
    shared = tmp_path
    nested = shared / "unrelated"
    nested.mkdir()
    contents = (active / "SKILL.md").read_bytes()
    assert contents.endswith(b"alice")
    route = "/api/skills/custom/demo/export"
    with TestClient(app) as client:
        preview = client.get(route + "-manifest")
        assert preview.status_code == 200 and preview.json()["can_export"]
        revision = preview.json()["revision"]

        def attempt(kind):
            r = client.get(
                route
                + (
                    "-manifest"
                    if kind == "manifest"
                    else "?expected_revision=" + revision
                )
            )
            if r.status_code == 409:
                assert (
                    r.json()["detail"]["code"] == "skill_changed"
                    and "content-disposition" not in r.headers
                )
                return "409"
            assert r.status_code == 200, r.status_code
            if kind == "manifest":
                assert r.json()["revision"] == revision and r.json()["can_export"]
            else:
                assert r.headers["content-type"] == "application/zip"
                read_zip(io.BytesIO(r.content), "demo", contents)
            return None

        run("gateway", shared, nested, attempt, 1600)
        assert (active / "SKILL.md").read_bytes() == contents
        changed = active / "note.txt"
        changed.write_text("another note")
        try:
            assert attempt("download") == "409"
            updated = client.get(route + "-manifest")
            assert updated.status_code == 200 and updated.json()["revision"] != revision
        finally:
            changed.unlink()
        assert not attempt("download")
        show(interface="gateway", case="intentional_change", status=409, recovery="ok")
