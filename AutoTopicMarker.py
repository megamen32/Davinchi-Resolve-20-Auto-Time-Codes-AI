#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
Auto Topic Marker for DaVinci Resolve
Экспортирует субтитры, отправляет в локальную LLM и создаёт маркеры тем на таймлайне
"""

import json
import requests
import os
import tempfile
import time
import re
import xml.etree.ElementTree as ET
from datetime import timedelta

# ============= НАСТРОЙКИ =============
# Заполните эти параметры под вашу систему
LLM_API_BASE = "http://localhost:1234/v1"  # URL вашего LLM Studio (обычно localhost:1234)
LLM_API_KEY = "not-needed"                  # Если не требуется, оставьте "not-needed"
LLM_MODEL = "qwen3-14b"               # Название модели, которую вы используете
MANUAL_SRT_PATH = ""                  # Если авто-экспорт недоступен, укажите путь к .srt здесь
AUTO_CREATE_SUBTITLES_FROM_AUDIO = False    # Создать субтитры из аудио, если нет готового SRT
SUBTITLE_TRACK_INDEX = 0                    # 0 = авто-поиск, иначе номер subtitle track (1..N)

# Настройки для анализа
MAX_CHARS_PER_REQUEST = 16000  # Макс. символов для отправки в LLM (чтобы не превысить контекст)
TEMPERATURE = 0.2              # Температура генерации (меньше = более детерминированно)
USE_RESPONSE_FORMAT = True     # Включить response_format в /chat/completions
CHUNK_OVERLAP_LINES = 3        # Перекрытие строк между чанками для более ровных границ тем
PRINT_RUTUBE_CHAPTERS = True   # Печатать главы в формате RUTUBE: ЧЧ:ММ:СС - Название
RUTUBE_CHAPTERS_PATH = ""      # Путь для сохранения глав (например C:\\Temp\\rutube_chapters.txt)
# =====================================

def get_resolve():
    """Подключение к DaVinci Resolve"""
    try:
        # Этот объект доступен только внутри среды Resolve
        return bmd.scriptapp("Resolve")
    except NameError:
        print("ОШИБКА: Скрипт должен запускаться из DaVinci Resolve")
        return None

def get_manual_srt_path():
    """Возвращает путь к SRT из настроек или интерактивного ввода"""
    configured = (MANUAL_SRT_PATH or "").strip().strip('"')
    if configured and os.path.exists(configured):
        print(f"Используется SRT из настроек: {configured}")
        return configured
    if configured:
        print(f"MANUAL_SRT_PATH указан, но файл не найден: {configured}")

    print("Можно экспортировать субтитры вручную и указать путь к файлу.")
    try:
        manual = input("Введите полный путь к SRT-файлу (или нажмите Enter для отмены): ")
    except Exception:
        manual = None
    if manual:
        manual = manual.strip().strip('"')
        if os.path.exists(manual):
            return manual
        print(f"Файл не найден: {manual}")
    return None

def create_subtitles_from_audio(resolve, timeline):
    """Пытается создать субтитры из аудио через Timeline.CreateSubtitlesFromAudio"""
    create_func = getattr(timeline, "CreateSubtitlesFromAudio", None)
    if not callable(create_func):
        print("CreateSubtitlesFromAudio недоступен в этой версии Resolve.")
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
            print("Субтитры созданы из аудио (CreateSubtitlesFromAudio).")
            return True
        print("CreateSubtitlesFromAudio вернул False.")
        return False
    except Exception as e:
        print(f"Ошибка CreateSubtitlesFromAudio: {e}")
        return False

def parse_fps_value(fps_value):
    """Преобразует FPS из значений Resolve (например, '29.97 DF') в float."""
    if isinstance(fps_value, (int, float)):
        return float(fps_value)
    s = str(fps_value or "").strip().upper().replace("DF", "").strip()
    if not s:
        return 25.0
    return float(s)

def frame_to_srt_time(frame, fps):
    """Преобразует номер кадра в формат времени SRT: HH:MM:SS,mmm."""
    seconds = float(frame) / float(fps)
    td = timedelta(seconds=seconds)
    total_ms = int(td.total_seconds() * 1000)
    hh = total_ms // 3600000
    mm = (total_ms % 3600000) // 60000
    ss = (total_ms % 60000) // 1000
    ms = total_ms % 1000
    return f"{hh:02d}:{mm:02d}:{ss:02d},{ms:03d}"

def extract_subtitle_item_text(item):
    """Извлекает текст subtitle item через GetName() и fallback GetProperty()."""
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
    """Экспортирует SRT напрямую из subtitle track без Deliver-рендера."""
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
    """Пытается экспортировать SRT из subtitle track (выбранного или авто-найденного)."""
    temp_dir = tempfile.gettempdir()
    out_path = os.path.join(temp_dir, f"temp_subtitles_{int(time.time())}.srt")

    track_count_fn = getattr(timeline, "GetTrackCount", None)
    if not callable(track_count_fn):
        print("GetTrackCount недоступен; экспорт из subtitle track пропущен.")
        return None

    try:
        total_sub_tracks = int(track_count_fn("subtitle") or 0)
    except Exception:
        total_sub_tracks = 0
    if total_sub_tracks < 1:
        print("На таймлайне нет subtitle track.")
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
            print(f"Субтитры собраны из subtitle track {idx}: {path}")
            return path

    print("Не удалось собрать SRT из subtitle track.")
    return None

def export_subtitles_via_render(project, timeline):
    """
    Экспортирует субтитры через Deliver render settings:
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
        print("Render API недоступен: отсутствует SetRenderSettings/AddRenderJob/StartRendering.")
        return None

    try:
        if not set_render_settings(target_settings):
            print("SetRenderSettings вернул False.")
            return None
    except Exception as e:
        print(f"Ошибка SetRenderSettings: {e}")
        return None

    job_id = None
    try:
        job_id = add_render_job()
    except Exception as e:
        print(f"Ошибка AddRenderJob: {e}")
        return None

    if not job_id:
        print("AddRenderJob не вернул job id.")
        return None

    try:
        start_ok = start_rendering(job_id)
        if start_ok is False:
            print("StartRendering вернул False.")
            return None
    except TypeError:
        # На некоторых версиях StartRendering вызывается без аргументов.
        try:
            start_ok = start_rendering()
            if start_ok is False:
                print("StartRendering() вернул False.")
                return None
        except Exception as e:
            print(f"Ошибка StartRendering: {e}")
            return None
    except Exception as e:
        print(f"Ошибка StartRendering: {e}")
        return None

    # Ожидаем завершения рендера с таймаутом.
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

    # Ищем файл субтитров, созданный рендером.
    candidates = []
    for ext in (".srt", ".vtt", ".txt", ".ttml"):
        path = os.path.join(temp_dir, base_name + ext)
        if os.path.exists(path):
            candidates.append(path)
        subtitle_variant = os.path.join(temp_dir, f"{base_name}_Subtitle 1{ext}")
        if os.path.exists(subtitle_variant):
            candidates.append(subtitle_variant)

    if not candidates:
        # fallback: ищем файлы с префиксом имени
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
        print("Render завершился, но файл субтитров не найден.")
        return None

    candidates.sort(key=lambda p: os.path.getmtime(p), reverse=True)
    return candidates[0]

