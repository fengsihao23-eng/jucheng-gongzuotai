"""下载并校验 SenseVoiceSmall INT8，供离线语音输入使用。"""
import argparse
import hashlib
import shutil
import tarfile
import tempfile
import urllib.request
from pathlib import Path

NAME = "sherpa-onnx-sense-voice-zh-en-ja-ko-yue-int8-2024-07-17"
URL = f"https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/{NAME}.tar.bz2"
SHA256 = "7d1efa2138a65b0b488df37f8b89e3d91a60676e416f515b952358d83dfd347e"


def install(destination: Path, archive: Path | None = None):
    with tempfile.TemporaryDirectory() as folder:
        work = Path(folder)
        if archive is None:
            archive = work / "model.tar.bz2"
            with urllib.request.urlopen(URL, timeout=120) as response, archive.open("wb") as out:
                shutil.copyfileobj(response, out)
        with archive.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != SHA256:
                raise ValueError("语音模型文件校验不符")
        with tarfile.open(archive, "r:bz2") as bundle:
            for filename in ("tokens.txt", "model.int8.onnx"):
                member = bundle.getmember(f"{NAME}/{filename}")
                if not member.isfile():
                    raise ValueError("语音模型包不完整")
                with bundle.extractfile(member) as stream, (work / filename).open("wb") as out:
                    shutil.copyfileobj(stream, out)
        destination.mkdir(parents=True, exist_ok=True)
        for filename in ("tokens.txt", "model.int8.onnx"):
            shutil.copyfile(work / filename, destination / filename)
        shutil.copytree(Path(__file__).resolve().parents[1] / "voice-license", destination, dirs_exist_ok=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path)
    parser.add_argument("--archive", type=Path)
    args = parser.parse_args()
    install(args.destination, args.archive)
