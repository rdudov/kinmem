"""Text hygiene shared by the writer, L1 compression and the host."""

import re


MEMORY_START = "--- BEGIN MEMORY MATERIAL ---"
MEMORY_END = "--- END MEMORY MATERIAL ---"
FILE_START = "[FILE CONTENT "
PERSISTED_FILE_BLOCK = re.compile(
    re.escape(FILE_START) + r"([^\]\n]+)\]\n(.*?)\n\[END FILE \1\]", re.S,
)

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
