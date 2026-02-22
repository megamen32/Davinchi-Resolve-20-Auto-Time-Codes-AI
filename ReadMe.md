# Auto Topic Marker for DaVinci Resolve

This script automatically:
1. Exports subtitles from the current Resolve timeline.
2. Sends subtitle text to a local LLM/backend.
3. Creates topic markers on the timeline.
4. Prints chapter lists in two formats, in this order:
   - YouTube
   - Rutube

## Where to put `AutoTopicMarker.py`

Place the downloaded `AutoTopicMarker.py` file into the DaVinci Resolve Utility scripts folder.

Windows:
`C:\ProgramData\Blackmagic Design\DaVinci Resolve\Fusion\Scripts\Utility\`

macOS:
`/Library/Application Support/Blackmagic Design/DaVinci Resolve/Fusion/Scripts/Utility/`

Linux:
`/opt/resolve/Fusion/Scripts/Utility/`

After copying the file, restart Resolve (or rescan scripts) and run it from the Scripts menu.

## LLM Backend: LM Studio or another API

You must have an OpenAI-compatible backend running before starting the script.

Option 1: LM Studio (recommended)
1. Start LM Studio.
2. Load your model.
3. Start the local server.
4. Keep in `AutoTopicMarker.py`:
`LLM_API_BASE = "http://localhost:1234/v1"`

Option 2: Another backend
- You can use any OpenAI-compatible endpoint.
- Change `LLM_API_BASE` to your backend URL.
- Make sure `LLM_MODEL` matches a model available on that backend.
- If needed, set `LLM_API_KEY` accordingly.

## Chapter Output Rules

### 1) YouTube format (printed first)
Line format:
`00:00 Title`

Rules:
- First chapter is always `00:00`.
- At least 3 chapters are recommended.
- Timestamp format is `mm:ss` or `hh:mm:ss`.
- No hyphen between time and title.
- Exactly: `time + space + title`.

### 2) Rutube format (printed second)
Line format:
`00:00:00 - Title`

Rules:
- Strict `hh:mm:ss` format.
- Hyphen is required between time and title.
- For episodes, the first chapter must be `00:00:00`.

## What to prepare before running

1. Open the required project and timeline in DaVinci Resolve.
2. Make sure the timeline contains a subtitle track with ready subtitles.
3. If subtitles are on a track other than the first one, set:
`SUBTITLE_TRACK_INDEX = 2` (example).
4. Start your local LLM/backend and verify:
`LLM_API_BASE`, `LLM_MODEL`, `LLM_API_KEY`.

## Main settings in `AutoTopicMarker.py`

- `LLM_API_BASE` - model/backend API URL.
- `LLM_MODEL` - model name.
- `LLM_API_KEY` - API key if required by backend.
- `SUBTITLE_TRACK_INDEX`:
  - `0` - auto-detect subtitle track.
  - `1..N` - explicit subtitle track index.
- `MAX_CHARS_PER_REQUEST` - text chunk size for analysis.
- `PRINT_RUTUBE_CHAPTERS = True` - print chapter blocks to console.
- `RUTUBE_CHAPTERS_PATH` - optional file path to save chapter blocks.

Example:
`RUTUBE_CHAPTERS_PATH = r"C:\\Temp\\chapters.txt"`

## How to run

1. Put `AutoTopicMarker.py` into the correct Utility folder for your OS.
2. Launch DaVinci Resolve.
3. Run the script from the Resolve Scripts menu.
4. Wait until all stages are finished (`[1/4]` ... `[4/4]`).

## Output

- Blue topic markers on the timeline.
- Console output with:
  - YouTube chapters (first).
  - Rutube chapters (second).
- If `RUTUBE_CHAPTERS_PATH` is set, both chapter blocks are also written to a file.

## Should chapter output be saved to file?

Yes, this is practical.

Benefits:
- Easy copy/paste to video description.
- Keeps a history of generated results.
- Easy manual edits without rerunning analysis.

If no file is needed, leave:
`RUTUBE_CHAPTERS_PATH = ""`
