"""Text hygiene shared by the writer, L1 compression and the host."""

import json
import re


def _unique_fields(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("ambiguous JSON fields")
    return result


def parse_write_reply(text: str) -> dict:
    """Require one complete JSON object, optionally wrapped in a single code fence."""
    text = (text or "").strip()
    if text.startswith("```"):
        fence = re.fullmatch(r"```(?:json)?[ \t]*\r?\n(.*?)\r?\n[ \t]*```", text, re.S | re.I)
        if not fence:
            raise ValueError("invalid JSON fence")
        result = json.loads(fence[1], object_pairs_hook=_unique_fields)
    else:
        result = json.loads(text)
    if not isinstance(result, dict):
        raise ValueError("expected a JSON object")
    return result


MEMORY_START = "--- BEGIN MEMORY MATERIAL ---"
MEMORY_END = "--- END MEMORY MATERIAL ---"
FILE_START = "[FILE CONTENT "
PERSISTED_FILE_BLOCK = re.compile(
    re.escape(FILE_START) + r"([^\]\n]+)\]\n(.*?)\n\[END FILE \1\]", re.S,
)

def authored_text(content: str) -> tuple[str, bool]:
    """The text a person wrote in a stored message, without persisted file blocks.

    Each closed file block becomes an `[attachment omitted]` marker (a message of markers only
    becomes empty); the text is cut at an unclosed block. Returns the text and whether a block
    was unclosed.
    """
    content = content or ""
    text = PERSISTED_FILE_BLOCK.sub("\n[attachment omitted]\n", content)
    # Omission markers alone are not something the person wrote.
    if text != content and not PERSISTED_FILE_BLOCK.sub("", content).strip():
        text = ""
    text, unclosed_file, _ = text.partition(FILE_START)
    return text.strip(), bool(unclosed_file)


EMBEDDED_IMAGE_DATA_PATTERN = re.compile(
    r"data:image/([a-zA-Z0-9.+-]+);base64,([a-zA-Z0-9+/=\r\n]+)",
    flags=re.IGNORECASE,
)


def redact_embedded_image_data(content: str) -> tuple[str, int]:
    """Remove inline image bytes from text that may be sent to an LLM."""
    if not isinstance(content, str) or not content:
        return content, 0

    redacted_count = 0

    def redact(match: re.Match) -> str:
        nonlocal redacted_count
        redacted_count += 1
        return (
            f"data:image/{match.group(1)};base64,"
            "[inline image data removed]"
        )

    return EMBEDDED_IMAGE_DATA_PATTERN.sub(redact, content), redacted_count


def embedded_image_notice(embedded_image_count: int) -> str:
    """Tell the model that inline images were intentionally not exposed as text."""
    return (
        f"[Inline images: {embedded_image_count}. Binary data removed. Do not infer the contents. "
        "Request the original document or images if necessary.]\n"
    )
