"""Build one lossless, three-page LinkedIn document from disposable UI captures."""

import sys
from pathlib import Path

from reportlab.lib.utils import ImageReader
from reportlab.pdfgen.canvas import Canvas


def build(directory: Path, tag: str) -> None:
    document = Canvas(str(directory / "BumbleCD.pdf"), pageCompression=1, invariant=1)
    document.setTitle(f"BumbleCD {tag}")
    document.setAuthor("BumbleCD")
    for index in (1, 2, 3):
        image = ImageReader(str(directory / f"{index}.png"))
        width, height = image.getSize()
        if width < 2880 or height < 1800:
            raise ValueError("Expected full-size 2x Playwright screenshots")
        # Match each page to the full capture. Never crop or downsample the UI.
        size = (width * 0.375, height * 0.375)
        document.setPageSize(size)
        document.drawImage(image, 0, 0, *size)
        document.showPage()
    document.save()


if __name__ == "__main__":
    build(Path(sys.argv[1]), sys.argv[2])