def export_subtitles_from_timeline(resolve):
    """Экспортирует субтитры из текущего таймлайна во временный SRT файл"""
    project = resolve.GetProjectManager().GetCurrentProject()
    if not project:
        print("Ошибка: Нет открытого проекта")
        return None
    
    timeline = project.GetCurrentTimeline()
    if not timeline:
        print("Ошибка: Нет открытого таймлайна")
        return None
    
    # В разных версиях API имя метода и сигнатура отличаются.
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
                print(f"Субтитры экспортированы методом {method_name}: {srt_path}")
                return srt_path
        except TypeError:
            # Несовместимая сигнатура, пробуем следующий вариант.
            continue
        except Exception as e:
            print(f"Ошибка экспорта через {method_name}: {e}")

    # Основной fallback: экспорт через render settings (SeparateFile).
    print("Прямой экспорт недоступен, пробуем собрать SRT из subtitle track...")
    track_srt_path = export_srt_from_timeline_tracks(project, timeline)
    if track_srt_path and os.path.exists(track_srt_path):
        return track_srt_path

    print("Сбор из subtitle track не удался, пробуем через render settings...")
    rendered_path = export_subtitles_via_render(project, timeline)
    if rendered_path and os.path.exists(rendered_path):
        print(f"Субтитры экспортированы через рендер: {rendered_path}")
        return rendered_path

    # Дополнительный fallback: автогенерация + повтор render-экспорта.
    if AUTO_CREATE_SUBTITLES_FROM_AUDIO:
        print("Пробуем CreateSubtitlesFromAudio перед повторным экспортом...")
        if create_subtitles_from_audio(resolve, timeline):
            rendered_path = export_subtitles_via_render(project, timeline)
            if rendered_path and os.path.exists(rendered_path):
                print(f"Субтитры экспортированы после автогенерации: {rendered_path}")
                return rendered_path

    print("Метод экспорта субтитров недоступен или не сработал в этой версии Resolve.")
    return get_manual_srt_path()

