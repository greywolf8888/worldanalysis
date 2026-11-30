"""Verify localized source-image crops and a playable copy of a PPTX silent clip."""

from fractions import Fraction
from hashlib import file_digest, sha256
import json
from pathlib import PurePosixPath
import posixpath
import re
import subprocess
from urllib.parse import unquote, urlsplit
from xml.etree import ElementTree as ET
from zipfile import BadZipFile, ZipFile

from course_companions import course_file_references
from native_equivalence import run
from project import local_child, sha


REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
DRAWING = "http://schemas.openxmlformats.org/drawingml/2006/main"
PRESENTATION = "http://schemas.openxmlformats.org/presentationml/2006/main"
MEDIA = "http://schemas.microsoft.com/office/powerpoint/2010/main"
ORIGINAL = "原始资料/"
COMPANION = "配套资料/"
FIGURE = "课件/原图/"
IMAGE_LINK = re.compile(r"!\[[^\]\n]+\]\(([^\s)]+)\)")
CITATION = re.compile(r"<!-- (?:配图|段落)出处 [^<>]+ -->")


def asset_hashes(media):
    expected = {}
    for row in media["videos"]:
        for kind in ("original", "playback"):
            name = row[kind]
            if not name.startswith(COMPANION) or not name.endswith(".mp4") or name in expected:
                raise ValueError("须分别指定独立的课内原片和兼容播放文件")
            expected[name] = row[kind + "_sha256"]
    return expected


def check_delta(parent, child, media):
    figures = {row["name"] for row in media["figures"]}
    videos = asset_hashes(media)
    originals = {ORIGINAL + row["source"] for row in (*media["figures"], *media["videos"])}
    if not media["insertions"] or not (figures or videos):
        raise ValueError("历史媒体补强缺少新增证据")
    added_figures, added_videos = set(), set()
    for block in media["insertions"]:
        if not block.strip() or not block.endswith("\n") or child.count(block) != 1:
            raise ValueError("媒体补强须绑定唯一的完整新增段落")
        offset = child.index(block)
        if offset and child[offset - 1] != "\n":
            raise ValueError("媒体补强须从段首加入，原正文须完整保留")
        for line in block.splitlines():
            if not line.strip() or CITATION.fullmatch(line):
                continue
            image = IMAGE_LINK.fullmatch(line)
            if image:
                name = "课件/" + unquote(image[1])
                if name not in figures or name in added_figures:
                    raise ValueError("新增图片未逐件绑定独立原图核查")
                added_figures.add(name)
                continue
            targets = set(course_file_references(line))
            if not targets & videos.keys() or targets - (originals | videos.keys()) or "<script" in line.casefold():
                raise ValueError("历史媒体补强只可加入原图、出处或对应的原件和播放入口")
            for video in media["videos"]:
                pair = {video["original"], video["playback"]}
                if pair & targets and not (pair | {ORIGINAL + video["source"]}) <= targets:
                    raise ValueError("兼容播放、原片及对应原讲义须放在同一段")
            added_videos.update(targets & videos.keys())
        child = child.replace(block, "", 1)
    if child != parent or added_figures != figures or added_videos != videos.keys():
        raise ValueError("历史媒体补强未保持已签正文，或缺少完整的配图和视频入口")


def figure_hashes(project, media, root):
    from PIL import Image

    result = {}
    for figure in media["figures"]:
        name, source, crop = (figure[key] for key in ("name", "source", "crop"))
        if (not name.startswith(FIGURE) or not name.endswith(".png") or name in result
                or not isinstance(crop, list) or len(crop) != 4 or any(type(value) is not int for value in crop)):
            raise ValueError("历史裁图须绑定唯一 PNG 和整数原图坐标")
        image = local_child(root, name)
        original = local_child(project.folder, ORIGINAL + source)
        if sha(original) != figure["source_sha256"] or sha(image) != figure["sha256"]:
            raise ValueError("历史裁图或对应原图指纹不一致")
        left, top, right, bottom = crop
        with Image.open(image) as actual, Image.open(original) as raw:
            if (not (0 <= left < right <= raw.width and 0 <= top < bottom <= raw.height)
                    or actual.size != (right - left, bottom - top)
                    or actual.convert("RGBA").tobytes() != raw.crop(crop).convert("RGBA").tobytes()):
                raise ValueError("裁图与原件指定区域的像素不一致")
        result[name] = figure["sha256"]
    return result


