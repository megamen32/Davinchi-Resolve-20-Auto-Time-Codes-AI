#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
Auto Topic Marker for DaVinci Resolve
Exports subtitles, sends text to a local LLM, and creates topic markers on the timeline
"""

import json
import requests
import os
import tempfile
import time
import re
import xml.etree.ElementTree as ET
from datetime import timedelta

# ============= SETTINGS =============
# Fill these parameters for your environment
LLM_API_BASE = "http://localhost:1234/v1"  # LM Studio API URL (usually localhost:1234)
LLM_API_KEY = "not-needed"                  # Keep "not-needed" if auth is not required
LLM_MODEL = "qwen3-14b"                     # Model name to use
MANUAL_SRT_PATH = ""                        # Optional .srt path if auto-export is unavailable
AUTO_CREATE_SUBTITLES_FROM_AUDIO = False    # Create subtitles from audio if no SRT is available
SUBTITLE_TRACK_INDEX = 0                    # 0 = auto-detect, otherwise subtitle track number (1..N)

# Analysis settings
MAX_CHARS_PER_REQUEST = 16000  # Max chars sent to LLM in one request (context protection)
TEMPERATURE = 0.2              # Lower value = more deterministic generation
USE_RESPONSE_FORMAT = True     # Enable response_format in /chat/completions
CHUNK_OVERLAP_LINES = 3        # Line overlap between chunks for smoother boundaries
PRINT_RUTUBE_CHAPTERS = True   # Print both chapter formats (YouTube first, then Rutube)
RUTUBE_CHAPTERS_PATH = ""      # Optional output path (for both chapter blocks)
# ====================================

def get_resolve():
    """Connect to DaVinci Resolve."""
    try:
        # This object exists only inside Resolve runtime.
        return bmd.scriptapp("Resolve")
    except NameError:
        print("ERROR: This script must be run from DaVinci Resolve.")
        return None

def get_manual_srt_path():
    """Return SRT path from settings or interactive input."""
    configured = (MANUAL_SRT_PATH or "").strip().strip('"')
    if configured and os.path.exists(configured):
        print(f"Using SRT from settings: {configured}")
        return configured
    if configured:
        print(f"MANUAL_SRT_PATH is set, but file was not found: {configured}")

    print("You can export subtitles manually and provide the file path.")
    try:
        manual = input("Enter full path to SRT file (or press Enter to cancel): ")
    except Exception:
        manual = None
    if manual:
        manual = manual.strip().strip('"')
        if os.path.exists(manual):
            return manual
        print(f"File not found: {manual}")
    return None

def create_subtitles_from_audio(resolve, timeline):
    """Try creating subtitles from audio via Timeline.CreateSubtitlesFromAudio."""
    create_func = getattr(timeline, "CreateSubtitlesFromAudio", None)
    if not callable(create_func):
        print("CreateSubtitlesFromAudio is not available in this Resolve version.")
        return False

    settings = {}
    lang_key = getattr(resolve, "SUBTITLE_LANGUAGE", None)
    lang_val = getattr(resolve, "AUTO_CAPTION_RUSSIAN", None) or getattr(resolve, "AUTO_CAPTION_AUTO", None)
    chars_key = getattr(resolve, "SUBTITLE_CHARS_PER_LINE", None)
    line_break_key = getattr(resolve, "SUBTITLE_LINE_BREAK", None)
    line_break_val = getattr(resolve, "AUTO_CAPTION_LINE_SINGLE", None)
    gap_key = getattr(resolve, "SUBTITLE_GAP", None)

    if lang_key and lang_val:
        settings[lang_key] = lang_val
    if chars_key:
        settings[chars_key] = 42
    if line_break_key and line_break_val:
        settings[line_break_key] = line_break_val
    if gap_key:
        settings[gap_key] = 0

    try:
        success = create_func(settings)
        if success:
            print("Subtitles were created from audio (CreateSubtitlesFromAudio).")
            return True
        print("CreateSubtitlesFromAudio returned False.")
        return False
    except Exception as e:
        print(f"CreateSubtitlesFromAudio error: {e}")
        return False

def parse_fps_value(fps_value):
    """Parse Resolve FPS values (for example, '29.97 DF') into float."""
    if isinstance(fps_value, (int, float)):
        return float(fps_value)
    s = str(fps_value or "").strip().upper().replace("DF", "").strip()
    if not s:
        return 25.0
    return float(s)

def frame_to_srt_time(frame, fps):
    """Convert frame number to SRT time format: HH:MM:SS,mmm."""
    seconds = float(frame) / float(fps)
    td = timedelta(seconds=seconds)
    total_ms = int(td.total_seconds() * 1000)
    hh = total_ms // 3600000
    mm = (total_ms % 3600000) // 60000
    ss = (total_ms % 60000) // 1000
    ms = total_ms % 1000
    return f"{hh:02d}:{mm:02d}:{ss:02d},{ms:03d}"

def extract_subtitle_item_text(item):
    """Extract subtitle item text via GetName() with GetProperty() fallback."""
    text = ""
    try:
        text = item.GetName() or ""
    except Exception:
        text = ""

    text = text.replace("\r\n", "\n").replace("\r", "\n").strip()
    if text:
        return text

    try:
        props = item.GetProperty() or {}
    except Exception:
        props = {}

    for key in ("Text", "Name", "StyledText", "Clip Name"):
        value = props.get(key)
        if isinstance(value, str) and value.strip():
            return value.replace("\r\n", "\n").replace("\r", "\n").strip()
    return ""

def export_srt_from_subtitle_track(project, timeline, track_idx, out_path):
    """Export SRT directly from subtitle track without Deliver render."""
    fps_raw = project.GetSetting("timelineFrameRate") or timeline.GetSetting("timelineFrameRate") or 25
    try:
        fps = parse_fps_value(fps_raw)
    except Exception:
        fps = 25.0

    try:
        items = timeline.GetItemListInTrack("subtitle", track_idx) or []
    except Exception:
        items = []
    if not items:
        return None

    lines = []
    n = 1
    for item in items:
        try:
            start = int(item.GetStart(False))
            end = int(item.GetEnd(False))
        except Exception:
            continue
        if end <= start:
            continue

        text = extract_subtitle_item_text(item)
        lines.append(str(n))
        lines.append(f"{frame_to_srt_time(start, fps)} --> {frame_to_srt_time(end, fps)}")
        lines.append(text if text else " ")
        lines.append("")
        n += 1

    if n == 1:
        return None

    with open(out_path, "w", encoding="utf-8-sig") as f:
        f.write("\n".join(lines))
    return out_path

def export_srt_from_timeline_tracks(project, timeline):
    """Try exporting SRT from subtitle track (selected or auto-detected)."""
    temp_dir = tempfile.gettempdir()
    out_path = os.path.join(temp_dir, f"temp_subtitles_{int(time.time())}.srt")

    track_count_fn = getattr(timeline, "GetTrackCount", None)
    if not callable(track_count_fn):
        print("GetTrackCount is unavailable; subtitle track export was skipped.")
        return None

    try:
        total_sub_tracks = int(track_count_fn("subtitle") or 0)
    except Exception:
        total_sub_tracks = 0
    if total_sub_tracks < 1:
        print("No subtitle tracks found on the timeline.")
        return None

    track_candidates = []
    if isinstance(SUBTITLE_TRACK_INDEX, int) and SUBTITLE_TRACK_INDEX > 0:
        track_candidates = [SUBTITLE_TRACK_INDEX]
    else:
        track_candidates = list(range(1, total_sub_tracks + 1))

    for idx in track_candidates:
        if idx < 1 or idx > total_sub_tracks:
            continue
        path = export_srt_from_subtitle_track(project, timeline, idx, out_path)
        if path and os.path.exists(path):
            print(f"Subtitles collected from subtitle track {idx}: {path}")
            return path

    print("Failed to collect SRT from subtitle track.")
    return None

def export_subtitles_via_render(project, timeline):
    """
    Export subtitles via Deliver render settings:
    ExportSubtitle=True + SubtitleFormat='SeparateFile'
    """
    temp_dir = tempfile.gettempdir()
    base_name = f"temp_subtitles_{int(time.time())}"
    target_settings = {
        "SelectAllFrames": True,
        "TargetDir": temp_dir,
        "CustomName": base_name,
        "ExportVideo": False,
        "ExportAudio": True,
        "ExportSubtitle": True,
        "SubtitleFormat": "SeparateFile",
    }

    set_render_settings = getattr(project, "SetRenderSettings", None)
    add_render_job = getattr(project, "AddRenderJob", None)
    start_rendering = getattr(project, "StartRendering", None)
    is_rendering = getattr(project, "IsRenderingInProgress", None)
    delete_render_job = getattr(project, "DeleteRenderJob", None)

    if not (callable(set_render_settings) and callable(add_render_job) and callable(start_rendering)):
        print("Render API is unavailable: missing SetRenderSettings/AddRenderJob/StartRendering.")
        return None

    try:
        if not set_render_settings(target_settings):
            print("SetRenderSettings returned False.")
            return None
    except Exception as e:
        print(f"SetRenderSettings error: {e}")
        return None

    job_id = None
    try:
        job_id = add_render_job()
    except Exception as e:
        print(f"AddRenderJob error: {e}")
        return None

    if not job_id:
        print("AddRenderJob did not return a job ID.")
        return None

    try:
        start_ok = start_rendering(job_id)
        if start_ok is False:
            print("StartRendering returned False.")
            return None
    except TypeError:
        # On some Resolve versions, StartRendering is called without arguments.
        try:
            start_ok = start_rendering()
            if start_ok is False:
                print("StartRendering() returned False.")
                return None
        except Exception as e:
            print(f"StartRendering error: {e}")
            return None
    except Exception as e:
        print(f"StartRendering error: {e}")
        return None

    # Wait for render completion with timeout.
    deadline = time.time() + 120
    if callable(is_rendering):
        while time.time() < deadline:
            try:
                if not is_rendering():
                    break
            except Exception:
                break
            time.sleep(0.5)
    else:
        time.sleep(3)

    # Look for subtitle file produced by render.
    candidates = []
    for ext in (".srt", ".vtt", ".txt", ".ttml"):
        path = os.path.join(temp_dir, base_name + ext)
        if os.path.exists(path):
            candidates.append(path)
        subtitle_variant = os.path.join(temp_dir, f"{base_name}_Subtitle 1{ext}")
        if os.path.exists(subtitle_variant):
            candidates.append(subtitle_variant)

    if not candidates:
        # Fallback: search files by base name prefix.
        try:
            for name in os.listdir(temp_dir):
                lower_name = name.lower()
                if not lower_name.startswith(base_name.lower()):
                    continue
                if lower_name.endswith((".srt", ".vtt", ".txt", ".ttml")):
                    candidates.append(os.path.join(temp_dir, name))
        except Exception:
            pass

    if callable(delete_render_job):
        try:
            delete_render_job(job_id)
        except Exception:
            pass

    if not candidates:
        print("Render finished, but subtitle file was not found.")
        return None

    candidates.sort(key=lambda p: os.path.getmtime(p), reverse=True)
    return candidates[0]

def export_subtitles_from_timeline(resolve):
    """Export subtitles from current timeline into a temporary SRT file."""
    project = resolve.GetProjectManager().GetCurrentProject()
    if not project:
        print("Error: no open project.")
        return None
    
    timeline = project.GetCurrentTimeline()
    if not timeline:
        print("Error: no open timeline.")
        return None
    
    # Method names/signatures differ between Resolve API versions.
    temp_dir = tempfile.gettempdir()
    srt_path = os.path.join(temp_dir, "temp_subtitles.srt")
    export_variants = (
        ("ExportSubtitle", (srt_path, "srt", 0)),
        ("ExportSubtitle", (srt_path, "srt")),
        ("ExportSubtitles", (srt_path, "srt", 0)),
        ("ExportSubtitles", (srt_path, "srt")),
    )

    for method_name, args in export_variants:
        export_func = getattr(timeline, method_name, None)
        if not callable(export_func):
            continue
        try:
            success = export_func(*args)
            if success:
                print(f"Subtitles exported using {method_name}: {srt_path}")
                return srt_path
        except TypeError:
            # Incompatible signature, try next variant.
            continue
        except Exception as e:
            print(f"Export error via {method_name}: {e}")

    # Primary fallback: export via render settings (SeparateFile).
    print("Direct export is unavailable; trying to collect SRT from subtitle track...")
    track_srt_path = export_srt_from_timeline_tracks(project, timeline)
    if track_srt_path and os.path.exists(track_srt_path):
        return track_srt_path

    print("Subtitle-track collection failed; trying render settings export...")
    rendered_path = export_subtitles_via_render(project, timeline)
    if rendered_path and os.path.exists(rendered_path):
        print(f"Subtitles exported via render: {rendered_path}")
        return rendered_path

    # Extra fallback: auto-captions + re-run render export.
    if AUTO_CREATE_SUBTITLES_FROM_AUDIO:
        print("Trying CreateSubtitlesFromAudio before retrying export...")
        if create_subtitles_from_audio(resolve, timeline):
            rendered_path = export_subtitles_via_render(project, timeline)
            if rendered_path and os.path.exists(rendered_path):
                print(f"Subtitles exported after auto-generation: {rendered_path}")
                return rendered_path

    print("Subtitle export method is unavailable or failed in this Resolve version.")
    return get_manual_srt_path()

def parse_srt_to_text_with_timecodes(srt_path):
    """
    Convert SRT file into timecoded text for LLM input.
    Returns lines in format: [00:00:01,000] Subtitle text
    """
    if not os.path.exists(srt_path):
        return None

    formatted_lines = []
    with open(srt_path, "r", encoding="utf-8", errors="replace") as f:
        lines = f.readlines()

    i = 0
    while i < len(lines):
        line = lines[i].strip()

        # Skip empty lines and subtitle indexes.
        if not line or line.isdigit():
            i += 1
            continue

        # Check if this line is a time range (contains -->).
        if "-->" in line:
            # Extract start time.
            time_str = line.split(" --> ")[0].strip()

            # Next lines contain subtitle text.
            i += 1
            text_lines = []
            while i < len(lines) and lines[i].strip() and "-->" not in lines[i]:
                text_lines.append(lines[i].strip())
                i += 1

            if text_lines:
                text = " ".join(text_lines)
                formatted_lines.append(f"[{time_str}] {text}")
            continue
        else:
            i += 1

    return "\n".join(formatted_lines)

def normalize_ttml_timecode(value):
    """
    Normalize TTML time expression to HH:MM:SS,mmm.
    Supported: HH:MM:SS.mmm / HH:MM:SS,mmm / HH:MM:SS:FF.
    """
    raw = (value or "").strip()
    if not raw:
        return None

    if "." in raw:
        head, frac = raw.split(".", 1)
        ms = (frac + "000")[:3]
        return f"{head},{ms}"

    if "," in raw:
        head, frac = raw.split(",", 1)
        ms = (frac + "000")[:3]
        return f"{head},{ms}"

    parts = raw.split(":")
    if len(parts) == 4 and parts[-1].isdigit():
        ff = int(parts[-1])
        ms = int((ff / 25.0) * 1000)
        return f"{parts[0]}:{parts[1]}:{parts[2]},{ms:03d}"

    if re.match(r"^\d{2}:\d{2}:\d{2}$", raw):
        return raw + ",000"
    return raw

def parse_ttml_to_text_with_timecodes(ttml_path):
    """
    Convert TTML into timecoded text: [HH:MM:SS,mmm] Text
    """
    if not os.path.exists(ttml_path):
        return None

    try:
        tree = ET.parse(ttml_path)
        root = tree.getroot()
    except Exception as e:
        print(f"TTML read error: {e}")
        return None

    formatted_lines = []
    for elem in root.iter():
        if not elem.tag.lower().endswith("p"):
            continue
        begin = elem.attrib.get("begin")
        if not begin:
            continue

        time_str = normalize_ttml_timecode(begin)
        if not time_str:
            continue

        text = " ".join("".join(elem.itertext()).split())
        if text:
            formatted_lines.append(f"[{time_str}] {text}")

    if not formatted_lines:
        return None
    return "\n".join(formatted_lines)

def parse_subtitle_file_to_text_with_timecodes(path):
    """
    Universal parser for subtitle files: SRT/TTML.
    """
    ext = os.path.splitext(path)[1].lower()
    if ext == ".ttml":
        return parse_ttml_to_text_with_timecodes(path)
    return parse_srt_to_text_with_timecodes(path)

def analyze_text_with_llm(text):
    """
    Send text to local LLM and return segment structure.
    """
    # Build prompt.
    prompt = f"""Ты — помощник видеомонтажёра. Проанализируй текст видео с таймкодами и разбей его на логические тематические сегменты.