def parse_srt_to_text_with_timecodes(srt_path):
    """
    Преобразует SRT файл в текст с временными метками для отправки в LLM
    Возвращает строку вида: [00:00:01,000] Текст субтитра
    """
    if not os.path.exists(srt_path):
        return None

    formatted_lines = []
    with open(srt_path, "r", encoding="utf-8", errors="replace") as f:
        lines = f.readlines()

    i = 0
    while i < len(lines):
        line = lines[i].strip()

        # Пропускаем пустые строки и номера субтитров
        if not line or line.isdigit():
            i += 1
            continue

        # Проверяем, является ли строка временной меткой (содержит -->)
        if "-->" in line:
            # Извлекаем начальное время
            time_str = line.split(" --> ")[0].strip()

            # Следующая строка - текст субтитра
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
    Приводит TTML time expression к формату ЧЧ:ММ:СС,мс.
    Поддержка: HH:MM:SS.mmm / HH:MM:SS,mmm / HH:MM:SS:FF.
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
    Преобразует TTML в текст с временными метками: [ЧЧ:ММ:СС,мс] Текст
    """
    if not os.path.exists(ttml_path):
        return None

    try:
        tree = ET.parse(ttml_path)
        root = tree.getroot()
    except Exception as e:
        print(f"Ошибка чтения TTML: {e}")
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
    Универсальный парсер subtitle-файлов: SRT/TTML.
    """
    ext = os.path.splitext(path)[1].lower()
    if ext == ".ttml":
        return parse_ttml_to_text_with_timecodes(path)
    return parse_srt_to_text_with_timecodes(path)

def analyze_text_with_llm(text):
    """
    Отправляет текст в локальную LLM и получает структуру сегментов
    """
    # Подготавливаем промпт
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

    # Подготовка запроса к OpenAI-совместимому API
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
            timeout=120  # Увеличиваем таймаут для больших текстов
        )
        if response.status_code >= 400 and USE_RESPONSE_FORMAT:
            # Некоторые OpenAI-совместимые серверы не поддерживают response_format.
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
            
            # Извлекаем JSON из ответа (на случай, если модель добавила пояснения)
            content = content.strip()
            if content.startswith('```json'):
                content = content[7:]
            if content.endswith('```'):
                content = content[:-3]
            content = content.strip()
            
            try:
                parsed = json.loads(content)
                # Поддержка редких обёрток вида {"segments":[...]}
                if isinstance(parsed, dict) and isinstance(parsed.get("segments"), list):
                    return parsed.get("segments")
                return parsed
            except json.JSONDecodeError as e:
                print(f"Ошибка парсинга JSON: {e}")
                print(f"Полученный ответ: {content[:500]}...")
                return None
        else:
            print(f"Ошибка API: {response.status_code}")
            print(response.text)
            return None
            
    except requests.exceptions.ConnectionError:
        print(f"Ошибка подключения к LLM API. Проверьте, запущен ли LLM Studio на {LLM_API_BASE}")
        return None
    except Exception as e:
        print(f"Ошибка при запросе к LLM: {e}")
        return None

