"""One-time setup for the Windows primary server. No customer documents are used."""
import gzip
import hashlib
from io import BytesIO
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
from urllib.request import urlopen

from scan_ocr import DATA, ScanError, executable

UKR = "https://registry.npmjs.org/@tesseract.js-data/ukr/-/ukr-1.0.0.tgz"
UKR_HASH = "24c581d5f035936978193a8a4f832b1e0398fabd1f03bba157ff61796fa1bb3f"
ENG = "https://raw.githubusercontent.com/tesseract-ocr/tessdata_fast/main/eng.traineddata"
ENG_HASH = "7d4322bd2a7749724879683fc3912cb542f19906c83bcc1a52132556427170b2"


def download(url, digest):
    with urlopen(url, timeout=90) as response:
        data = response.read(16 * 1024 * 1024)
    if hashlib.sha256(data).hexdigest() != digest:
        raise SystemExit("Language package checksum mismatch. Stopping.")
    return data


def languages():
    ukr = DATA / "ukr.traineddata"
    eng = DATA / "eng.traineddata"
    if not eng.exists():
        bundled = Path(executable()).parent / "tessdata" / "eng.traineddata"
        english = bundled.read_bytes() if bundled.is_file() else download(ENG, ENG_HASH)
    if not ukr.exists():
        with tarfile.open(fileobj=BytesIO(download(UKR, UKR_HASH)), mode="r:gz") as archive:
            model = archive.extractfile("package/4.0.0/ukr.traineddata.gz")
            ukrainian = gzip.decompress(model.read())
    DATA.mkdir(exist_ok=True)
    if not eng.exists():
        eng.write_bytes(english)
    if not ukr.exists():
        ukr.write_bytes(ukrainian)


def main():
    if sys.prefix == sys.base_prefix:
        raise SystemExit("Run with .venv/Scripts/python.exe setup_ocr.py")
    try:
        exe = executable()
    except ScanError:
        if sys.platform != "win32" or not shutil.which("winget"):
            raise SystemExit("Install Tesseract OCR 5, then run this command again.")
        subprocess.run(["winget", "install", "--id", "UB-Mannheim.TesseractOCR", "--exact"], check=True)
        exe = executable()
    subprocess.run([sys.executable, "-m", "pip", "install", "pypdfium2>=4.30,<6"], check=True)
    languages()
    result = subprocess.run([exe, "--tessdata-dir", str(DATA), "--list-langs"],
                            check=True, capture_output=True)
    if not {b"eng", b"ukr"}.issubset(result.stdout.splitlines()):
        raise SystemExit("Missing Tesseract languages: eng, ukr")
    print("CVIT OCR ready (ukr + eng)")


if __name__ == "__main__":
    main()
