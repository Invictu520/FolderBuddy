"""The hand on the cable, for try_phone.sh: does what test_phone.py asks for, and
shows what is going on in the virtual Windows.

    python3 windows/virtual/hand.py FOLDER install     until Windows is ready
    python3 windows/virtual/hand.py FOLDER test        until the tests are done

test_phone.py writes for example "plug phone." to ask-1.txt in the shared folder, and
waits for answer-1.txt.
"""

import socket
import subprocess
import sys
import time
from pathlib import Path

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from show_pictures import show  # noqa: E402

WORK, TASK = Path(sys.argv[1]), sys.argv[2]
MINUTES = {"install": 60, "test": 40}[TASK]
SHARED, MONITOR = WORK / "shared", WORK / "images" / "monitor.sock"
PLUG = {
    "phone": ["device_add usb-mtp,id=phone,rootdir=/phone,desc=Pixel,bus=cables.0"],
    # A card reader: its medium can be taken out, as Windows says
    "card": ["drive_add 0 if=none,id=card,file=/images/card.img,format=raw",
             "device_add usb-storage,id=cardreader,drive=card,removable=on,bus=cables.0"],
    "disk": ["drive_add 0 if=none,id=disk,file=/images/disk.img,format=raw",
             "device_add usb-storage,id=enclosure,drive=disk,removable=off,bus=cables.0"],
}
UNPLUG = {"phone": "device_del phone", "card": "device_del cardreader",
          "disk": "device_del enclosure"}


def qemu(command: str) -> str:
    """Say something to QEMU's monitor."""
    if not MONITOR.exists():
        return "no monitor yet"
    # It belongs to the container.
    subprocess.run(["docker", "exec", "windows", "chmod", "666", "/images/monitor.sock"],
                   check=False)
    with socket.socket(socket.AF_UNIX) as s:
        s.settimeout(20)
        s.connect(str(MONITOR))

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
        # The monitor repeats every letter, with movements of the cursor in between.
        lines = until_prompt().splitlines()[1:-1]
        return "\n".join(line.strip() for line in lines)


def picture(name: str) -> None:
    """The screen of the virtual Windows."""
    try:
        print(qemu("screendump /shared/screen.ppm"), end="", flush=True)
        time.sleep(1)
        image = Image.open(SHARED / "screen.ppm")
        image.thumbnail((1100, 1100))
        image.save(SHARED / f"{name}.jpg", quality=60)
        show(SHARED / f"{name}.jpg")
    except OSError as e:
        print("no picture:", e, flush=True)


def read(path: Path) -> list[str]:
    return path.read_text("utf-8", "replace").splitlines() if path.exists() else []


def show_new(path: Path, shown: dict) -> None:
    if path.exists():
        text = path.read_bytes().decode("utf-8", "replace")
        new = text[shown.get(path, 0):]
        if new.strip():
            print(new.rstrip(), flush=True)
        shown[path] = len(text)


def container() -> str:
    """The last lines that the container has to say, and whether it's alive."""
    said = subprocess.run(["docker", "logs", "--tail", "4", "windows"],
                          capture_output=True, text=True)
    state = subprocess.run(["docker", "inspect", "-f", "{{.State.Status}}", "windows"],
                           capture_output=True, text=True).stdout.strip()
    return f"{state}: {(said.stdout + said.stderr).strip()}"


def main() -> int:
    start, shown, last_look, number = time.time(), {}, time.time(), 1
    while time.time() - start < 60 * MINUTES:
        time.sleep(.2)
        now = f"[{time.time() - start:.0f} s]"
        show_new(SHARED / ("progress.txt" if TASK == "install" else "test.log"), shown)
        if TASK == "install":
            if any("Python is ready" in line for line in read(SHARED / "progress.txt")):
                return 0
            if time.time() - last_look > 120:
                last_look = time.time()
                about = container()
                print(now, about, flush=True)
                if not about.startswith("running"):
                    return 1
                if MONITOR.exists():
                    picture(f"installing-{int(time.time() - start)}")
            continue
        question = " ".join(read(SHARED / f"ask-{number}.txt"))
        if question.endswith("."):
            what, _, thing = question[:-1].partition(" ")
            if what == "picture":
                picture(thing)
                answers = ["ok"]
            else:
                answers = [qemu(c) for c in
                           (PLUG[thing] if what == "plug" else [UNPLUG[thing]])]
            print(f"{now} {what} {thing}: {answers}", flush=True)
            answer = SHARED / f"answer-{number}.tmp"
            answer.write_text(" | ".join(answers))
            answer.rename(answer.with_suffix(".txt"))
            number += 1
        if (SHARED / "finished.txt").exists():
            time.sleep(1)
            show_new(SHARED / "test.log", shown)
            return int((SHARED / "finished.txt").read_text().strip() or 1)
    picture("too-late")
    print(container())
    print("This takes too long.")
    return 1


if __name__ == "__main__":
    sys.exit(main())
