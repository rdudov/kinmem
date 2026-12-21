"""Transient source receipts for exact spans of the submitted memory block.

Offsets address Python text characters. A compactor citation records attribution
by the model, not verification that its paraphrase is true. No message is logged.
"""
import hashlib
import re


def db_source_ids(sources):
    return sorted({int(match[1]) for source in sources
                   if isinstance(source, str)
                   and (match := re.fullmatch(r"db:([1-9][0-9]*)", source))})


def source_span(text, start, end, source_ids, kind, unresolved_count=0):
    return dict(start=start, end=end,
                sha256=hashlib.sha256(text[start:end].encode()).hexdigest(),
                source_ids=sorted(set(source_ids)), kind=kind,
                unresolved_count=unresolved_count)


def compact_spans(text, admitted_ids, offset=0, limit=None):
    """Only formal db:id markers in the *retained* output count as citations."""
    spans = []
    start = 0
    retained = text[:limit]
    for line in text.splitlines(keepends=True):
        end = min(start + len(line.rstrip("\r\n")), len(retained))
        if start >= end:
            break
        if retained[start:end].strip():
            cited = {int(match[1]) for match in re.finditer(r"\bdb:([1-9][0-9]*)\b", line)
                     if start + match.end() <= end}
            known = cited & set(admitted_ids)
            span = source_span(retained, start, end, known,
                               "compact_citation" if known else "unattributed",
                               len(cited - set(admitted_ids)))
            span.update(start=start + offset, end=end + offset)
            spans.append(span)
        start += len(line)
    return spans


def memory_diagnostics(text, spans=()):
    """Validate producer receipts against the exact block at each handoff."""
    retained = [dict(span) for span in spans
                if 0 <= span["start"] < span["end"] <= len(text)
                and hashlib.sha256(text[span["start"]:span["end"]].encode()).hexdigest()
                == span["sha256"]]
    if text and not retained:
        retained = [source_span(text, 0, len(text), [], "unattributed")]
    return dict(memory_context_sha256=hashlib.sha256(text.encode()).hexdigest(),
                memory_source_ids=sorted({value for span in retained for value in span["source_ids"]}),
                memory_provenance=retained)