def _split_text_with_timecodes_into_chunks(text, max_chars, overlap_lines=0):
    """Делит текст вида [time] text на чанки по строкам, не обрезая середину строки."""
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
    """Чистит и удаляет дубли сегментов по start-timecode."""
    if not isinstance(segments, list):
        return []

    normalized = []
    seen = set()
    for seg in segments:
        if not isinstance(seg, dict):
            continue
        start = str(seg.get("start", "")).strip()
        end = str(seg.get("end", "")).strip()
        title = str(seg.get("title", "Тема")).strip() or "Тема"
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
    """Анализирует весь текст: по чанкам, затем объединяет сегменты."""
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
        print(f"Анализ чанка {idx}/{total}...")
        chunk_segments = analyze_text_with_llm(chunk)
        if isinstance(chunk_segments, list):
            all_segments.extend(chunk_segments)
        else:
            print(f"Предупреждение: чанк {idx} не дал валидный список сегментов.")

    merged = _normalize_and_deduplicate_segments(all_segments)
    return merged if merged else None

def timecode_to_frames(timecode_str, fps):
    """
    Конвертирует таймкод (ЧЧ:ММ:СС,мс) в номер кадра
    """
    # Разбираем формат ЧЧ:ММ:СС,мс
    parts = timecode_str.split(':')
    hours = int(parts[0])
    minutes = int(parts[1])
    
    # Секунды и миллисекунды
    sec_parts = parts[2].split(',')
    seconds = int(sec_parts[0])
    milliseconds = int(sec_parts[1]) if len(sec_parts) > 1 else 0
    
    total_seconds = hours * 3600 + minutes * 60 + seconds + milliseconds / 1000.0
    return int(total_seconds * fps)

def timecode_to_seconds(timecode_str):
    """Конвертирует таймкод ЧЧ:ММ:СС[,мс] в секунды (float)."""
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
    """Форматирует секунды в ЧЧ:ММ:СС (без миллисекунд)."""
    total = max(0, int(seconds_value))
    hh = total // 3600
    mm = (total % 3600) // 60
    ss = total % 60
    return f"{hh:02d}:{mm:02d}:{ss:02d}"

