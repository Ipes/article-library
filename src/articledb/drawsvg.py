"""Draws an SVG (chart, diagram) as a PNG at twice its size: SVG on stdin, PNG on stdout.

webpages.py runs this file as a process of its own, because an SVG can be made to draw for hours or to
fill the memory (shapes that repeat each other, pictures inside), and that can't be seen beforehand or
stopped from within. The process can: it has a time limit, and on Linux a memory limit too."""

import math
import os
import resource
import sys

MAX_MEMORY = 1_500_000_000
MAX_CPU_SECONDS = 20


def main() -> None:
    max_pixels, max_bytes = int(sys.argv[1]), int(sys.argv[2])
    for what, limit in ((resource.RLIMIT_CPU, MAX_CPU_SECONDS), (resource.RLIMIT_AS, MAX_MEMORY)):
        try:
            resource.setrlimit(what, (limit, limit))
        except (ValueError, OSError):
            pass  # macOS has no memory limit per process
    # MuPDF writes its warnings to stdout, from C: before the picture, and without end if a drawing is made to.
    # The picture goes out through a copy of stdout, and everything else written there is thrown away.
    out = os.fdopen(os.dup(1), "wb")
    nowhere = os.open(os.devnull, os.O_WRONLY)
    os.dup2(nowhere, 1)
    os.close(nowhere)
    # PyMuPDF also loads its layout models if it can find them: a dozen threads and a lot of address space,
    # which counts for the limit above. Drawing doesn't need them.
    sys.modules["pymupdf.layout"] = sys.modules["pymupdf4llm"] = None
    import pymupdf

    with pymupdf.open(stream=sys.stdin.buffer.read(), filetype="svg") as svg:
        page = svg[0]
        if not 0 < math.ceil(page.rect.width * 2) * math.ceil(page.rect.height * 2) <= max_pixels:
            sys.exit(1)
        png = page.get_pixmap(dpi=144, alpha=False).tobytes("png")
        if len(png) > max_bytes:
            sys.exit(1)
        with out:
            out.write(png)


if __name__ == "__main__":
    main()
