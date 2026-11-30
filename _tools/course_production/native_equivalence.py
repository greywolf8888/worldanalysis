"""Read-only decoded-media comparison for a proposed raw-source replacement."""

import argparse
from fractions import Fraction
from hashlib import sha256
import json
from pathlib import Path
import re
import subprocess

from preservation import workspace_path
from project import sha


VIDEO_FIELDS = ("width", "height", "pix_fmt", "sample_aspect_ratio", "display_aspect_ratio",
                "field_order", "color_range", "color_space", "color_transfer", "color_primaries",
                "chroma_location", "side_data_list")
AUDIO_FIELDS = ("sample_rate", "channels", "channel_layout", "side_data_list")
CONTAINER_TAGS = {"major_brand", "minor_version", "compatible_brands", "encoder", "handler_name", "vendor_id"}
STREAM_HASH = re.compile(r"^([01]),[av],SHA256=([0-9a-f]{64})$", re.MULTILINE)
UNVERIFIED_SIDE_DATA = {"H.26[45] User Data Unregistered SEI message"}


def run(command, timeout):
    result = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", timeout=timeout)
    if result.returncode or result.stderr:
        raise ValueError(f"音画全轨读取失败：{result.stderr.strip() or result.returncode}")
    return result.stdout


def metadata_tags(document):
    return {key: value for key, value in document.get("tags", {}).items()
            if key not in CONTAINER_TAGS and (key, value) != ("language", "und")}


def probe(path, timeout):
    info = json.loads(run(["ffprobe", "-v", "error", "-show_streams", "-show_chapters", "-show_format",
                           "-of", "json", str(path)], timeout))
    streams = info["streams"]
    if (len(streams) != 2 or {stream["codec_type"] for stream in streams} != {"video", "audio"}
            or info["chapters"] or info["format"].get("nb_programs") or info["format"].get("nb_stream_groups")):
        raise ValueError("只核对一条普通图像轨和一条声音轨，额外轨道、节目和章节须保留原件")
    streams = {stream["codec_type"]: stream for stream in streams}
    video, audio = streams["video"], streams["audio"]
    if (not video.get("pix_fmt") or video.get("field_order") not in (None, "progressive")
            or not audio.get("channel_layout") or not audio.get("sample_rate")
            or audio.get("sample_fmt") not in ("u8", "u8p", "s16", "s16p", "s32", "s32p", "flt", "fltp", "dbl", "dblp")
            or any(video.get("disposition", {}).get(key) for key in ("attached_pic", "timed_thumbnails", "still_image"))):
        raise ValueError("像素格式、画面结构或声道不明确，保留原件")
    common = {"container_tags": metadata_tags(info["format"])}
    for kind, fields in (("video", VIDEO_FIELDS), ("audio", AUDIO_FIELDS)):
        stream = streams[kind]
        common[kind] = {"properties": {key: stream.get(key) for key in fields},
                        "tags": metadata_tags(stream), "disposition": stream.get("disposition", {})}
    return streams, common


def timeline(path, streams, timeout):
    entries = ("frame=media_type,best_effort_timestamp,duration,pkt_duration,nb_samples,"
               "width,height,pix_fmt,color_range,color_space,color_primaries,color_transfer,chroma_location:"
               "frame_side_data=side_data_type")
    rows = run(["ffprobe", "-v", "error", "-show_frames", "-show_entries", entries,
                "-of", "compact=p=0", str(path)], timeout)
    clocks = {kind: Fraction(stream["time_base"]) for kind, stream in streams.items()}
    video = sha256()
    video_count, audio_samples = 0, 0
    video_end, audio_end, audio_start = None, None, None
    unproved_side_data = set()
    for line in rows.splitlines():
        pairs = [entry.split("=", 1) for entry in line.split("|") if "=" in entry]
        frame = dict(pairs)
        extras = {value for key, value in pairs if key.rsplit(":", 1)[-1] == "side_data_type"}
        if extras - UNVERIFIED_SIDE_DATA:
            raise ValueError("存在额外的逐帧附加数据，保留原件")
        unproved_side_data.update(extras)
        kind = frame.get("media_type")
        if kind is None and not line.strip():
            continue
        if kind not in clocks or "best_effort_timestamp" not in frame:
            raise ValueError("未取得可核的音画时间轴")
        start = int(frame["best_effort_timestamp"]) * clocks[kind]
        if kind == "video":
            if any(frame.get(key) != str(streams[kind][key]) for key in ("width", "height", "pix_fmt")):
                raise ValueError("帧尺寸或像素格式发生变化，保留原件")
            duration = int(frame.get("duration", frame.get("pkt_duration", "0"))) * clocks[kind]
            if duration <= 0 or (video_end is not None and start < video_end):
                raise ValueError("画面帧缺少明确时长或时间轴重叠")
            presentation = [frame.get(key) for key in ("width", "height", "pix_fmt", "color_range", "color_space",
                                                       "color_primaries", "color_transfer", "chroma_location")]
            video.update(json.dumps([str(start), str(duration), presentation]).encode("ascii") + b"\n")
            video_end = start + duration
            video_count += 1
            continue
        samples = int(frame.get("nb_samples", "0"))
        if samples <= 0 or (audio_end is not None and start != audio_end):
            raise ValueError("声音采样不连续或时间轴无法证明")
        if audio_start is None:
            audio_start = start
        audio_samples += samples
        audio_end = start + Fraction(samples, int(streams["audio"]["sample_rate"]))
    if not video_count or not audio_samples:
        raise ValueError("未完整读到音画双轨")
    return {"video_frame_count": video_count, "video_timeline_sha256": video.hexdigest(),
            "audio_sample_count_per_channel": audio_samples, "audio_start": str(audio_start),
            "audio_end": str(audio_end)}, sorted(unproved_side_data)


