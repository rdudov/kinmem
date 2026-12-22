"""`full`: the whole history up to the question in the prompt (upper bound / cost reference)."""

from bench.systems import MemoryBlock, System, message_line


class Full(System):
    id = "full"
    uses_window = False

    async def recall(self, question, asked_at):
        text = "(full history) The complete history of our conversation:\n" + "\n".join(map(message_line, self.messages))
        return MemoryBlock(text, [m.id for m in self.messages])


def build(system_id, ctx):
    return Full(ctx)