def normalize_segments_to_timeline_start(resolve, segments):
    """
    Переводит абсолютные TC (например 01:00:xx) в относительные от начала таймлайна.
    Нужен для корректных маркеров и вывода глав.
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

def format_rutube_chapters(segments):
    """Возвращает строки глав в строгом формате RUTUBE: ЧЧ:ММ:СС - Название."""
    if not isinstance(segments, list):
        return ""

    lines = []
    seen = set()
    for seg in segments:
        if not isinstance(seg, dict):
            continue
        title = str(seg.get("title", "Тема")).strip() or "Тема"
        start = str(seg.get("start", "")).strip()
        if not start:
            continue
        try:
            stamp = seconds_to_hhmmss(timecode_to_seconds(start))
        except Exception:
            continue
        line = f"{stamp} - {title}"
        if line in seen:
            continue
        seen.add(line)
        lines.append(line)
    return "\n".join(lines)

def create_markers_on_timeline(resolve, segments):
    """
    Создаёт маркеры на таймлайне для каждого сегмента
    """
    project = resolve.GetProjectManager().GetCurrentProject()
    timeline = project.GetCurrentTimeline()
    
    # Получаем FPS таймлайна
    fps_setting = timeline.GetSetting("timelineFrameRate")
    try:
        fps = float(fps_setting)
    except:
        fps = 25.0  # По умолчанию, если не удалось получить

    # Удаляем существующие маркеры (опционально - можно закомментировать)
    # timeline.DeleteMarkersByColor("Blue")
    
    markers_created = 0
    for segment in segments:
        try:
            # Конвертируем таймкод в кадры
            start_frame = timecode_to_frames(segment['start'], fps)
            
            # Добавляем маркер
            title = segment.get('title', 'Тема')
            description = segment.get('description', '')
            
            # Используем синий цвет для маркеров тем
            timeline.AddMarker(
                start_frame, 
                "Blue", 
                title, 
                description, 
                1  # Продолжительность в кадрах (1 = моментальный маркер)
            )
            markers_created += 1
            print(f"Маркер добавлен: [{segment['start']}] {title}")
            
        except Exception as e:
            print(f"Ошибка при создании маркера для {segment.get('start', '?')}: {e}")
    
    return markers_created

def main():
    """Основная функция"""
    print("=" * 50)
    print("Auto Topic Marker for DaVinci Resolve")
    print("=" * 50)
    
    # Подключаемся к Resolve
    resolve = get_resolve()
    if not resolve:
        try:
            input("Нажмите Enter для выхода...")
        except Exception:
            pass
        return
    
    # Шаг 1: Экспортируем субтитры
    print("\n[1/4] Экспорт субтитров из таймлайна...")
    srt_path = export_subtitles_from_timeline(resolve)
    if not srt_path:
        print("Ошибка: Не удалось экспортировать субтитры")
        try:
            input("Нажмите Enter для выхода...")
        except Exception:
            pass
        return
    
    # Шаг 2: Парсим SRT в текст с таймкодами
    print("\n[2/4] Анализ субтитров...")
    text_with_timecodes = parse_subtitle_file_to_text_with_timecodes(srt_path)
    if not text_with_timecodes:
        print("Ошибка: Не удалось прочитать субтитры")
        try:
            input("Нажмите Enter для выхода...")
        except Exception:
            pass
        return
    
    print(f"Загружено {len(text_with_timecodes)} символов текста с таймкодами")
    
    # Шаг 3: Отправляем в LLM
    print("\n[3/4] Отправка запроса в локальную LLM...")
    print(f"Подключение к: {LLM_API_BASE}")
    print("Это может занять некоторое время...")
    
    segments = analyze_full_text_with_llm(text_with_timecodes)
    if not segments:
        print("Ошибка: Не удалось получить ответ от LLM")
        try:
            input("Нажмите Enter для выхода...")
        except Exception:
            pass
        return

    segments = normalize_segments_to_timeline_start(resolve, segments)
    
    print(f"Получено {len(segments)} тематических сегментов")

    if PRINT_RUTUBE_CHAPTERS:
        rutube_text = format_rutube_chapters(segments)
        if rutube_text:
            print("\nГлавы для RUTUBE (строгий формат):")
            print(rutube_text)
            if RUTUBE_CHAPTERS_PATH:
                try:
                    with open(RUTUBE_CHAPTERS_PATH, "w", encoding="utf-8") as f:
                        f.write(rutube_text + "\n")
                    print(f"Сохранено в файл: {RUTUBE_CHAPTERS_PATH}")
                except Exception as e:
                    print(f"Не удалось сохранить главы в файл: {e}")
    
    # Шаг 4: Создаём маркеры
    print("\n[4/4] Создание маркеров на таймлайне...")
    markers_count = create_markers_on_timeline(resolve, segments)
    
    print(f"\n✅ Готово! Создано {markers_count} маркеров на таймлайне")
    print("Маркеры отображаются синим цветом на таймлайне")
    
    # Удаляем временный файл
    temp_dir = os.path.abspath(tempfile.gettempdir())
    try:
        abs_srt_path = os.path.abspath(srt_path)
        if abs_srt_path.startswith(temp_dir + os.sep) and os.path.basename(abs_srt_path).startswith("temp_subtitles"):
            os.remove(srt_path)
    except Exception:
        pass

    try:
        input("\nНажмите Enter для завершения...")
    except Exception:
        pass

if __name__ == "__main__":
    main()
