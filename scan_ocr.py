"""Local PDF rasterization and Tesseract recognition for catalogue searches."""
import os
import shutil
import subprocess
import sys
import threading
from contextlib import closing
from io import BytesIO
from itertools import groupby
from pathlib import Path

from PIL import Image

# PDFium is not thread-safe. Bound CPU and memory use on the shared CRM host.
_gate = threading.Lock()
DATA = Path(sys.prefix) / "cvit-tessdata"


class ScanError(ValueError):
    pass


def executable():
    found = os.getenv("CVIT_TESSERACT") or shutil.which("tesseract")
    if found:
        return found
    for folder in ("ProgramFiles", "LOCALAPPDATA"):
        if os.getenv(folder):
            exe = Path(os.environ[folder]) / "Tesseract-OCR" / "tesseract.exe"
            if exe.is_file():
                return str(exe)
    raise ScanError("Не встановлено Tesseract. Запустіть setup_ocr.py на сервері.")


def recognize(image, lang="ukr+eng", tsv=False):
    buf = BytesIO()
    image.save(buf, format="PNG")
    args = [executable(), "stdin", "stdout", "-l", lang, "--psm", "6"]
    if DATA.is_dir():
        args.extend(["--tessdata-dir", str(DATA)])
    if tsv:
        args.extend(["-c", "tessedit_create_tsv=1"])
    try:
        result = subprocess.run(args, input=buf.getvalue(), capture_output=True, timeout=35,
                                env={**os.environ, "OMP_THREAD_LIMIT": "1"})
    except subprocess.TimeoutExpired as exc:
        raise ScanError("Скан обробляється надто довго. Розділіть PDF на менші документи.") from exc
    except OSError as exc:
        raise ScanError("Не вдалося запустити Tesseract. Перевірте setup_ocr.py.") from exc
    if result.returncode or b"Failed loading language" in result.stderr:
        raise ScanError("Перевірте Tesseract і мови ukr та eng на сервері. Запустіть setup_ocr.py.")
    return result.stdout.decode("utf-8", errors="replace")


def lines(values, threshold):
    hits = [i for i, v in enumerate(values) if v >= threshold]
    centers = []
    for _, group in groupby(enumerate(hits), lambda x: x[1]-x[0]):
        run = [i for _, i in group]
        centers.append(round(sum(run)/len(run)))
    return centers


def grid(img):
    """Locate the nine vertical rules of a printed BAS quotation and full row borders."""
    mask = img.point(lambda v: 255 if v < 175 else 0)
    xs = lines(mask.resize((img.width, 1), Image.Resampling.BOX).tobytes(), 110)
    ys = lines(mask.resize((1, img.height), Image.Resampling.BOX).tobytes(), 170)
    if len(xs) != 9 or xs[3]-xs[2] < img.width*.2 or xs[4]-xs[3] < 30:
        return None
    edge = xs[0]
    ys = [y for y in ys if 10 <= y < img.height-10 and
          (mask.getpixel((edge, y+10)) or mask.getpixel((edge, y-10)))]
    if len(ys) < 2:
        return None
    # A continued row at the foot of a page may have no bottom border.
    bottom = ys[-1]
    if bottom+22 < img.height and mask.getpixel((edge, bottom+22)):
        while bottom < img.height and mask.getpixel((edge, bottom)):
            bottom += 1
        ys.append(bottom)
    return xs, [(a,b) for a,b in zip(ys,ys[1:]) if 12 < b-a < 380]


def column(img, rows, left, right, lang, headings=False):
    # Space cells apart so word coordinates can be assigned to their original rows.
    step = max(180, max(b-a for a,b in rows)+28)
    canvas = Image.new("L", (right-left+36, len(rows)*step), 255)
    for i, (a,b) in enumerate(rows):
        if headings and b-a > 55:
            continue
        canvas.paste(img.crop((left+4, a+3, right-3, b-3)), (18, i*step+16))
    words = [[] for _ in rows]
    for line in recognize(canvas, lang, True).splitlines():
        cells = line.split("\t", 11)
        if len(cells) == 12 and cells[0] == "5":
            index = int(cells[7]) // step
            if index < len(rows):
                words[index].append(cells[11])
    return [" ".join(group).strip() for group in words]


def table(img, xs, rows):
    if not rows:
        return []
    names = column(img, rows, xs[2], xs[3], "ukr+eng")
    quantities = column(img, rows, xs[3], xs[4], "eng")
    headings = column(img, rows, xs[0], xs[2]+200, "ukr", True)
    return list(zip(names, quantities, headings))


def read_pages(data, indices):
    if len(indices) > 8:
        raise ScanError("За один раз можна розпізнати до 8 сканованих сторінок.")
    try:
        import pypdfium2 as pdfium
    except ImportError as exc:
        raise ScanError("Для сканів запустіть setup_ocr.py на сервері.") from exc
    if not _gate.acquire(timeout=2):
        raise ScanError("Інший скан ще обробляється. Повторіть за хвилину.")
    try:
        result = {}
        with closing(pdfium.PdfDocument(data)) as doc:
            for i in indices:
                with closing(doc[i]) as page:
                    scale = 3368 / max(page.get_size())
                    with closing(page.render(scale=scale)) as bitmap:
                        img = bitmap.to_pil().convert("L")
                if img.getextrema()[0] > 245:
                    result[i] = ([], "")
                    continue
                layout = grid(img)
                result[i] = (table(img, *layout), "") if layout else ([], recognize(img))
        return result
    finally:
        _gate.release()
