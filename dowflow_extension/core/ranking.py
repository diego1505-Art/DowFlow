"""Smart ranking for normalized Stremio streams.

The ranking is deliberately local and explainable: resolution, HDR/Dolby Vision,
codec, audio/subtitle languages, size, observed reliability and response time.
Engine origin is not a score component.  It does not filter by default;
preferences change the order, and explicit filters can remove known matches.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Mapping

from ..delivery.config import QUALITY_RESOLUTIONS, PreferencesConfig
from ..engines.normalize import dedup_key

_RESOLUTION = re.compile(
    # Russian releases often write 1080р with a Cyrillic р instead of p.
    r"(?<!\d)(2160|1440|1080|720|576|480|360)[pр](?!\d)"
    r"|(?<!\w)(4k|uhd|full\s?hd|fhd)(?!\w)",
    re.IGNORECASE,
)
_HDR = re.compile(r"(?<!\w)(hdr10\+?|hdr10|hdr|hlg)(?!\w)", re.IGNORECASE)
_DV = re.compile(r"(?<!\w)(dolby\s*vision|dovi|dv)(?!\w)", re.IGNORECASE)
_HEVC = re.compile(r"(?<!\w)(hevc|h[ .-]?265|x265)(?!\w)", re.IGNORECASE)
_AV1 = re.compile(r"(?<!\w)(av1)(?!\w)", re.IGNORECASE)
_H264 = re.compile(r"(?<!\w)(h[ .-]?264|x264|avc)(?!\w)", re.IGNORECASE)
_TEN_BIT = re.compile(r"(?<!\w)(10[ .-]?bits?|10bit)(?!\w)", re.IGNORECASE)
_MULTI_AUDIO = re.compile(
    r"(?<!\w)(multi(?:-?audio)?|dual(?:[ -]?audio)?)(?!\w)", re.IGNORECASE
)
_SIZE = re.compile(r"(\d+(?:[.,]\d+)?)\s*(tib|tb|gio|go|gib|gb|mio|mo|mib|mb)\b", re.IGNORECASE)
_CACHED = re.compile(r"(?<!\w)(cached?|cache|instant|⚡)(?!\w)", re.IGNORECASE)
# Peer counts written by the engines: DowFlow/Comet use "👤 12" and DowFlow
# Keyless writes "12 seeders". A torrent nobody seeds cannot start.
_SEEDERS = re.compile(
    r"👤\s*(\d+)|(?<!\w)(\d+)\s*seeders?\b|(?<!\w)seeders?\s*[:=]?\s*(\d+)",
    re.IGNORECASE,
)
# "SUBFRENCH" is glued together, so the word-bounded language patterns below
# never see the "fr" inside it.
_FRENCH_SUBTITLES = re.compile(
    r"(?<![a-z])(subfrench|subs?[- ._]?fr(?:ench)?|french[- ._]?subs?)(?![a-z])",
    re.IGNORECASE,
)

_LANGUAGES = {
    "fr": re.compile(
        r"(?<![a-z])(fr|fre|fra|vf|vff|vfq|vf2|vfi|truefrench|french|français|francais)(?![a-z])",
        re.IGNORECASE,
    ),
    "en": re.compile(r"(?<![a-z])(en|eng|english|vo|vost)(?![a-z])", re.IGNORECASE),
    "es": re.compile(r"(?<![a-z])(es|spa|spanish|español)(?![a-z])", re.IGNORECASE),
    "de": re.compile(r"(?<![a-z])(de|ger|german|deutsch)(?![a-z])", re.IGNORECASE),
    "it": re.compile(r"(?<![a-z])(it|ita|italian|italiano)(?![a-z])", re.IGNORECASE),
    "ja": re.compile(r"(?<![a-z])(ja|jpn|japanese|japonais)(?![a-z])", re.IGNORECASE),
}


@dataclass
class StreamFeatures:
    resolution: int | None = None
    hdr: bool = False
    dolby_vision: bool = False
    codec: str = ""
    ten_bit: bool = False
    audio_languages: set[str] = field(default_factory=set)
    subtitle_languages: set[str] = field(default_factory=set)
    seeders: int | None = None
    size_bytes: int | None = None
    cached: bool = False
    direct: bool = False


def _stream_text(stream: Mapping[str, Any]) -> str:
    hints = stream.get("behaviorHints")
    hints = hints if isinstance(hints, Mapping) else {}
    parts = [
        stream.get("name"),
        stream.get("title"),
        stream.get("description"),
        stream.get("quality"),
        stream.get("codec"),
        stream.get("audio"),
        hints.get("filename"),
    ]
    return " ".join(str(part) for part in parts if part)


def _resolution(text: str) -> int | None:
    found: list[int] = []
    for match in _RESOLUTION.finditer(text):
        token = (match.group(1) or match.group(2) or "").lower().replace(" ", "")
        if token in {"4k", "uhd"}:
            found.append(2160)
        elif token in {"fullhd", "fhd"}:
            found.append(1080)
        elif token.isdigit():
            found.append(int(token))
    return max(found) if found else None


def _size(text: str, stream: Mapping[str, Any]) -> int | None:
    hints = stream.get("behaviorHints")
    if isinstance(hints, Mapping):
        value = hints.get("videoSize")
        if isinstance(value, (int, float)) and value > 0:
            return int(value)
        filename_size = _SIZE.search(str(hints.get("filename") or ""))
        if filename_size:
            text = f"{text} {filename_size.group(0)}"
    match = _SIZE.search(text)
    if not match:
        return None
    value = float(match.group(1).replace(",", "."))
    unit = match.group(2).lower()
    if unit in {"tib", "tb"}:
        value *= 1024**4
    elif unit in {"gio", "go", "gib", "gb"}:
        value *= 1024**3
    else:
        value *= 1024**2
    return int(value)


def _languages(text: str) -> set[str]:
    found = {code for code, pattern in _LANGUAGES.items() if pattern.search(text)}
    if _MULTI_AUDIO.search(text):
        found.add("multi")
    return found


def _seeders(text: str) -> int | None:
    match = _SEEDERS.search(text)
    if not match:
        return None
    value = match.group(1) or match.group(2) or match.group(3)
    return int(value) if value is not None else None


def extract_features(stream: Mapping[str, Any]) -> StreamFeatures:
    text = _stream_text(stream)
    hints = stream.get("behaviorHints")
    hints = hints if isinstance(hints, Mapping) else {}
    subtitles: set[str] = set()
    if re.search(r"(?<!\w)(vostfr|vost|sous[- ]?titres?|subtitles?|subs?)(?!\w)", text, re.IGNORECASE):
        subtitles |= _languages(text)
    if re.search(r"(?<!\w)vostfr(?!\w)", text, re.IGNORECASE):
        subtitles.add("fr")
    if _FRENCH_SUBTITLES.search(text):
        subtitles.add("fr")
    return StreamFeatures(
        resolution=_resolution(text),
        hdr=bool(_HDR.search(text)),
        dolby_vision=bool(_DV.search(text)),
        codec=(
            "hevc"
            if _HEVC.search(text)
            else "av1"
            if _AV1.search(text)
            else "h264"
            if _H264.search(text)
            else ""
        ),
        ten_bit=bool(_TEN_BIT.search(text)),
        audio_languages=_languages(text),
        subtitle_languages=subtitles,
        seeders=_seeders(text),
        size_bytes=_size(text, stream),
        cached=bool(_CACHED.search(text)),
        direct=bool(stream.get("url")),
    )


def _engine_id(stream: Mapping[str, Any]) -> str:
    hints = stream.get("behaviorHints")
    hints = hints if isinstance(hints, Mapping) else {}
    value = hints.get("dowflowEngine")
    if isinstance(value, str) and value:
        return value
    engines = hints.get("dowflowEngines")
    if isinstance(engines, list) and engines:
        return str(engines[0])
    return "unknown"


def _quality_bonus(resolution: int | None, preferred: str) -> float:
    if preferred == "auto":
        return {
            2160: 12.0,
            1440: 9.0,
            1080: 7.0,
            720: 4.0,
            576: 2.0,
            480: 1.0,
            360: 0.0,
        }.get(resolution or 0, 3.0)
    target = QUALITY_RESOLUTIONS.get(preferred)
    if target is None or resolution is None:
        return 0.0
    steps = abs(resolution - target)
    if steps == 0:
        # A chosen quality is decisive: the exact resolution must outrank a
        # 4K stream even when that stream also carries HDR/Dolby Vision/HEVC.
        return 80.0
    if steps <= 360:
        return 20.0
    if steps <= 720:
        return 0.0
    return -20.0


def score_stream(
    stream: Mapping[str, Any],
    preferences: PreferencesConfig,
    *,
    engine_priority: int = 50,
    latency_ms: int | None = None,
    reliability: float = 0.5,
    features: StreamFeatures | None = None,
) -> float:
    if features is None:
        features = extract_features(stream)
    score = {
        2160: 58.0,
        1440: 48.0,
        1080: 43.0,
        720: 30.0,
        576: 18.0,
        480: 12.0,
        360: 5.0,
    }.get(features.resolution or 0, 22.0)
    score += _quality_bonus(features.resolution, preferences.preferred_quality)

    # HDR and Dolby Vision are not shown through the web player's SDR HLS
    # output. They still cost the HEVC software encode, so they only add value
    # for a codec the player can use.
    if preferences.prefer_hdr and features.hdr and features.codec != "hevc":
        score += 8.0
    if (
        preferences.prefer_dolby_vision
        and features.dolby_vision
        and features.codec != "hevc"
    ):
        score += 12.0
    if features.codec == "hevc":
        # The player is Chromium (WebView2) and cannot decode HEVC: every HEVC
        # torrent is transcoded in software, which lags on a 1080p 10-bit file.
        # A source the player can decode natively starts faster and keeps
        # every audio track. An explicit prefer_hevc only breaks ties; it must
        # not outweigh the conversion cost.
        score -= 8.0
        if features.ten_bit:
            score -= 4.0
        if (features.resolution or 0) >= 2160:
            # A 4K HEVC encode is the slowest case for a software transcode.
            score -= 12.0
        if preferences.prefer_hevc:
            score += 2.0
    elif features.codec == "av1":
        score += 1.0
    elif features.codec == "h264":
        score += 4.0

    audio = features.audio_languages
    if preferences.preferred_audio_languages:
        # The chosen audio language comes first: a French 1080p H.264 release
        # must outrank an English 4K one (20 points of resolution gap were
        # enough to push it down when the bonus was only 20).
        for rank, language in enumerate(preferences.preferred_audio_languages):
            if language.casefold() in audio:
                score += max(14.0, 50.0 - rank * 6.0)
                break
    elif audio:
        score += 2.0
    if "multi" in audio:
        score += 4.0

    if preferences.preferred_subtitles and features.subtitle_languages:
        for rank, language in enumerate(preferences.preferred_subtitles):
            if language.casefold() in features.subtitle_languages:
                score += max(8.0, 20.0 - rank * 4.0)
                break

    if features.seeders is not None:
        if features.seeders <= 0:
            score -= 30.0
        elif features.seeders == 1:
            score -= 10.0
        elif features.seeders < 5:
            score -= 4.0
        elif features.seeders >= 50:
            score += 8.0
        elif features.seeders >= 10:
            score += 4.0

    if features.size_bytes is not None:
        gib = features.size_bytes / 1024**3
        if gib < 0.2:
            score -= 4.0
        elif gib <= 20:
            score += 5.0
        elif gib > 60:
            score -= 5.0
    if features.cached:
        score += 4.0
    if features.direct:
        score += 5.0

    # A confirmed BEP-3 index opens the right file inside the torrent. A
    # guessed index can play the wrong episode or fail immediately, so sort it
    # below an otherwise equal stream without removing it (the source stays
    # available when it is the only answer).
    hints = stream.get("behaviorHints")
    if isinstance(hints, Mapping):
        confirmed = hints.get("dowflowFileIdxConfirmed")
        if confirmed is True:
            score += 2.0
        elif confirmed is False:
            score -= 6.0

    # The engine that produced a result is not a quality signal.  Only the
    # measured reliability and response time influence the score; priority is
    # kept for deterministic diagnostics/tie-breaking.
    _ = engine_priority
    score += max(-4.0, min(4.0, (float(reliability) - 0.5) * 8.0))
    if latency_ms is not None:
        score -= min(8.0, max(0.0, latency_ms / 1000.0) * 0.8)
    return score


def filter_streams(
    streams: list[dict],
    preferences: PreferencesConfig,
    *,
    features_map: dict[int, StreamFeatures] | None = None,
) -> list[dict]:
    """Apply explicit user filters without pretending unknown metadata is known."""
    target = {
        "2160p": 2160,
        "1440p": 1440,
        "1080p": 1080,
        "720p": 720,
        "480p": 480,
        "360p": 360,
    }.get(preferences.min_resolution)
    excluded = {
        value.casefold().replace("p", "")
        for value in preferences.excluded_qualities
        if value
    }
    maximum = float(preferences.max_size_gb or 0.0)
    result: list[dict] = []
    for stream in streams:
        if not isinstance(stream, dict):
            continue
        features = None
        if features_map is not None:
            features = features_map.get(id(stream))
        if features is None:
            features = extract_features(stream)
        if target is not None and features.resolution is not None:
            if features.resolution < target:
                continue
        if features.resolution is not None and str(features.resolution) in excluded:
            continue
        if maximum > 0 and features.size_bytes is not None:
            if features.size_bytes / 1024**3 > maximum:
                continue
        result.append(stream)
    return result


def _stream_tiebreak(stream: Mapping[str, Any]) -> tuple[str, str]:
    """Deterministic tie-break so input order (Zilean/Torznab) never matters."""
    return (str(stream.get("name") or ""), str(stream.get("title") or ""))


def _merge_set(values: list[object]) -> list[str]:
    merged: set[str] = set()
    for value in values:
        if isinstance(value, list):
            merged.update(str(item) for item in value if item)
        elif isinstance(value, str) and value:
            merged.add(value)
    return sorted(merged)


def _merge_engines(target: dict, source: Mapping[str, Any]) -> None:
    """Merge two reports of the same torrent/file without losing metadata."""
    hints = target.get("behaviorHints")
    if not isinstance(hints, dict):
        hints = {}
        target["behaviorHints"] = hints
    source_hints = source.get("behaviorHints")
    source_hints = source_hints if isinstance(source_hints, Mapping) else {}

    engines = sorted(
        set(
            _merge_set(
                [hints.get("dowflowEngines"), source_hints.get("dowflowEngines")]
            )
        )
        | {_engine_id(target), _engine_id(source)}
    )
    hints["dowflowEngines"] = engines
    hints["dowflowDuplicateCount"] = max(2, len(engines))

    # Languages/codec/resolution are derived from the display text, so merge
    # the features of both streams instead of keeping only the winning title.
    target_features = extract_features(target)
    source_features = extract_features(source)
    audio = sorted(
        set(_merge_set([hints.get("dowflowAudioLanguages"), source_hints.get("dowflowAudioLanguages")]))
        | target_features.audio_languages
        | source_features.audio_languages
    )
    if audio:
        hints["dowflowAudioLanguages"] = audio
    subtitles = sorted(
        set(_merge_set([hints.get("dowflowSubtitleLanguages"), source_hints.get("dowflowSubtitleLanguages")]))
        | target_features.subtitle_languages
        | source_features.subtitle_languages
    )
    if subtitles:
        hints["dowflowSubtitleLanguages"] = subtitles
    codecs = sorted(
        {codec for codec in (target_features.codec, source_features.codec) if codec}
    )
    if codecs:
        hints["dowflowCodecs"] = codecs
    resolutions = [
        value
        for value in (target_features.resolution, source_features.resolution)
        if isinstance(value, int) and value > 0
    ]
    if resolutions:
        hints["dowflowResolution"] = max(resolutions)

    for key in ("filename", "videoSize", "audioTrackCount"):
        if not hints.get(key) and source_hints.get(key):
            hints[key] = source_hints[key]
    if not target.get("title") and source.get("title"):
        target["title"] = source["title"]
    if not target.get("name") and source.get("name"):
        target["name"] = source["name"]
    source_idx = source.get("fileIdx")
    if isinstance(source_idx, int) and source_idx > 0:
        current_idx = target.get("fileIdx")
        if not isinstance(current_idx, int) or current_idx <= 0:
            target["fileIdx"] = source_idx


# Nominal bitrate, in Mbps, needed for a stable playback of each resolution.
# The values leave a small margin: a 3.5 Mbps line cannot sustain a 1080p
# WEB-DL (about 5 Mbps), while 720p (about 3 Mbps) still fits.
_RESOLUTION_BITRATES: tuple[tuple[int, float], ...] = (
    (2160, 15.0),
    (1440, 9.0),
    (1080, 5.0),
    (720, 3.0),
    (576, 2.0),
    (480, 1.0),
    (360, 0.5),
)


def resolution_for_speed(speed_mbps: float | None) -> int | None:
    """Return the highest resolution the measured line can sustain.

    ``None`` means the speed is unknown and no quality should be preferred.
    """
    try:
        speed = float(speed_mbps or 0.0)
    except (TypeError, ValueError):
        return None
    if speed <= 0:
        return None
    for resolution, required in _RESOLUTION_BITRATES:
        if speed >= required:
            return resolution
    return 360


def order_streams_for_connection(
    streams: list[dict],
    speed_mbps: float | None,
    *,
    preferred_quality: str = "auto",
) -> list[dict]:
    """Keep only sources the measured connection can play without starving.

    The player streams the source bitrate as-is; a 1080p torrent on a slow line
    fills the buffer slower than playback, then the buffer empties and Stremio
    restarts or stops the stream.  The normal ranking voluntarily rewards 4K and
    1080p, and the web fork's auto-play picks the best seeded source, so merely
    moving 720p to the top is not enough: the heavy sources are removed when a
    sustainable one exists.  If nothing fits, the lightest high resolution is
    kept and labelled, so the user can still play something.  An explicit user
    quality is never overridden.
    """
    if preferred_quality != "auto":
        return list(streams)
    target = resolution_for_speed(speed_mbps)
    if target is None:
        return list(streams)

    items: list[tuple[int, int | None, bool, dict]] = []
    for index, stream in enumerate(streams):
        if not isinstance(stream, dict):
            continue
        text = _stream_text(stream)
        items.append((index, _resolution(text), bool(_HEVC.search(text)), stream))

    stable = [item for item in items if item[1] is not None and item[1] <= target]
    if stable:
        # HEVC needs a software/PHP transcode here, while H.264 direct plays in
        # the WebView.  Keep HEVC only when no H.264 version exists at the
        # target resolution.
        non_hevc_target = any(
            resolution == target and not hevc
            for _index, resolution, hevc, _stream in stable
        )
        kept = [
            item
            for item in stable
            if not (non_hevc_target and item[1] == target and item[2])
        ]
        # Keep the order produced by the ranking. Sorting by resolution here
        # pushed an English 4K release above the French 1080p H.264 stream the
        # user asked for, and a heavily seeded source below a dead one.
        return [item[3] for item in kept]

    # Nothing fits: keep the lightest high resolution (a 1080p source is less
    # likely to starve than a 4K one), drop the heavier ones, and label what
    # remains.  Direct/unknown links stay first and unlabelled.
    high = [item for item in items if item[1] is not None]
    unknown = [item for item in items if item[1] is None]
    if high:
        lowest = min(int(item[1]) for item in high if item[1] is not None)
        high = [item for item in high if item[1] == lowest]
        non_hevc = any(not item[2] for item in high)
        if non_hevc:
            high = [item for item in high if not item[2]]
        high.sort(key=lambda item: (int(item[1]), item[0]))
    ordered = [*unknown, *high]

    labelled: list[dict] = []
    for _index, resolution, _hevc, stream in ordered:
        if resolution is not None and resolution > target:
            title = stream.get("title") or stream.get("description")
            if isinstance(title, str):
                prepared = dict(stream)
                # Do not write the target resolution here: the web fork groups
                # streams by the first resolution marker it finds in the title.
                prepared["title"] = f"{title}\n⚠ connexion lente"
                stream = prepared
        labelled.append(stream)
    return labelled


def rank_streams(
    streams: list[dict],
    preferences: PreferencesConfig,
    *,
    engine_priorities: Mapping[str, int] | None = None,
    latency_ms: Mapping[str, int] | None = None,
    reliability: Mapping[str, float] | None = None,
    features_map: dict[int, StreamFeatures] | None = None,
) -> list[dict]:
    priorities = engine_priorities or {}
    latencies = latency_ms or {}
    reliabilities = reliability or {}
    candidates: dict[str, tuple[float, int, dict]] = {}
    for index, stream in enumerate(streams):
        if not isinstance(stream, dict):
            continue
        engine = _engine_id(stream)
        key = dedup_key(stream)
        rel_key = f"{engine}|{key}"
        score = score_stream(
            stream,
            preferences,
            engine_priority=int(priorities.get(engine, 50)),
            latency_ms=latencies.get(engine),
            reliability=float(reliabilities.get(rel_key, reliabilities.get(engine, 0.5))),
            features=(features_map or {}).get(id(stream)),
        )
        previous = candidates.get(key)
        if previous is None:
            candidates[key] = (score, index, stream)
            continue
        previous_score, previous_index, previous_stream = previous
        _merge_engines(previous_stream, stream)
        current_wins = score > previous_score or (
            score == previous_score
            and _stream_tiebreak(stream) < _stream_tiebreak(previous_stream)
        )
        if current_wins:
            _merge_engines(stream, previous_stream)
            candidates[key] = (score, previous_index, stream)

    ordered = sorted(
        candidates.values(),
        key=lambda item: (
            -item[0],
            -float(
                reliabilities.get(
                    f"{_engine_id(item[2])}|{dedup_key(item[2])}",
                    reliabilities.get(_engine_id(item[2]), 0.5),
                )
            ),
            int(latencies.get(_engine_id(item[2]), 999999)),
            dedup_key(item[2]),
            *_stream_tiebreak(item[2]),
        ),
    )
    result: list[dict] = []
    for rank, (score, _index, stream) in enumerate(ordered):
        hints = stream.setdefault("behaviorHints", {})
        if not isinstance(hints, dict):
            hints = {}
            stream["behaviorHints"] = hints
        hints["dowflowScore"] = round(score, 1)
        hints["dowflowRank"] = rank
        hints["dowflowEnginePriority"] = int(
            priorities.get(_engine_id(stream), 50)
        )
        hints["dowflowReliability"] = round(
            float(
                reliabilities.get(
                    f"{_engine_id(stream)}|{dedup_key(stream)}",
                    reliabilities.get(_engine_id(stream), 0.5),
                )
            ),
            3,
        )
        result.append(stream)
    return result
