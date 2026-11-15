"""Turn a pasted script into narratable sections and engine-sized chunks."""
import hashlib
import re

_HEADING = re.compile(r"^\s{0,3}#{1,6}\s+(.*)$")
_BRACKETS = re.compile(r"\[[^\]\n]*\]")  # [B-ROLL: ...], [pause], editor notes
_SENTENCE_END = re.compile(r"(?<=[.!?…])[\"')\]]*\s+")
_MARKDOWN = re.compile(r"[*_`]+")


def clean(text: str) -> str:
    text = _BRACKETS.sub(" ", text)
    text = _MARKDOWN.sub("", text)
    return re.sub(r"\s+", " ", text).strip()


def split_sections(script: str) -> list[dict]:
    """One section per paragraph. Markdown headings are labels, not spoken.

    Text in [square brackets] is treated as a production note and skipped.
    """
    sections: list[dict] = []
    heading = ""
    new_heading = False
    seen: dict[str, int] = {}

    for block in re.split(r"\n\s*\n", script.replace("\r\n", "\n")):
        spoken: list[str] = []
        for line in block.split("\n"):
            m = _HEADING.match(line)
            if m:
                heading, new_heading = clean(m.group(1)), True
            else:
                spoken.append(line)
        text = clean(" ".join(spoken))
        if not text:
            continue
        digest = hashlib.sha1(text.encode("utf-8")).hexdigest()[:12]
        n = seen.get(digest, 0)
        seen[digest] = n + 1
        sections.append(
            {
                "id": digest if n == 0 else f"{digest}-{n}",
                "heading": heading,
                "starts_heading": new_heading,
                "text": text,
            }
        )
        new_heading = False
    return sections


def split_sentences(text: str) -> list[str]:
    return [s.strip() for s in _SENTENCE_END.split(text) if s.strip()]


def _split_long(sentence: str, max_chars: int) -> list[str]:
    """Break an over-long sentence at commas, then at spaces."""
    if len(sentence) <= max_chars:
        return [sentence]
    parts: list[str] = []
    current = ""
    for piece in re.split(r"(?<=[,;:—])\s+", sentence):
        while len(piece) > max_chars:
            cut = piece.rfind(" ", 0, max_chars)
            cut = cut if cut > 0 else max_chars
            if current:
                parts.append(current)
                current = ""
            parts.append(piece[:cut].strip())
            piece = piece[cut:].strip()
        if current and len(current) + 1 + len(piece) > max_chars:
            parts.append(current)
            current = piece
        else:
            current = f"{current} {piece}".strip()
    if current:
        parts.append(current)
    return parts


def chunk_text(text: str, max_chars: int) -> list[str]:
    """Group whole sentences into chunks no longer than max_chars."""
    chunks: list[str] = []
    current = ""
    for sentence in split_sentences(text):
        for piece in _split_long(sentence, max_chars):
            if current and len(current) + 1 + len(piece) > max_chars:
                chunks.append(current)
                current = piece
            else:
                current = f"{current} {piece}".strip()
    if current:
        chunks.append(current)
    return chunks