def decoded_hashes(path, pixel_format, timeout):
    output = run(["ffmpeg", "-v", "error", "-xerror", "-nostdin", "-noautorotate", "-i", str(path),
                  "-map", "0:v:0", "-map", "0:a:0", "-fps_mode:v", "passthrough", "-c:v", "rawvideo",
                  "-threads:v", "1", "-pix_fmt", pixel_format, "-c:a", "pcm_f64le",
                  "-f", "streamhash", "-hash", "sha256", "-"], timeout)
    hashes = dict(STREAM_HASH.findall(output))
    if set(hashes) != {"0", "1"}:
        raise ValueError("未取得完整解码音画的校验值")
    return {"video_sha256": hashes["0"], "audio_sha256": hashes["1"]}


def compare(workspace, source, candidate, *, timeout=900):
    """Compare full decoded tracks and timeline, with no cleanup-side effects."""
    workspace = Path(workspace).resolve(strict=True)
    source, candidate = (workspace_path(workspace, path) for path in (source, candidate))
    if source.suffix.casefold() != ".mp4" or any(not path.is_file() for path in (source, candidate)):
        raise ValueError("需要实际普通 MP4 原件与可读取的本地拟保全文件")
    if timeout <= 0:
        raise ValueError("读取时限必须为正数")
    source_sha, candidate_sha = sha(source), sha(candidate)
    files, reports = (source, candidate), []
    for path in files:
        streams, properties = probe(path, timeout)
        times, unproved_side_data = timeline(path, streams, timeout)
        reports.append({"path": str(path), "codec": {kind: stream["codec_name"] for kind, stream in streams.items()},
                        "presentation": properties, "timeline": times, "unproved_frame_side_data": unproved_side_data,
                        "decoded": decoded_hashes(path, streams["video"]["pix_fmt"], timeout)})
    if (sha(source), sha(candidate)) != (source_sha, candidate_sha):
        raise ValueError("核对期间媒体内容有变化，请重新取证")
    original, replacement = reports
    for report, digest in zip(reports, (source_sha, candidate_sha)):
        report["file_sha256"] = digest
        report["bytes"] = Path(report["path"]).stat().st_size
    changed = [key for key in ("presentation", "timeline", "decoded") if original[key] != replacement[key]]
    return {"schema_version": 1, "record_type": "native_av_decoded_comparison", "source": original,
            "candidate": replacement, "same_file_bytes": source_sha == candidate_sha,
            "separate_physical_files": not source.samefile(candidate), "matched": not changed,
            "mismatched_sections": changed, "retirement_allowed": False}


def main(argv=None):
    parser = argparse.ArgumentParser(description="核对完整解码音画与时间轴。此命令只读。")
    parser.add_argument("--workspace", required=True)
    parser.add_argument("--source", required=True)
    parser.add_argument("--candidate", required=True)
    parser.add_argument("--timeout", type=int, default=900, help="每次媒体全轨读取的上限秒数")
    args = parser.parse_args(argv)
    try:
        result = compare(args.workspace, args.source, args.candidate, timeout=args.timeout)
    except (OSError, ValueError, KeyError, subprocess.TimeoutExpired) as error:
        parser.exit(2, f"无法证明完整音画保持一致：{error}\n")
    print(json.dumps(result, ensure_ascii=True, indent=2))
    return 0 if result["matched"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
