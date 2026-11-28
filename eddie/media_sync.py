"""`scripts/sync_demo_video.sh`: put the demo film where the explorer serves it from.

Local mode copies a cut out of the film project (`~/eddie-demo/out`, which is only ever read)
into `data/media/`. By default that is the project's own 720p web copy (`eddie_demo_720p.mp4`);
the 1080p final master (`eddie_demo.mp4`) is transcoded to 720p only when there is no web copy.
A web-ready file is remuxed with `+faststart` (playback starts before the whole file arrives)
and its metadata stripped, without re-encoding. The poster is taken from the title card at 0:04
of the copied file, so it always matches the cut being served.

The cut ("final" or "draft") is what the film card says. The film project writes its 720p after
the master it was made from (`make render-final`: `eddie_demo.mp4`, then the 720p; `make draft`:
`eddie_demo_draft.mp4`, then the 720p), so `cut_of` calls the 720p final only when the newest
master beside it is `eddie_demo.mp4` and the 720p was written after it. Anything else is a draft:
a file never claims to be the final cut without that evidence. `--cut` overrides the inference,
and `--expect-sha256` refuses any source other than the exact file that was checked, before
anything is written.

YouTube mode only rewrites the sidecar: the film card embeds the public upload, the local
poster stays (no third-party request until someone presses play), and the MP4 stops being
served or shipped. `scripts/deploy_prod.sh sync` then carries either to the cluster.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import re
import shutil
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

from eddie import media

MAX_REMUX_BYTES = 80 * 1024 * 1024
MAX_HEIGHT = 1080
POSTER_AT_S = 4.0  # the title card "A FISTFUL OF TOKENS" is on screen from 2.5 s to 7.5 s
CUTS = ("final", "draft")
FINAL_MASTER, DRAFT_MASTER, WEB_COPY = "eddie_demo.mp4", "eddie_demo_draft.mp4", "eddie_demo_720p.mp4"
SHA256 = re.compile(r"^[0-9a-f]{64}$")


class SyncError(RuntimeError):
    pass


def _run(argv: list[str]) -> str:
    res = subprocess.run(argv, capture_output=True, text=True, check=False, timeout=900)
    if res.returncode != 0:
        raise SyncError(f"{Path(argv[0]).name} failed: {res.stderr.strip()[-400:]}")
    return res.stdout


def probe(path: Path) -> dict[str, Any]:
    raw = json.loads(_run(["ffprobe", "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(path)]))
    video = next((s for s in raw.get("streams", []) if s.get("codec_type") == "video"), None)
    audio = next((s for s in raw.get("streams", []) if s.get("codec_type") == "audio"), None)
    if video is None:
        raise SyncError(f"{path.name} has no video stream")
    return {
        "duration_s": round(float(raw.get("format", {}).get("duration") or 0.0), 3),
        "width": int(video.get("width") or 0), "height": int(video.get("height") or 0),
        "vcodec": video.get("codec_name"), "pix_fmt": video.get("pix_fmt"),
        "acodec": audio.get("codec_name") if audio else None, "bytes": path.stat().st_size,
    }


def cut_of(src: Path) -> tuple[str, str]:
    """The cut a film project file holds, and why. "final" only with evidence; anything else is a draft."""
    if src.name == FINAL_MASTER:
        return "final", f"{FINAL_MASTER} is the film project's final master"
    if src.name != WEB_COPY:
        return "draft", f"{src.name} is not one of the film project's final files"
    final, draft = src.with_name(FINAL_MASTER), src.with_name(DRAFT_MASTER)
    if not final.is_file():
        return "draft", f"there is no {FINAL_MASTER} beside {src.name}"
    final_at = final.stat().st_mtime_ns
    if draft.is_file() and draft.stat().st_mtime_ns >= final_at:
        return "draft", f"{DRAFT_MASTER} is newer than {FINAL_MASTER}, so the 720p comes from a draft render"
    if src.stat().st_mtime_ns <= final_at:
        return "draft", f"{src.name} is not newer than {FINAL_MASTER} (the film project may be mid-render)"
    return "final", f"{src.name} was written after {FINAL_MASTER}, the newest master beside it"


def choose_source(demo_dir: Path) -> tuple[Path, str, str]:
    """The film project's own 720p first (its tuned web encode); the 1080p final master only without one."""
    web, final = demo_dir / "out" / WEB_COPY, demo_dir / "out" / FINAL_MASTER
    if web.is_file():
        return (web, *cut_of(web))
    if final.is_file():
        return (final, *cut_of(final))
    raise SyncError(f"no film in {demo_dir / 'out'} (looked for {WEB_COPY}, then {FINAL_MASTER})")


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while chunk := fh.read(1 << 20):
            h.update(chunk)
    return h.hexdigest()


def write_sidecar(media_dir: Path, data: dict[str, Any]) -> None:
    media_dir.mkdir(parents=True, exist_ok=True)
    tmp = media_dir / f".{media.SIDECAR_NAME}.tmp"
    tmp.write_text(json.dumps(data, indent=2))
    os.replace(tmp, media_dir / media.SIDECAR_NAME)


def _poster_tmp(poster: Path) -> Path:
    return poster.with_name(f".{poster.name}.tmp.jpg")


def _grab_poster(video: Path, out: Path, at_s: float) -> None:
    _run(["ffmpeg", "-v", "error", "-y", "-ss", f"{at_s:.2f}", "-i", str(video), "-frames:v", "1",
          "-vf", "scale=1280:-2", "-q:v", "3", str(out)])


def extract_poster(video: Path, poster: Path, at_s: float) -> None:
    tmp = _poster_tmp(poster)
    _grab_poster(video, tmp, at_s)
    os.replace(tmp, poster)