ВАЖНО: Таймкоды в ответе должны быть ТОЧНО такими же, как в исходном тексте (формат ЧЧ:ММ:СС,мс). Не округляй и не меняй их.

Для каждого сегмента определи:
- start: точный таймкод начала темы (из текста)
- end: таймкод конца темы (можно взять следующий таймкод или последний)
- title: краткое название темы (3-5 слов)
- description: краткое описание (10-15 слов)

Верни ТОЛЬКО JSON-массив объектов с полями: start, end, title, description.
Никаких дополнительных пояснений, только JSON.

Пример формата ответа:
[
  {{
    "start": "00:00:01,000",
    "end": "00:01:30,500",
    "title": "Введение в тему",
    "description": "Обзор основных понятий и целей видео"
  }},
  {{
    "start": "00:01:30,500",
    "end": "00:03:45,200",
    "title": "Основная часть",
    "description": "Детальный разбор ключевых моментов"
  }}
]

Текст для анализа:
{text[:MAX_CHARS_PER_REQUEST]}

JSON ответ:"""

    # Prepare request payload for OpenAI-compatible API.
    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {LLM_API_KEY}"
    }
    
    payload = {
        "model": LLM_MODEL,
        "messages": [
            {"role": "system", "content": "Ты полезный ассистент, который помогает с монтажом видео. Отвечай только JSON."},
            {"role": "user", "content": prompt}
        ],
        "temperature": TEMPERATURE,
        "max_tokens": 2000
    }

    if USE_RESPONSE_FORMAT:
        payload["response_format"] = {
            "type": "json_schema",
            "json_schema": {
                "name": "topic_segments",
                "strict": True,
                "schema": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "start": {"type": "string"},
                            "end": {"type": "string"},
                            "title": {"type": "string"},
                            "description": {"type": "string"}
                        },
                        "required": ["start", "end", "title", "description"],
                        "additionalProperties": False
                    }
                }
            }
        }
    
    try:
        response = requests.post(
            f"{LLM_API_BASE}/chat/completions",
            headers=headers,
            json=payload,
            timeout=120  # Increased timeout for larger inputs
        )
        if response.status_code >= 400 and USE_RESPONSE_FORMAT:
            # Some OpenAI-compatible servers do not support response_format.
            fallback_payload = dict(payload)
            fallback_payload.pop("response_format", None)
            response = requests.post(
                f"{LLM_API_BASE}/chat/completions",
                headers=headers,
                json=fallback_payload,
                timeout=120
            )
        
        if response.status_code == 200:
            result = response.json()
            content = result['choices'][0]['message']['content']
            
            # Extract JSON in case model added wrapping text.
            content = content.strip()
            if content.startswith('```json'):
                content = content[7:]
            if content.endswith('```'):
                content = content[:-3]
            content = content.strip()
            
            try:
                parsed = json.loads(content)
                # Support rare wrappers like {"segments":[...]}.
                if isinstance(parsed, dict) and isinstance(parsed.get("segments"), list):
                    return parsed.get("segments")
                return parsed
            except json.JSONDecodeError as e:
                print(f"JSON parse error: {e}")
                print(f"Received response: {content[:500]}...")
                return None
        else:
            print(f"API error: {response.status_code}")
            print(response.text)
            return None
            
    except requests.exceptions.ConnectionError:
        print(f"LLM API connection error. Check whether LM Studio (or your backend) is running at {LLM_API_BASE}.")
        return None
    except Exception as e:
        print(f"LLM request error: {e}")
        return None

def _split_text_with_timecodes_into_chunks(text, max_chars, overlap_lines=0):
    """Split text lines into chunks without cutting lines in the middle."""
    lines = [ln for ln in (text or "").splitlines() if ln.strip()]
    if not lines:
        return []

    chunks = []
    current = []
    current_len = 0

    for line in lines:
        line_len = len(line) + 1
        if current and current_len + line_len > max_chars:
            chunks.append("\n".join(current))
            if overlap_lines > 0:
                current = current[-overlap_lines:]
                current_len = sum(len(x) + 1 for x in current)
            else:
                current = []
                current_len = 0
        current.append(line)
        current_len += line_len

    if current:
        chunks.append("\n".join(current))
    return chunks

def _normalize_and_deduplicate_segments(segments):
    """Normalize and deduplicate segments by start timecode."""
    if not isinstance(segments, list):
        return []

    normalized = []
    seen = set()
    for seg in segments:
        if not isinstance(seg, dict):
            continue
        start = str(seg.get("start", "")).strip()
        end = str(seg.get("end", "")).strip()
        title = str(seg.get("title", "Topic")).strip() or "Topic"
        description = str(seg.get("description", "")).strip()

        if not start:
            continue
        key = start
        if key in seen:
            continue
        seen.add(key)
        normalized.append({
            "start": start,
            "end": end if end else start,
            "title": title,
            "description": description
        })

    try:
        normalized.sort(key=lambda s: timecode_to_frames(s["start"], 25.0))
    except Exception:
        pass
    return normalized

def analyze_full_text_with_llm(text):
    """Analyze whole text by chunks and merge returned segments."""
    chunks = _split_text_with_timecodes_into_chunks(
        text,
        max_chars=MAX_CHARS_PER_REQUEST,
        overlap_lines=CHUNK_OVERLAP_LINES
    )
    if not chunks:
        return None

    if len(chunks) == 1:
        return analyze_text_with_llm(chunks[0])

    all_segments = []
    total = len(chunks)
    for idx, chunk in enumerate(chunks, start=1):
        print(f"Analyzing chunk {idx}/{total}...")
        chunk_segments = analyze_text_with_llm(chunk)
        if isinstance(chunk_segments, list):
            all_segments.extend(chunk_segments)
        else:
            print(f"Warning: chunk {idx} did not return a valid segment list.")

    merged = _normalize_and_deduplicate_segments(all_segments)
    return merged if merged else None

def timecode_to_frames(timecode_str, fps):
    """
    Convert timecode (HH:MM:SS,ms) to frame number.
    """
    # Parse HH:MM:SS,ms format.
    parts = timecode_str.split(':')
    hours = int(parts[0])
    minutes = int(parts[1])
    
    # Seconds and milliseconds.
    sec_parts = parts[2].split(',')
    seconds = int(sec_parts[0])
    milliseconds = int(sec_parts[1]) if len(sec_parts) > 1 else 0
    
    total_seconds = hours * 3600 + minutes * 60 + seconds + milliseconds / 1000.0
    return int(total_seconds * fps)

def timecode_to_seconds(timecode_str):
    """Convert timecode HH:MM:SS[,ms] to seconds (float)."""
    parts = str(timecode_str).strip().split(':')
    hours = int(parts[0])
    minutes = int(parts[1])
    sec_part = parts[2]
    if ',' in sec_part:
        sec_str, ms_str = sec_part.split(',', 1)
    else:
        sec_str, ms_str = sec_part, "0"
    seconds = int(sec_str)
    milliseconds = int(ms_str[:3].ljust(3, "0")) if ms_str else 0
    return hours * 3600 + minutes * 60 + seconds + milliseconds / 1000.0

def seconds_to_hhmmss(seconds_value):
    """Format seconds as HH:MM:SS (without milliseconds)."""
    total = max(0, int(seconds_value))
    hh = total // 3600
    mm = (total % 3600) // 60
    ss = total % 60
    return f"{hh:02d}:{mm:02d}:{ss:02d}"

def normalize_segments_to_timeline_start(resolve, segments):
    """
    Convert absolute TC (for example 01:00:xx) to timeline-relative TC.
    Needed for correct marker positions and chapter output.
    """
    if not isinstance(segments, list):
        return []

    project = resolve.GetProjectManager().GetCurrentProject()
    timeline = project.GetCurrentTimeline()
    fps_setting = timeline.GetSetting("timelineFrameRate")
    try:
        fps = float(fps_setting)
    except Exception:
        fps = 25.0

    start_frame = 0
    try:
        get_start_frame = getattr(timeline, "GetStartFrame", None)
        if callable(get_start_frame):
            start_frame = int(get_start_frame())
    except Exception:
        start_frame = 0

    if start_frame <= 0:
        return segments

    normalized = []
    for seg in segments:
        if not isinstance(seg, dict):
            continue
        fixed = dict(seg)
        for key in ("start", "end"):
            tc = str(fixed.get(key, "")).strip()
            if not tc:
                continue
            try:
                frame = timecode_to_frames(tc, fps)
                if frame >= start_frame:
                    frame -= start_frame
                fixed[key] = frame_to_srt_time(frame, fps)
            except Exception:
                pass
        normalized.append(fixed)
    return normalized

def _build_chapter_points(segments):
    """
    Normalize segments into sorted unique chapter points: (seconds, title).
    Ensures the first chapter starts at 00:00.
    """
    if not isinstance(segments, list):
        return []

    points = []
    seen_seconds = set()
    for seg in segments:
        if not isinstance(seg, dict):
            continue
        title = str(seg.get("title", "Topic")).strip() or "Topic"
        start = str(seg.get("start", "")).strip()
        if not start:
            continue
        try:
            total_seconds = int(timecode_to_seconds(start))
        except Exception:
            continue
        if total_seconds < 0 or total_seconds in seen_seconds:
            continue
        seen_seconds.add(total_seconds)
        points.append((total_seconds, title))

    points.sort(key=lambda x: x[0])
    if not points:
        return []

    first_title = points[0][1]
    points[0] = (0, first_title)
    return points

def _format_youtube_stamp(seconds_value):
    """Format seconds as YouTube timestamp: mm:ss or hh:mm:ss."""
    total = max(0, int(seconds_value))
    hh = total // 3600
    mm = (total % 3600) // 60
    ss = total % 60
    if hh > 0:
        return f"{hh:02d}:{mm:02d}:{ss:02d}"
    return f"{mm:02d}:{ss:02d}"

def format_youtube_chapters(segments):
    """
    Return YouTube chapters (first):
    00:00 Title
    Rules: first stamp 00:00, minimum 3 chapters, no hyphen.
    """
    points = _build_chapter_points(segments)
    if not points:
        return "", 0

    lines = [f"{_format_youtube_stamp(seconds_value)} {title}" for seconds_value, title in points]
    return "\n".join(lines), len(lines)

def format_rutube_chapters(segments):
    """
    Return Rutube chapters (second):
    00:00:00 - Title
    Rules: strict hh:mm:ss and mandatory hyphen separator.
    """
    points = _build_chapter_points(segments)
    if not points:
        return "", 0

    lines = [f"{seconds_to_hhmmss(seconds_value)} - {title}" for seconds_value, title in points]
    return "\n".join(lines), len(lines)

def create_markers_on_timeline(resolve, segments):
    """
    Create timeline markers for each segment.
    """
    project = resolve.GetProjectManager().GetCurrentProject()
    timeline = project.GetCurrentTimeline()
    
    # Read timeline FPS.
    fps_setting = timeline.GetSetting("timelineFrameRate")
    try:
        fps = float(fps_setting)
    except:
        fps = 25.0  # Fallback default

    # Remove existing markers (optional; keep commented by default).
    # timeline.DeleteMarkersByColor("Blue")
    
    markers_created = 0
    for segment in segments:
        try:
            # Convert timecode to frames.
            start_frame = timecode_to_frames(segment['start'], fps)
            
            # Add marker.
            title = segment.get('title', 'Topic')
            description = segment.get('description', '')
            
            # Use blue color for topic markers.
            timeline.AddMarker(
                start_frame, 
                "Blue", 
                title, 
                description, 
                1  # Marker duration in frames (1 = instant marker)
            )
            markers_created += 1
            print(f"Marker added: [{segment['start']}] {title}")
            
        except Exception as e:
            print(f"Error creating marker for {segment.get('start', '?')}: {e}")
    
    return markers_created

def main():
    """Main entry point."""
    print("=" * 50)
    print("Auto Topic Marker for DaVinci Resolve")
    print("=" * 50)
    
    # Connect to Resolve.
    resolve = get_resolve()
    if not resolve:
        try:
            input("Press Enter to exit...")
        except Exception:
            pass
        return
    
    # Step 1: export subtitles.
    print("\n[1/4] Exporting subtitles from timeline...")
    srt_path = export_subtitles_from_timeline(resolve)
    if not srt_path:
        print("Error: failed to export subtitles.")
        try:
            input("Press Enter to exit...")
        except Exception:
            pass
        return
    
    # Step 2: parse subtitle file into timecoded text.
    print("\n[2/4] Parsing subtitles...")
    text_with_timecodes = parse_subtitle_file_to_text_with_timecodes(srt_path)
    if not text_with_timecodes:
        print("Error: failed to read subtitles.")
        try:
            input("Press Enter to exit...")
        except Exception:
            pass
        return
    
    print(f"Loaded {len(text_with_timecodes)} characters of timecoded text.")
    
    # Step 3: send text to LLM.
    print("\n[3/4] Sending request to local LLM/backend...")
    print(f"Connecting to: {LLM_API_BASE}")
    print("This may take some time...")
    
    segments = analyze_full_text_with_llm(text_with_timecodes)
    if not segments:
        print("Error: failed to get a valid response from LLM/backend.")
        try:
            input("Press Enter to exit...")
        except Exception:
            pass
        return

    segments = normalize_segments_to_timeline_start(resolve, segments)
    
    print(f"Received {len(segments)} topic segments.")

    if PRINT_RUTUBE_CHAPTERS:
        youtube_text, youtube_count = format_youtube_chapters(segments)
        rutube_text, rutube_count = format_rutube_chapters(segments)

        if youtube_text:
            print("\nYouTube chapters:")
            print(youtube_text)
        if rutube_text:
            print("\nRutube chapters:")
            print(rutube_text)

        min_count = min(youtube_count, rutube_count)
        if min_count and min_count < 3:
            print(f"\nWARNING: only {min_count} chapters generated. YouTube/Rutube usually require at least 3 chapters.")

        if RUTUBE_CHAPTERS_PATH and (youtube_text or rutube_text):
            try:
                blocks = []
                if youtube_text:
                    blocks.append("YouTube chapters:\n" + youtube_text)
                if rutube_text:
                    blocks.append("Rutube chapters:\n" + rutube_text)
                with open(RUTUBE_CHAPTERS_PATH, "w", encoding="utf-8") as f:
                    f.write("\n\n".join(blocks) + "\n")
                print(f"Saved chapters to file: {RUTUBE_CHAPTERS_PATH}")
            except Exception as e:
                print(f"Failed to save chapters to file: {e}")
    
    # Step 4: create timeline markers.
    print("\n[4/4] Creating timeline markers...")
    markers_count = create_markers_on_timeline(resolve, segments)
    
    print(f"\nDone. Created {markers_count} markers on the timeline.")
    print("Markers are displayed in blue on the timeline.")
    
    # Remove temporary subtitle file.
    temp_dir = os.path.abspath(tempfile.gettempdir())
    try:
        abs_srt_path = os.path.abspath(srt_path)
        if abs_srt_path.startswith(temp_dir + os.sep) and os.path.basename(abs_srt_path).startswith("temp_subtitles"):
            os.remove(srt_path)
    except Exception:
        pass

    try:
        input("\nPress Enter to finish...")
    except Exception:
        pass

if __name__ == "__main__":
    main()
