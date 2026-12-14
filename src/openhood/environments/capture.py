"""Bounded capture of process output: the first and last bytes are kept, the middle is dropped.

A command like `yes` prints gigabytes; holding all of it would exhaust memory. The kept head and
tail are cut at line boundaries and the text says how many bytes were dropped in between.
"""

HEAD_BYTES = 200_000
TAIL_BYTES = 200_000


class HeadTail:
    def __init__(self, head: int = HEAD_BYTES, tail: int = TAIL_BYTES) -> None:
        self._head_cap = head
        self._tail_cap = tail
        self._head = bytearray()
        self._tail = bytearray()
        self.total = 0

    def write(self, chunk: bytes) -> None:
        self.total += len(chunk)
        room = self._head_cap - len(self._head)
        if room > 0:
            self._head += chunk[:room]
            chunk = chunk[room:]
        if chunk:
            self._tail += chunk
            if len(self._tail) > 2 * self._tail_cap:  # trim in batches, not per chunk
                del self._tail[: len(self._tail) - self._tail_cap]

    def parts(self) -> tuple[bytes, bytes, int]:
        """(head, tail, dropped bytes); the cut points sit on line boundaries."""
        head = bytes(self._head)
        tail = bytes(self._tail[-self._tail_cap :]) if self._tail_cap else b""
        if self.total == len(head) + len(tail):
            return head, tail, 0
        cut = head.rfind(b"\n")
        if cut != -1:
            head = head[: cut + 1]
        cut = tail.find(b"\n")
        if cut != -1:
            tail = tail[cut + 1 :]
        return head, tail, self.total - len(head) - len(tail)

    def text(self) -> str:
        head, tail, dropped = self.parts()
        decoded = head.decode("utf-8", errors="replace")
        if dropped:
            note = f"\n[harness: {dropped:,} bytes of output were dropped here]\n"
            decoded += note + tail.decode("utf-8", errors="replace")
        else:
            decoded += tail.decode("utf-8", errors="replace")
        # Windows programs end lines with \r\n; the model should not get a stray \r on each line.
        return decoded.replace("\r\n", "\n")