def now() -> str:
    return dt.datetime.now(tz=dt.UTC).isoformat(timespec="seconds")


def sync_local(*, media_dir: Path, demo_dir: Path, src: Path | None = None, poster_at: float = POSTER_AT_S,
               log: Callable[[str], None] = print, cut: str | None = None,
               expect_sha256: str | None = None) -> dict[str, Any]:
    for tool in ("ffmpeg", "ffprobe"):
        if shutil.which(tool) is None:
            raise SyncError(f"{tool} is missing")
    if cut is not None and cut not in CUTS:
        raise SyncError(f"unknown cut {cut!r}: use one of {', '.join(CUTS)}")
    expect = (expect_sha256 or "").strip().lower() or None
    if expect is not None and not SHA256.fullmatch(expect):
        raise SyncError("--expect-sha256 must be 64 hexadecimal characters")
    if src is not None:
        if not src.is_file():
            raise SyncError(f"no such film: {src}")
        inferred, why = cut_of(src)
    else:
        src, inferred, why = choose_source(demo_dir)
    if cut is None:
        cut = inferred
    elif cut == inferred:
        why = f"--cut {cut}, which the files agree with: {why}"
    else:
        why = f"--cut {cut}, although the files alone would say {inferred}: {why}"
    before = src.stat()
    source_sha256 = _sha256(src)  # checked before any ffmpeg work: a mismatch leaves everything as it was
    if expect is not None and source_sha256 != expect:
        raise SyncError(f"{src.name} has sha256 {source_sha256[:12]}…, not the expected {expect[:12]}…: "
                        "the film project may have re-rendered it. Nothing was changed.")
    log(f"source: {src} (sha256 {source_sha256[:12]}…); {cut} cut: {why}")
    info = probe(src)
    if not 30 <= info["duration_s"] <= 300:
        raise SyncError(f"{src.name} lasts {info['duration_s']} s; a demo film is 30 s to 5 min")
    media_dir.mkdir(parents=True, exist_ok=True)
    dst, poster = media_dir / media.VIDEO_NAME, media_dir / media.POSTER_NAME
    tmp, poster_tmp = media_dir / f".{media.VIDEO_NAME}.tmp.mp4", _poster_tmp(poster)
    web_ready = info["vcodec"] == "h264" and info["pix_fmt"] == "yuv420p" and info["acodec"] in ("aac", None)
    try:  # all ffmpeg work happens on temporary files: a failure leaves the served film as it was
        if web_ready and info["bytes"] <= MAX_REMUX_BYTES and info["height"] <= MAX_HEIGHT:
            log(f"remuxing {src.name} ({info['bytes'] / 1e6:.1f} MB, {info['width']}x{info['height']}) with +faststart")
            _run(["ffmpeg", "-v", "error", "-y", "-i", str(src), "-map", "0:v:0", "-map", "0:a:0?", "-c", "copy",
                  "-movflags", "+faststart", "-map_metadata", "-1", str(tmp)])
        else:
            log(f"transcoding {src.name} ({info['bytes'] / 1e6:.1f} MB, {info['width']}x{info['height']}, "
                f"{info['vcodec']}) to 720p H.264 for the web")
            _run(["ffmpeg", "-v", "error", "-y", "-i", str(src), "-map", "0:v:0", "-map", "0:a:0?", "-c:v", "libx264",
                  "-preset", "medium", "-crf", "21", "-vf", "scale=-2:720", "-pix_fmt", "yuv420p", "-c:a", "aac",
                  "-b:a", "128k", "-movflags", "+faststart", "-map_metadata", "-1", str(tmp)])
        after = src.stat()
        if (after.st_size, after.st_mtime_ns) != (before.st_size, before.st_mtime_ns):
            raise SyncError(f"{src.name} changed while it was being copied (the film project is rendering). "
                            "Nothing was changed.")
        out = probe(tmp)
        _grab_poster(tmp, poster_tmp, poster_at)  # from the copied file, so the poster matches this cut
        # new inodes: release folders hard-linked to the old files keep the old cut
        os.replace(tmp, dst)
        os.replace(poster_tmp, poster)
    finally:
        for leftover in (tmp, poster_tmp):
            leftover.unlink(missing_ok=True)
    sidecar = {
        "title": media.TITLE, "mode": "local", "cut": cut, "source": src.name, "duration_s": out["duration_s"],
        "width": out["width"], "height": out["height"], "bytes": out["bytes"], "sha256": _sha256(dst),
        "source_sha256": source_sha256, "poster_at_s": poster_at, "synced_at": now(),
    }
    write_sidecar(media_dir, sidecar)
    log(f"film: {media.duration_label(out['duration_s'])}, {out['width']}x{out['height']}, {out['bytes'] / 1e6:.1f} MB "
        f"({cut} cut) -> {dst}")
    return sidecar


def sync_youtube(url: str, *, media_dir: Path, log: Callable[[str], None] = print,
                 poster_at: float = POSTER_AT_S) -> dict[str, Any]:
    video_id = media.parse_youtube_id(url)
    sidecar = media.read_sidecar(media_dir)
    poster = media_dir / media.POSTER_NAME
    if not poster.is_file() and (media_dir / media.VIDEO_NAME).is_file():
        extract_poster(media_dir / media.VIDEO_NAME, poster, poster_at)
    if not poster.is_file():
        log("warning: no local poster: the card will show its title only (run a local sync first to get one)")
    sidecar.update({"title": sidecar.get("title") or media.TITLE, "mode": "youtube", "youtube_id": video_id,
                    "cut": "final", "synced_at": now()})
    write_sidecar(media_dir, sidecar)
    log(f"film: YouTube {video_id} ({media.watch_url(video_id)}); the local MP4 is no longer served or shipped")
    return sidecar
