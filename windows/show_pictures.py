"""Prints pictures into a log, in pieces that a log can take."""
import base64
import sys
from pathlib import Path


def show(path: Path) -> None:
    text = base64.b64encode(path.read_bytes()).decode()
    pieces = [text[i:i + 8000] for i in range(0, len(text), 8000)]
    for i, piece in enumerate(pieces, 1):
        name = path.stem.encode("ascii", "replace").decode().replace(" ", "_")
        print("PICTURE", name, f"{i}/{len(pieces)}", piece, flush=True)


if __name__ == "__main__":
    import io

    from PIL import Image
    for path in sorted(Path(sys.argv[1]).glob("*.png")):
        image = Image.open(path).convert("RGB")
        image.thumbnail((900, 900))
        small = io.BytesIO()
        image.save(small, "JPEG", quality=60)
        path.with_suffix(".jpg").write_bytes(small.getvalue())
        show(path.with_suffix(".jpg"))
