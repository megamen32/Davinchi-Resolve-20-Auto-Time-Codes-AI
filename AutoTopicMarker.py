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

# ============= НАСТРОЙКИ =============
# Заполните эти параметры под вашу систему
LLM_API_BASE = "http://localhost:1234/v1"  # URL вашего LLM Studio (обычно localhost:1234)
LLM_API_KEY = "not-needed"                  # Если не требуется, оставьте "not-needed"
LLM_MODEL = "qwen3-14b"               # Название модели, которую вы используете
MANUAL_SRT_PATH = ""                  # Если авто-экспорт недоступен, укажите путь к .srt здесь
AUTO_CREATE_SUBTITLES_FROM_AUDIO = False    # Создать субтитры из аудио, если нет готового SRT

# Настройки для анализа
MAX_CHARS_PER_REQUEST = 4096  # Макс. символов для отправки в LLM (чтобы не превысить контекст)
TEMPERATURE = 0.2              # Температура генерации (меньше = более детерминированно)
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
        "ExportAudio": False,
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
    for ext in (".srt", ".vtt", ".txt"):
        path = os.path.join(temp_dir, base_name + ext)
        if os.path.exists(path):
            candidates.append(path)

    if not candidates:
        # fallback: ищем файлы с префиксом имени
        try:
            for name in os.listdir(temp_dir):
                lower_name = name.lower()
                if not lower_name.startswith(base_name.lower()):
                    continue
                if lower_name.endswith((".srt", ".vtt", ".txt")):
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
    print("Прямой экспорт недоступен, пробуем через render settings...")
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
    current_line = ""
    
    with open(srt_path, 'r', encoding='utf-8') as f:
        lines = f.readlines()
    
    i = 0
    while i < len(lines):
        line = lines[i].strip()
        
        # Пропускаем пустые строки и номера субтитров
        if not line or line.isdigit():
            i += 1
            continue
        
        # Проверяем, является ли строка временной меткой (содержит -->)
        if '-->' in line:
            # Извлекаем начальное время
            time_str = line.split(' --> ')[0].strip()
            
            # Следующая строка - текст субтитра
            i += 1
            text_lines = []
            while i < len(lines) and lines[i].strip() and '-->' not in lines[i]:
                text_lines.append(lines[i].strip())
                i += 1
            
            if text_lines:
                text = ' '.join(text_lines)
                formatted_lines.append(f"[{time_str}] {text}")
            continue
        else:
            i += 1
    
    return '\n'.join(formatted_lines)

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
    
    try:
        response = requests.post(
            f"{LLM_API_BASE}/chat/completions",
            headers=headers,
            json=payload,
            timeout=120  # Увеличиваем таймаут для больших текстов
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
                segments = json.loads(content)
                return segments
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
        # Повторный шанс для ручного режима.
        srt_path = get_manual_srt_path()
        if not srt_path:
            print("Ошибка: Не удалось экспортировать субтитры")
            try:
                input("Нажмите Enter для выхода...")
            except Exception:
                pass
            return
    
    # Шаг 2: Парсим SRT в текст с таймкодами
    print("\n[2/4] Анализ субтитров...")
    text_with_timecodes = parse_srt_to_text_with_timecodes(srt_path)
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
    
    segments = analyze_text_with_llm(text_with_timecodes)
    if not segments:
        print("Ошибка: Не удалось получить ответ от LLM")
        try:
            input("Нажмите Enter для выхода...")
        except Exception:
            pass
        return
    
    print(f"Получено {len(segments)} тематических сегментов")
    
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

    input("\nНажмите Enter для завершения...")

if __name__ == "__main__":
    main()
