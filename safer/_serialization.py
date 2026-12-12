"""Text serializer selection and incremental binary output."""

import codecs
import importlib
import typing as t


class _DumperModule(t.Protocol):
    safe_dump: t.Callable[..., object]
    dump: t.Callable[..., object]


class EncodedWriter:
    def __init__(self, stream: t.IO, encoding: str) -> None:
        self.stream = stream
        self.encoder = codecs.getincrementalencoder(encoding)()

    def write(self, value: str) -> int:
        if not isinstance(value, str):
            raise TypeError(
                'safer.dump supports text serializers only: write() requires str'
            )
        t.cast(t.BinaryIO, self.stream).write(self.encoder.encode(value))
        return len(value)

    def finish(self) -> None:
        self.stream.write(self.encoder.encode('', final=True))


def get_dumper(dump: object) -> t.Callable[..., object]:
    if isinstance(dump, str):
        module_name = 'json' if not dump else 'yaml' if dump == 'yml' else dump

        try:
            dump = importlib.import_module(module_name)
        except ModuleNotFoundError as error:
            if '.' not in module_name or error.name != module_name:
                raise
            mod, name = module_name.rsplit('.', maxsplit=1)
            dump = getattr(importlib.import_module(mod), name)

    if callable(dump):
        return dump

    module = t.cast(_DumperModule, dump)
    try:
        return module.safe_dump
    except AttributeError:
        return module.dump
