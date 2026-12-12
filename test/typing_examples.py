"""Static caller examples. Checked by ty, not executed as tests."""

import io
import socket
from collections.abc import Callable

import safer


def contracts(destination: socket.socket, enabled: bool) -> None:
    safer.writer(None, enabled=False).flush()
    with safer.writer('binary', True) as output:
        output.write(b'bytes')
        output.safer_failed = True
    with safer.writer('binary', True, enabled=enabled) as output:
        output.write(b'bytes')
    with safer.closer('native', enabled=False) as native_text:
        native_text.write('text')
    buffers: list[bytes] = []
    with safer.closer(buffers.append, True) as buffered:
        buffered.write(b'bytes')
    passthrough: Callable[[bytes], None] = safer.closer(buffers.append, enabled=False)
    passthrough(b'bytes')
    with safer.open('text', 'w+', temp_file=True) as text:
        count: int = text.write('text')
        text.seek(0)
        text_value: str = text.read()
        assert count == len(text_value)
        text.safer_failed = True
    with safer.open('binary', 'wb') as binary:
        binary.write(b'bytes')
    with safer.open('binary', 'rb') as reader:
        assert 'b' in reader.mode
        lines: list[bytes] = list(reader)
        assert lines == [b'bytes']
    with safer.writer(io.BytesIO()) as binary:
        binary.write(b'bytes')
    values: list[str] = []
    with safer.writer(values.append) as text:
        text.write('text')
    with safer.writer(destination) as buffered_socket:
        buffered_socket.send(b'bytes')
        buffered_socket.safer_failed = True
    callback = values.append
    native: Callable[[str], None] = safer.writer(callback, enabled=False)
    native('text')