def zip_entry(archive, name):
    if sum(entry.filename == name for entry in archive.infolist()) != 1:
        raise ValueError("原讲义内嵌对象不存在或身份重复")
    return archive.getinfo(name)


def xml(archive, name):
    entry = zip_entry(archive, name)
    if entry.file_size > 4 * 1024 * 1024:
        raise ValueError("讲义内部关系表过大")
    return ET.fromstring(archive.read(entry))


def relationship(archive, part, id_, kind):
    directory, name = posixpath.split(part)
    rels = xml(archive, f"{directory}/_rels/{name}.rels")
    matches = [node for node in rels if node.get("Id") == id_]
    if len(matches) != 1 or matches[0].get("TargetMode", "Internal") != "Internal":
        raise ValueError("原讲义没有唯一的内部媒体关系")
    node = matches[0]
    valid_types = {"slide": {"slide"}, "video": {"video", "media"}}
    if node.get("Type", "").rsplit("/", 1)[-1] not in valid_types[kind]:
        raise ValueError("讲义内部关系类型不匹配")
    target = unquote(node.get("Target", ""))
    resolved = posixpath.normpath(target.lstrip("/") if target.startswith("/") else posixpath.join(directory, target))
    if "\\" in resolved or ":" in resolved or not resolved.startswith("ppt/"):
        raise ValueError("讲义媒体关系不在原件内")
    return resolved


def check_embedded(path, spec, original_path):
    if path.suffix.casefold() != ".pptx" or sha(path) != spec["source_sha256"]:
        raise ValueError("内嵌视频未绑定当前原始 PPTX")
    member = spec["member"]
    if not member.startswith("ppt/media/") or not member.endswith(".mp4"):
        raise ValueError("内嵌对象须是讲义中登记的原 MP4")
    try:
        with ZipFile(path) as archive:
            main = "ppt/presentation.xml"
            slides = xml(archive, main).findall(f"./{{{PRESENTATION}}}sldIdLst/{{{PRESENTATION}}}sldId")
            page = spec["slide"]
            if type(page) is not int or not 1 <= page <= len(slides):
                raise ValueError("原讲义媒体页码无效")
            slide = relationship(archive, main, slides[page - 1].get(f"{{{REL}}}id"), "slide")
            ids = {node.attrib[name] for node in xml(archive, slide).iter()
                   if node.tag in (f"{{{DRAWING}}}videoFile", f"{{{MEDIA}}}media")
                   for name in (f"{{{REL}}}link", f"{{{REL}}}embed") if name in node.attrib}
            if not ids or member not in {relationship(archive, slide, id_, "video") for id_ in ids}:
                raise ValueError("原 MP4 未在所指讲义页内嵌")
            entry = zip_entry(archive, member)
            if not 0 < entry.file_size == original_path.stat().st_size <= 128 * 1024 * 1024:
                raise ValueError("抽取原片的实际字节数与讲义不符")
            with archive.open(entry) as embedded:
                if file_digest(embedded, "sha256").hexdigest() != spec["original_sha256"]:
                    raise ValueError("抽取原片字节不同于讲义内嵌原件")
    except (BadZipFile, ET.ParseError) as error:
        raise ValueError("无法读出原 PPTX 的视频关系") from error


