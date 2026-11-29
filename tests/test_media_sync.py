"""The film sync decides which cut a file is, and refuses the wrong file before writing anything.

The film project writes its 720p web copy after the master it was made from
(`make render-final`: eddie_demo.mp4 then the 720p; `make draft`: eddie_demo_draft.mp4 then the
720p), so a 720p is the final cut only when the newest master beside it is eddie_demo.mp4 and the
720p is newer still. No ffmpeg here: `_run` and `probe` are stand-ins (tests/test_release.py runs
the real thing).
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

import pytest

from eddie import media
from eddie import media_sync as ms

T0 = 1_800_000_000  # a fixed epoch second; files are stamped T0 + n


def _file(path: Path, at: int, data: bytes = b"film") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    os.utime(path, (T0 + at, T0 + at))
    return path


@pytest.fixture
def out(tmp_path) -> Path:
    return tmp_path / "eddie-demo" / "out"


@pytest.mark.parametrize(
    ("masters", "web_at", "cut", "reason"),
    [
        ({"eddie_demo.mp4": 1}, 2, "final", "written after eddie_demo.mp4"),
        ({"eddie_demo_draft.mp4": 0, "eddie_demo.mp4": 1}, 2, "final", "written after eddie_demo.mp4"),
        ({"eddie_demo.mp4": 1, "eddie_demo_draft.mp4": 3}, 4, "draft", "eddie_demo_draft.mp4 is newer"),
        ({"eddie_demo.mp4": 3, "eddie_demo_draft.mp4": 3}, 4, "draft", "eddie_demo_draft.mp4 is newer"),
        ({"eddie_demo.mp4": 5}, 4, "draft", "mid-render"),  # the master was re-rendered, the 720p not yet
        ({"eddie_demo.mp4": 4}, 4, "draft", "not newer"),
        ({"eddie_demo_draft.mp4": 1}, 2, "draft", "there is no eddie_demo.mp4"),
        ({}, 2, "draft", "there is no eddie_demo.mp4"),
    ],
)
def test_a_720p_is_final_only_when_it_follows_the_final_master(out, masters, web_at, cut, reason):
    for name, at in masters.items():
        _file(out / name, at)
    web = _file(out / ms.WEB_COPY, web_at)
    got, why = ms.cut_of(web)
    assert got == cut and reason in why, why


def test_the_master_is_final_and_any_other_file_a_draft(out):
    assert ms.cut_of(_file(out / "eddie_demo.mp4", 1))[0] == "final"
    for name in ("eddie_demo_draft.mp4", "film.mp4", "eddie_demo_1080p.mp4"):
        assert ms.cut_of(_file(out / name, 2))[0] == "draft", name


def test_the_default_source_is_the_720p_and_the_master_only_without_one(out, tmp_path):
    demo = out.parent
    with pytest.raises(ms.SyncError, match="no film"):
        ms.choose_source(demo)
    _file(out / "eddie_demo.mp4", 1)
    assert ms.choose_source(demo)[:2] == (out / "eddie_demo.mp4", "final")  # transcoded later: no 720p
    _file(out / ms.WEB_COPY, 2)
    assert ms.choose_source(demo)[:2] == (out / ms.WEB_COPY, "final")
    _file(out / "eddie_demo_draft.mp4", 3)
    _file(out / ms.WEB_COPY, 4)  # then `make draft`
    assert ms.choose_source(demo)[:2] == (out / ms.WEB_COPY, "draft")


class FakeFfmpeg:
    """Stands in for ffmpeg and ffprobe: writes each output file and records every call."""

    def __init__(self, monkeypatch, *, on_call=None):
        self.calls: list[list[str]] = []
        self.on_call = on_call
        monkeypatch.setattr(ms.shutil, "which", lambda tool: f"/usr/bin/{tool}")
        monkeypatch.setattr(ms, "_run", self.run)
        monkeypatch.setattr(ms, "probe", self.probe)

    def run(self, argv: list[str]) -> str:
        self.calls.append(argv)
        if self.on_call:
            self.on_call(len(self.calls), argv)
        src = Path(argv[argv.index("-i") + 1])
        Path(argv[-1]).write_bytes(b"POSTER of " + src.name.encode() if argv[-1].endswith(".jpg") else
                                   b"REMUX of " + src.read_bytes())
        return ""

    @staticmethod
    def probe(path: Path) -> dict:
        return {"duration_s": 118.0, "width": 1280, "height": 720, "vcodec": "h264", "pix_fmt": "yuv420p",
                "acodec": "aac", "bytes": path.stat().st_size}


@pytest.fixture
def served(tmp_path) -> Path:
    """data/media/ as it is today: the draft, hard-linked into an earlier release."""
    media_dir = tmp_path / "media"
    media_dir.mkdir()
    (media_dir / media.VIDEO_NAME).write_bytes(b"the draft cut")
    (media_dir / media.POSTER_NAME).write_bytes(b"the draft poster")
    (media_dir / media.SIDECAR_NAME).write_text(json.dumps({"mode": "local", "cut": "draft"}))
    rel = tmp_path / "deploy" / "20261126T181716Z" / "media"
    rel.mkdir(parents=True)
    for name in (media.VIDEO_NAME, media.POSTER_NAME, media.SIDECAR_NAME):
        os.link(media_dir / name, rel / name)
    return media_dir


def _snapshot(directory: Path) -> dict[str, bytes]:
    return {p.name: p.read_bytes() for p in sorted(directory.iterdir())}


def test_a_wrong_sha256_is_refused_before_any_ffmpeg_work(out, served, monkeypatch):
    fake = FakeFfmpeg(monkeypatch)
    _file(out / "eddie_demo.mp4", 1)
    src = _file(out / ms.WEB_COPY, 2, b"a re-rendered film")
    before = _snapshot(served)
    with pytest.raises(ms.SyncError, match="not the expected"):
        ms.sync_local(media_dir=served, demo_dir=out.parent, src=src, cut="final", expect_sha256="ab" * 32,
                      log=lambda *_: None)
    assert fake.calls == [] and _snapshot(served) == before


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [({"expect_sha256": "8b5746ef"}, "64 hexadecimal"), ({"cut": "director's"}, "unknown cut")],
)
def test_malformed_options_are_refused(out, served, monkeypatch, kwargs, message):
    fake = FakeFfmpeg(monkeypatch)
    src = _file(out / ms.WEB_COPY, 2)
    with pytest.raises(ms.SyncError, match=message):
        ms.sync_local(media_dir=served, demo_dir=out.parent, src=src, log=lambda *_: None, **kwargs)
    assert fake.calls == []


def test_a_missing_source_is_refused(out, served, monkeypatch):
    FakeFfmpeg(monkeypatch)
    with pytest.raises(ms.SyncError, match="no such film"):
        ms.sync_local(media_dir=served, demo_dir=out.parent, src=out / ms.WEB_COPY, log=lambda *_: None)


def test_the_final_720p_replaces_the_draft_and_the_poster_comes_from_the_copy(out, served, monkeypatch):
    fake = FakeFfmpeg(monkeypatch)
    _file(out / "eddie_demo_draft.mp4", 0)
    _file(out / "eddie_demo.mp4", 1)
    src = _file(out / ms.WEB_COPY, 2, b"the final cut")
    sha = hashlib.sha256(b"the final cut").hexdigest()
    lines: list[str] = []
    side = ms.sync_local(media_dir=served, demo_dir=out.parent, src=src, cut="final", expect_sha256=sha.upper(),
                         log=lines.append)
    assert side["cut"] == "final" and side["source"] == ms.WEB_COPY and side["source_sha256"] == sha
    assert side["sha256"] == hashlib.sha256(b"REMUX of the final cut").hexdigest()
    assert any("final cut: --cut final, which the files agree with" in line for line in lines), lines
    assert (served / media.VIDEO_NAME).read_bytes() == b"REMUX of the final cut"
    remux, poster = fake.calls
    assert remux[remux.index("-i") + 1] == str(src) and "+faststart" in remux
    assert poster[poster.index("-i") + 1] == str(served / f".{media.VIDEO_NAME}.tmp.mp4")  # the copy, not the draft
    assert (served / media.POSTER_NAME).read_bytes() == b"POSTER of .eddie_demo.mp4.tmp.mp4"
    meta = media.meta(served)
    assert meta["cut"] == "final" and meta["version"] == side["sha256"][:12] and meta["duration_label"] == "1:58"
    assert sorted(p.name for p in served.iterdir()) == sorted([media.VIDEO_NAME, media.POSTER_NAME, media.SIDECAR_NAME])
    # the earlier release still holds the draft: every file was replaced by a new one, never written in place
    rel = served.parent / "deploy" / "20261126T181716Z" / "media"
    assert (rel / media.VIDEO_NAME).read_bytes() == b"the draft cut"
    assert (rel / media.POSTER_NAME).read_bytes() == b"the draft poster"
    assert json.loads((rel / media.SIDECAR_NAME).read_text())["cut"] == "draft"


def test_an_override_against_the_evidence_is_logged(out, served, monkeypatch):
    FakeFfmpeg(monkeypatch)
    src = _file(out / ms.WEB_COPY, 2)  # no master beside it: the files alone say draft
    lines: list[str] = []
    side = ms.sync_local(media_dir=served, demo_dir=out.parent, src=src, cut="final", log=lines.append)
    assert side["cut"] == "final"
    assert any("--cut final, although the files alone would say draft" in line for line in lines), lines


def test_without_options_the_inference_decides(out, served, monkeypatch):
    FakeFfmpeg(monkeypatch)
    _file(out / "eddie_demo.mp4", 1)
    _file(out / ms.WEB_COPY, 2)
    assert ms.sync_local(media_dir=served, demo_dir=out.parent, log=lambda *_: None)["cut"] == "final"


def test_a_source_that_changes_mid_copy_leaves_the_served_film_alone(out, served, monkeypatch):
    def rerender(n, argv):
        if n == 1:  # the film project writes a new 720p while ffmpeg reads the old one
            os.utime(argv[argv.index("-i") + 1], (T0 + 9, T0 + 9))

    FakeFfmpeg(monkeypatch, on_call=rerender)
    _file(out / "eddie_demo.mp4", 1)
    src = _file(out / ms.WEB_COPY, 2)
    before = _snapshot(served)
    with pytest.raises(ms.SyncError, match="changed while it was being copied"):
        ms.sync_local(media_dir=served, demo_dir=out.parent, src=src, log=lambda *_: None)
    assert _snapshot(served) == before  # and no temporary file is left behind


def test_a_failed_poster_leaves_the_served_film_alone(out, served, monkeypatch):
    def fail_on_poster(n, argv):
        if argv[-1].endswith(".jpg"):
            Path(argv[-1]).write_bytes(b"half a jpeg")
            raise ms.SyncError("ffmpeg failed: no frame at 4 s")

    FakeFfmpeg(monkeypatch, on_call=fail_on_poster)
    src = _file(out / ms.WEB_COPY, 2)
    before = _snapshot(served)
    with pytest.raises(ms.SyncError, match="no frame"):
        ms.sync_local(media_dir=served, demo_dir=out.parent, src=src, log=lambda *_: None)
    assert _snapshot(served) == before
