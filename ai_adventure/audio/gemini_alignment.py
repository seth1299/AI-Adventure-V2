"""Find local playback boundaries in a single Gemini narration recording."""

from array import array
from dataclasses import dataclass
from difflib import SequenceMatcher
from io import BytesIO
import re
import sys
import wave

from ai_adventure.audio.pronunciation import strip_phoneme_overrides
from ai_adventure.audio.ssmd import strip_ssmd_markup_for_plain_tts
from ai_adventure.text_sanitization import sanitize_english_text


def prepare_gemini_speech(text: str, *, normalization=None) -> str:
    return strip_ssmd_markup_for_plain_tts(sanitize_english_text(
        strip_phoneme_overrides(text), normalization=normalization,
    ))


@dataclass(frozen=True)
class RecognizedWord:
    text: str
    start: float
    end: float


def _recognize_words(pcm: bytes, rate: int) -> list[RecognizedWord]:
    from pocketsphinx import Decoder

    if rate == 24_000:
        # Gemini's 24 kHz PCM to the acoustic model's 16 kHz. Average the
        # interpolated samples before dropping every third source sample.
        samples = array("h")
        samples.frombytes(pcm)
        if sys.byteorder != "little":
            samples.byteswap()
        resampled = array("h")
        for first, second, third in zip(samples[::3], samples[1::3], samples[2::3]):
            resampled.extend(((3 * first + second) // 4, (second + 3 * third) // 4))
        pcm = resampled.tobytes()
    elif rate != 16_000:
        raise ValueError("Unsupported sample rate for local timing.")
    elif sys.byteorder != "little":
        samples = array("h")
        samples.frombytes(pcm)
        samples.byteswap()
        pcm = samples.tobytes()

    decoder = Decoder(samprate=16_000, frate=100, loglevel="ERROR")
    decoder.start_utt()
    decoder.process_raw(pcm, full_utt=True)
    decoder.end_utt()
    return [
        RecognizedWord(re.sub(r"\(\d+\)$", "", segment.word).casefold(),
                       segment.start_frame / 100, (segment.end_frame + 1) / 100)
        for segment in decoder.seg() or []
        if not segment.word.startswith(("<", "[", "+"))
    ]


def _passage_boundaries(passages: list[str], words: list[RecognizedWord], duration: float) -> list[float]:
    expected = []
    joins = []
    for passage in passages:
        tokens = re.findall(r"[a-z0-9]+(?:'[a-z]+)*", passage.casefold())
        if not tokens:
            raise ValueError("Passage has no alignable words.")
        if expected:
            joins.append(len(expected))
        expected.extend(tokens)

    matcher = SequenceMatcher(None, expected, [word.text for word in words], autojunk=False)
    matches = {
        source + offset: target + offset
        for source, target, size in matcher.get_matching_blocks()
        for offset in range(size)
    }
    if matcher.ratio() < 0.72:
        raise ValueError("The spoken words could not be matched to the script.")

    boundaries = [0.0]
    edges = [0, *joins, len(expected)]
    for left, join, right in zip(edges, edges[1:], edges[2:]):
        # Require matching adjacent words on both sides, rather than guessing
        # timing from character counts or just looking for a pause.
        nearby = range(max(left, join - 2), min(right, join + 2))
        indices = [matches.get(index, -1) for index in nearby]
        if indices[0] < 0 or indices != list(range(indices[0], indices[0] + len(indices))):
            raise ValueError("The audio boundary between passages is uncertain.")
        previous = words[matches[join - 1]]
        following = words[matches[join]]
        if not boundaries[-1] < previous.end <= following.start < duration:
            raise ValueError("The audio boundary is out of order.")
        boundaries.append(following.start)
    return [*boundaries, duration]


def split_gemini_recording(wav_bytes: bytes, passages: list[str]) -> list[bytes]:
    """Slice the original WAV on verified boundaries without resynthesizing it."""
    if len(passages) == 1:
        return [wav_bytes]
    with wave.open(BytesIO(wav_bytes), "rb") as wav:
        params = wav.getparams()
        if params.nchannels != 1 or params.sampwidth != 2:
            raise ValueError("Local timing requires mono 16-bit PCM.")
        pcm = wav.readframes(params.nframes)
    frame_count = len(pcm) // params.sampwidth
    words = _recognize_words(pcm, params.framerate)
    offsets = _passage_boundaries(passages, words, frame_count / params.framerate)
    frames = [round(offset * params.framerate) for offset in offsets]
    parts = []
    for start, end in zip(frames, frames[1:]):
        output = BytesIO()
        with wave.open(output, "wb") as wav:
            wav.setnchannels(params.nchannels)
            wav.setsampwidth(params.sampwidth)
            wav.setframerate(params.framerate)
            wav.writeframes(pcm[start * params.sampwidth:end * params.sampwidth])
        parts.append(output.getvalue())
    return parts