def clip_details(path, playback=False):
    if not 0 < path.stat().st_size <= 128 * 1024 * 1024:
        raise ValueError("只接入可完整复核的短内嵌操作片")
    fields = ("stream=codec_type,codec_name,time_base,width,height,sample_rate,channels:format=duration:"
              "frame=media_type,best_effort_timestamp,nb_samples")
    info = json.loads(run(["ffprobe", "-v", "error", "-protocol_whitelist", "file,pipe", "-show_streams",
                           "-show_format", "-show_frames", "-show_entries", fields, "-of", "json", str(path)], 60))
    streams = info["streams"]
    if sorted(item["codec_type"] for item in streams) != ["audio", "video"]:
        raise ValueError("只接入有一条原始静音轨的短内嵌操作片")
    video = next(item for item in streams if item["codec_type"] == "video")
    audio = next(item for item in streams if item["codec_type"] == "audio")
    if playback and video["codec_name"] != "h264":
        raise ValueError("独立播放版须是可复现的 H.264 MP4")
    duration = Fraction(info["format"]["duration"])
    if not 0 < duration <= 600:
        raise ValueError("此入口只处理不超过十分钟的静音操作片")
    frames = info["frames"]
    pts = [frame["best_effort_timestamp"] * Fraction(video["time_base"])
           for frame in frames if frame["media_type"] == "video"]
    samples = sum(frame["nb_samples"] for frame in frames if frame["media_type"] == "audio")
    if not pts or pts != sorted(set(pts)) or not samples or not 1 <= audio["channels"] <= 8:
        raise ValueError("静音操作片缺有效的全帧时间轴或连续音频")
    zero_hash = sha256()
    blocks, tail = divmod(samples * audio["channels"] * 8, 65536)
    zeroes = bytes(65536)
    for _ in range(blocks):
        zero_hash.update(zeroes)
    zero_hash.update(zeroes[:tail])
    digest = run(["ffmpeg", "-v", "error", "-xerror", "-nostdin", "-protocol_whitelist", "file,pipe", "-i", str(path),
                  "-map", "0:a:0", "-c:a", "pcm_f64le", "-f", "streamhash", "-hash", "sha256", "-"], 60)
    if not re.fullmatch(rf"0,a,SHA256={zero_hash.hexdigest()}\s*", digest):
        raise ValueError("音轨并非全静音或采样遗漏，须走原件和完整音画复核")
    return {"duration": duration, "frames": pts, "picture": (video["width"], video["height"]),
            "audio": (audio["sample_rate"], audio["channels"], samples)}


def check_video(original, playback):
    original_media, playback_media = clip_details(original), clip_details(playback, playback=True)
    if original_media != playback_media:
        raise ValueError("兼容版改动了原操作帧、时间轴或静音采样")
    result = subprocess.run(["ffmpeg", "-v", "error", "-xerror", "-nostdin", "-protocol_whitelist", "file,pipe", "-i",
                             str(original), "-protocol_whitelist", "file,pipe", "-i", str(playback), "-filter_complex",
                             "[0:v][1:v]ssim=stats_file=-", "-an", "-f", "null", "-"], capture_output=True,
                            encoding="utf-8", timeout=120)
    matches = re.findall(r"(?m)^n:(\d+).*?\bAll:([0-9.]+)\s", result.stdout)
    if (result.returncode or result.stderr or [int(frame) for frame, _ in matches]
            != list(range(1, len(original_media["frames"]) + 1)) or any(float(value) < .99 for _, value in matches)):
        raise ValueError("兼容版不能覆盖原片全部画面，或有画面过度偏离原件")
    return original_media["duration"]


def verify_videos(project, media, root):
    result = {}
    for specification in media["videos"]:
        source = local_child(project.folder, ORIGINAL + specification["source"])
        original, playback = (local_child(root, specification[key]) for key in ("original", "playback"))
        if any(sha(path) != specification[key + "_sha256"]
               for key, path in (("original", original), ("playback", playback))):
            raise ValueError("内嵌原片或兼容播放版的指纹与签收不一致")
        check_embedded(source, specification, original)
        try:
            result[specification["playback"]] = check_video(original, playback)
        except (KeyError, TypeError, subprocess.TimeoutExpired) as error:
            raise ValueError("无法复核内嵌片的全部音画和时间轴") from error
    return result


def check_playback(navigation, target, digest, duration, note):
    for row in navigation:
        if row.get("target") != target or row.get("sha256") != digest or row.get("source") != note:
            continue
        result = row.get("obsidian_playback", {})
        sources = [urlsplit(media["currentSrc"]) for media in row.get("rendered_media", [])
                   if isinstance(media.get("currentSrc"), str) and type(media.get("readyState")) is int
                   and media["readyState"] >= 2 and media.get("error") is None]
        if (row.get("clicked") is True and row.get("active_after_click") == target
                and row.get("view_after_click") == "video" and row.get("opened_inside_obsidian") is True
                and any(source.scheme == "app" and unquote(source.path).endswith("/" + target) for source in sources)
                and result.get("started") is True and result.get("ended") is True and result.get("error") is None
                and all(type(result.get(key)) in (int, float) for key in ("duration", "startedAt", "lastTime"))
                and abs(result["duration"] - float(duration)) <= .1
                and 0 <= result["startedAt"] <= .5 and abs(result["lastTime"] - float(duration)) <= .25
                and result["lastTime"] > result["startedAt"]):
            return
    raise ValueError(f"兼容视频未由该版正文实点并在 Obsidian 播完 {target}")
