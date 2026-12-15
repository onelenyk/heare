import re
import unicodedata
from typing import AsyncIterator

# Markdown a model writes out of habit, read aloud as «зірочка зірочка»
# or, on a Cyrillic voice, not at all: bold and code marks anywhere,
# headings and list markers at the start of a line.
_MARKUP = re.compile(r"\*\*|__|`+|^\s{0,3}#{1,6}\s+|^\s*(?:[-*•]|\d+[.)])\s+", re.M)
# Symbols that are words when read: kept.
_SPOKEN_SYMBOLS = frozenset("№°©®℃€$")


def speakable(text: str) -> str:
    """What of a sentence can be said: markup and pictographs removed.

    The transcript keeps the model's text as written; only what reaches
    the synthesiser is cleaned. An emoji is not a word — edge-tts either
    spells its name or goes silent on it — so everything drawn rather
    than written (emoji, dingbats, arrows, and the joiners and variation
    selectors that build them) is dropped. Returns "" when nothing is
    left to say, and the caller skips the sentence.
    """
    text = _MARKUP.sub("", text)
    text = "".join(
        ch
        for ch in text
        if ch in _SPOKEN_SYMBOLS
        or not (
            (unicodedata.category(ch) == "So" and ord(ch) >= 0x2190)
            or ch in "\u200d\ufe0f"
            or 0x1F3FB <= ord(ch) <= 0x1F3FF
        )
    )
    return re.sub(r"[ \t]+", " ", text).strip()


async def sentences(
    deltas: AsyncIterator[str],
    *,
    min_chars: int = 3,
    max_buffer: int = 400,
    first_clause_chars: int = 28,
    first_max_chars: int = 90,
) -> AsyncIterator[str]:
    """Groups streamed text deltas into whole sentences for TTS.

    A sentence ends at [.!?…] (one or more, e.g. "?!") when followed by
    whitespace or end of stream — so decimals like "3.14" and
    abbreviations glued to the next char do not split. Newlines flush the
    buffer. If the buffer exceeds max_buffer without a sentence end, flush
    at the last whitespace. Whatever remains at end of stream is flushed.
    Yielded strings are stripped; empty/whitespace-only pieces and pieces
    shorter than min_chars are merged into the next piece instead of
    being yielded alone (a lone "Ok." shorter than min_chars is still
    yielded at end of stream).

    The first piece starts earlier than a full sentence: a clause boundary
    (comma, semicolon, colon, dash) after first_clause_chars, or a space
    flush past first_max_chars, lets synthesis begin while the rest is
    still streaming. Later pieces follow whole sentences.
    """
    buffer: str = ""
    pending: str = ""
    first: bool = True

    async for delta in deltas:
        buffer += delta

        # Process buffer for complete units
        while buffer:
            # Priority 1: Check for newlines (always flush)
            nl_idx: int = buffer.find("\n")
            if nl_idx >= 0:
                part: str = buffer[:nl_idx]
                buffer = buffer[nl_idx + 1:]

                # Flush accumulated pending + this part
                if part.strip():
                    pending += part
                if pending.strip():
                    yield pending.strip()
                    pending = ""
                    first = False
                continue

            # Priority 2: Find sentence boundary
            sent_boundary: int = _find_sentence_boundary(buffer)
            if first:
                clause_boundary: int = _find_clause_boundary(buffer, first_clause_chars)
                if clause_boundary >= 0 and (sent_boundary < 0 or clause_boundary < sent_boundary):
                    part = buffer[:clause_boundary]
                    buffer = buffer[clause_boundary:]
                    if part.strip():
                        pending += part
                    if pending.strip():
                        yield pending.strip()
                        pending = ""
                        first = False
                    continue
            if sent_boundary >= 0:
                sent: str = buffer[:sent_boundary]
                buffer = buffer[sent_boundary:]

                if sent:
                    pending += sent
                    stripped = pending.strip()
                    if len(stripped) >= min_chars:
                        yield stripped
                        pending = ""
                        first = False
                continue

            # Priority 3: Check buffer overflow
            limit: int = first_max_chars if first else max_buffer
            if len(buffer) > limit:
                last_space: int = buffer.rfind(" ")
                if last_space > 0:
                    part = buffer[:last_space]
                    buffer = buffer[last_space + 1:]

                    if part:
                        pending += part
                        stripped = pending.strip()
                        if len(stripped) >= min_chars:
                            yield stripped
                            pending = ""
                            first = False
                    continue
                if len(buffer) > max_buffer:
                    # Buffer is very long with no spaces; force flush
                    pending += buffer
                    buffer = ""
                    stripped = pending.strip()
                    if len(stripped) >= min_chars:
                        yield stripped
                        pending = ""
                    first = False
                    break

            # Can't make more progress right now
            break

    # End of stream: flush everything
    if buffer:
        pending += buffer

    if pending.strip():
        yield pending.strip()


def _find_clause_boundary(text: str, min_chars: int) -> int:
    """Return index after the first clause mark with enough words before it.

    A clause ends at , ; : — – when followed by whitespace; the whitespace
    must already be in the buffer so "0,05" split across deltas never breaks.
    The piece before it must already be at least *min_chars* long so a short
    "Так," or "Ну," is not spoken as its own sentence.
    """
    for i, ch in enumerate(text):
        if ch not in ",;:—–":
            continue
        j: int = i + 1
        while j < len(text) and text[j] in ",;:—–":
            j += 1
        if j < len(text) and text[j].isspace():
            if i + 1 >= min_chars:
                return j
    return -1


def _find_sentence_boundary(text: str) -> int:
    """Return index after sentence-ending punctuation, or -1 if none found.

    A boundary exists when [.!?…] (one or more) is followed by whitespace
    or end of string.
    """
    for i in range(len(text)):
        if text[i] in ".!?…":
            j: int = i + 1
            while j < len(text) and text[j] in ".!?…":
                j += 1
            if j >= len(text) or text[j].isspace():
                return j
    return -1
