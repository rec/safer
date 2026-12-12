# 🧿: `safer`: A safer writer for files and streams 🧿

See the [README](https://github.com/rec/safer#readme) for maintained examples,
publication guarantees, recovery behavior, and filesystem limitations.

## Editing buffered output

For portable writes use `write`, `writelines` and `flush`. Flushing only
affects staging. Use disk update mode for reading back your edits.
Memory buffers allow extra reads even in write mode. Memory positions
count characters or bytes. For disk text use only zero or a position
returned by `tell()` with `seek()`. Truncate within the current contents
for consistent results. Only disk files extend when truncated past EOF.

Memory append edits the suffix and snapshots the target at close.
Disk append snapshots at open and always writes at the end. Use binary
mode for exact byte offsets. Avoid `detach()`, lower layers, descriptors
and scratch names. They can bypass buffering or invalidate cleanup.

::: safer
    options:
      members: [writer, open, closer, dump, printer]

## About this project

* [ Source code ]( https://github.com/rec/safer )
* [ More by this author ]( https://github.com/rec )
* [ Sponsors ]( https://github.com/sponsors/rec )
