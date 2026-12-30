"""Build a private offline folder using the user's installed x64 CPython 3.13."""
import argparse
import base64
import csv
import hashlib
import py_compile
import tempfile
from pathlib import Path
import shutil
import sys
from zipfile import ZipFile, ZIP_DEFLATED

here = Path(__file__).resolve().parent
parser = argparse.ArgumentParser()
parser.add_argument("--deps", type=Path, default=here.parent / "g1-01/.local/deps")
parser.add_argument("--name", default="DevPulse-G1-06")
args = parser.parse_args()
if sys.version_info[:2] != (3, 13) or sys.maxsize < 2**32:
    sys.exit("Requires CPython 3.13 x64")
if not args.name.isascii() or not args.name.replace("-", "").isalnum():
    sys.exit("invalid build name")
bundle = here / ".local" / args.name
runtime = bundle / "runtime"
runtime.mkdir(parents=True)
py = Path(sys.base_prefix)
for file in ("python.exe", "python3.dll", "python313.dll", "vcruntime140.dll",
             "vcruntime140_1.dll", "LICENSE.txt"):
    shutil.copyfile(py / file, runtime / file)
for file in ("_ctypes.pyd", "libffi-8.dll", "_socket.pyd", "select.pyd", "_queue.pyd",
             "_overlapped.pyd", "unicodedata.pyd", "_bz2.pyd", "_lzma.pyd", "_wmi.pyd",
             "_multiprocessing.pyd", "_decimal.pyd"):
    shutil.copyfile(py / "DLLs" / file, runtime / file)
lib = py / "Lib"
# Compile to a temporary location. Do not modify the source Python installation.
with tempfile.TemporaryDirectory() as scratch, ZipFile(
        runtime / "python313.zip", "w", compression=ZIP_DEFLATED) as z:
    def add(file):
        relative = file.relative_to(lib).as_posix()
        obj = Path(scratch) / "module.pyc"
        py_compile.compile(str(file), cfile=str(obj), dfile=relative, doraise=True,
                           invalidation_mode=py_compile.PycInvalidationMode.UNCHECKED_HASH)
        z.write(obj, relative + "c")

    for file in lib.glob("*.py"):
        if file.stem not in ("sitecustomize", "usercustomize"):
            add(file)
    for name in ("pathlib encodings collections json re urllib concurrent ctypes multiprocessing "
                 "importlib email logging asyncio html http xml zipfile tomllib").split():
        for file in (lib / name).rglob("*.py"):
            add(file)
(runtime / "python313._pth").write_text("python313.zip\n.\n", encoding="ascii")
info = args.deps / "psutil-7.2.2.dist-info"
with (info / "RECORD").open(encoding="utf8", newline="") as f:
    for rel, expected, size in csv.reader(f):
        dest = Path(rel)
        if dest.parent != Path("psutil") or dest.suffix not in (".py", ".pyd"):
            continue
        data = (args.deps / dest).read_bytes()
        digest = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode()
        if "sha256=" + digest != expected:
            sys.exit("psutil file mismatch")
        (runtime / dest).parent.mkdir(exist_ok=True)
        (runtime / dest).write_bytes(data)
shutil.copyfile(info / "LICENSE", runtime / "psutil-LICENSE.txt")
for file in (here / "pulse.py", here.parent / "g1-04/candidate.py", here.parent / "g1-05/endpoints.py"):
    shutil.copyfile(file, runtime / file.name)
shutil.copyfile(here / "DevPulse.cmd", bundle / "DevPulse.cmd")
shutil.copyfile(here / "使用说明.txt", bundle / "使用说明.txt")
print(bundle)
