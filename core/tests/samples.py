"""Sample data shared by the tests."""
from __future__ import annotations

ENGLISH_SRT = """1
00:00:01,000 --> 00:00:02,500
Hello there.

2
00:00:03,000 --> 00:00:04,500
<i>How are you?</i>
"""

HEBREW_SRT = """1
00:00:01,000 --> 00:00:02,500
שלום לך.

2
00:00:03,000 --> 00:00:04,500
מה שלומך?
"""


def os_result(file_id: int, release: str = "", hash_match: bool = False, downloads: int = 10,
              trusted: bool = False, files: int = 1) -> dict:
    return {"id": str(file_id), "type": "subtitle", "attributes": {
        "release": release, "download_count": downloads, "from_trusted": trusted,
        "moviehash_match": hash_match,
        "files": [{"file_id": file_id + n, "file_name": f"{release}.srt"} for n in range(files)],
    }}
