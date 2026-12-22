"""`window`: no memory, only the last N messages (no compression, no search).
`no_memory`: neither memory nor window: what the answer model knows about the
novel's Pierre by itself (control for a famous source)."""

from bench.systems import MemoryBlock, System


class Window(System):
    id = "window"

    async def ingest(self, message):
        pass

    async def recall(self, question, asked_at):
        return MemoryBlock("")


class NoMemory(Window):
    id = "no_memory"
    uses_window = False


def build(system_id, ctx):
    return NoMemory(ctx) if system_id == "no_memory" else Window(ctx)
