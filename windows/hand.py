"""The hand on the cable, for try_phone.sh: does what test_phone.py asks for, and
shows what is going on in the virtual Windows.

test_phone.py writes for example "plug phone" to ask.txt in the shared folder, and
waits for answer.txt.
"""

import socket
import subprocess
import sys
import time
from pathlib import Path

from show_pictures import show

SHARED, PORT, MINUTES = Path(sys.argv[1]), int(sys.argv[2]), int(sys.argv[3])
PLUG = {
    "phone": ["device_add usb-mtp,id=phone,rootdir=/phone,desc=Pixel,bus=xhci.0"],
    # A card reader: its medium can be taken out, as Windows says
    "card": ["drive_add 0 if=none,id=card,file=/images/card.img,format=raw",
             "device_add usb-storage,id=cardreader,drive=card,removable=on,bus=xhci.0"],
    "disk": ["drive_add 0 if=none,id=disk,file=/images/disk.img,format=raw",
             "device_add usb-storage,id=enclosure,drive=disk,removable=off,bus=xhci.0"],
}
UNPLUG = {"phone": "device_del phone", "card": "device_del cardreader",
          "disk": "device_del enclosure"}


def qemu(command: str) -> str:
    """Say something to QEMU's monitor."""
    with socket.create_connection(("127.0.0.1", PORT), timeout=20) as s:
        def until_prompt() -> str:
            text = b""
            while b"(qemu) " not in text:
                piece = s.recv(4096)
                if not piece:
                    break
                text += piece
            return text.decode("utf-8", "replace")
        until_prompt()
        s.sendall(command.encode() + b"\n")
        return until_prompt().replace("(qemu) ", "").strip()


def picture(name: str) -> None:
    """The screen of the virtual Windows."""
    try:
        qemu("screendump /shared/screen.ppm")
        time.sleep(1)
        target = SHARED / f"{name}.jpg"
        subprocess.run(["convert", SHARED / "screen.ppm", "-resize", "1100x1100>",
                        "-quality", "60", target], check=True)
        show(target)
    except (OSError, subprocess.SubprocessError) as e:
        print("no picture:", e, flush=True)


def show_new(path: Path, shown: dict) -> None:
    if path.exists():
        text = path.read_bytes().decode("utf-8", "replace")
        new = text[shown.get(path, 0):]
        if new.strip():
            print(new.rstrip(), flush=True)
        shown[path] = len(text)


def main() -> int:
    start, shown, last_picture = time.time(), {}, time.time()
    while time.time() - start < 60 * MINUTES:
        time.sleep(.2)
        for name in ("progress.txt", "test.log"):
            show_new(SHARED / name, shown)
        ask = SHARED / "ask.txt"
        if ask.exists():
            time.sleep(.1)
            what, _, thing = ask.read_text().strip().partition(" ")
            ask.unlink()
            if what == "picture":
                picture(thing)
                answers = ["ok"]
            else:
                answers = [qemu(c) for c in
                           (PLUG[thing] if what == "plug" else [UNPLUG[thing]])]
            print(f"[{time.time() - start:.0f} s] {what} {thing}: {answers}", flush=True)
            (SHARED / "answer.tmp").write_text(" | ".join(answers))
            (SHARED / "answer.tmp").rename(SHARED / "answer.txt")
        if (SHARED / "finished.txt").exists():
            time.sleep(1)
            show_new(SHARED / "test.log", shown)
            return int((SHARED / "finished.txt").read_text().strip() or 1)
        if not shown and time.time() - last_picture > 240:      # still installing
            last_picture = time.time()
            print(f"[{time.time() - start:.0f} s]", subprocess.run(
                ["docker", "logs", "--tail", "3", "windows"], capture_output=True,
                text=True).stdout.strip(), flush=True)
            picture(f"installing-{int(time.time() - start)}")
    picture("too-late")
    print("This takes too long.")
    return 1


if __name__ == "__main__":
    sys.exit(main())
