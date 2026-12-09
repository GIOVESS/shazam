"""Listening component: mic capture, ripple UI, result card and live synced lyrics.

The browser records a short clip as a 16 bit mono WAV and sends it to Python as
{id, wav_b64, sr}. Python answers on the next render through the `result` argument.
The lyric clock runs in the browser and is anchored to the moment recording stopped,
so server and network latency never shift the lyrics.
"""
from __future__ import annotations

from pathlib import Path
from typing import Optional

import streamlit.components.v1 as components

_FRONTEND = Path(__file__).resolve().parent / "frontend"
_component = components.declare_component("shazam_listener", path=str(_FRONTEND))


def listener(result: Optional[dict] = None, library: Optional[dict] = None,
             listen_seconds: int = 8, key: str = "listener"):
    """Render the listener. Returns the latest event ({kind: hello|recording|delete, ...}), or None."""
    return _component(result=result, library=library, listen_seconds=listen_seconds, key=key, default=None)
