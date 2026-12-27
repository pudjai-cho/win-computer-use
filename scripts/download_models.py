"""Download offline CPU-only ONNX TTS models for win-computer-use (stdlib only)."""

from __future__ import annotations

import argparse
import shutil
import sys
import tarfile
import urllib.request
from pathlib import Path

SHERPA_ZH_DIR_NAME = "kokoro-int8-multi-lang-v1_1"
SHERPA_ZH_ARCHIVE_URL = (
    "https://github.com/k2-fsa/sherpa-onnx/releases/download/tts-models/"
    "kokoro-int8-multi-lang-v1_1.tar.bz2"
)
EN_V1_DIR_NAME = "kokoro"
EN_V1_MODEL_URL = (
    "https://github.com/thewh1teagle/kokoro-onnx/releases/download/"
    "model-files-v1.0/kokoro-v1.0.int8.onnx"
)
EN_V1_VOICES_URL = (
    "https://github.com/thewh1teagle/kokoro-onnx/releases/download/"
    "model-files-v1.0/voices-v1.0.bin"
)


def _download_atomic(url: str, dest_path: Path) -> None:
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = dest_path.with_suffix(dest_path.suffix + ".part")
    print(f"Downloading {url} ...")

    def _progress(block_count: int, block_size: int, total_size: int) -> None:
        if total_size <= 0:
            return
        downloaded = min(total_size, block_count * block_size)
        pct = downloaded * 100 // total_size
        mb_done = downloaded / (1024 * 1024)
        mb_total = total_size / (1024 * 1024)
        if block_count == 0 or block_count % 256 == 0 or downloaded >= total_size:
            print(f"\r  {pct:3d}% ({mb_done:.1f} / {mb_total:.1f} MiB)", end="", flush=True)

    try:
        urllib.request.urlretrieve(url, str(tmp_path), reporthook=_progress)
        print()
        if tmp_path.stat().st_size <= 0:
            raise RuntimeError(f"Downloaded file is empty: {url}")
        tmp_path.replace(dest_path)
    finally:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)


def _is_within_dir(base: Path, target: Path) -> bool:
    try:
        target.resolve().relative_to(base.resolve())
        return True
    except ValueError:
        return False


def _extract_tar_bz2_safe(archive_path: Path, dest_root: Path) -> None:
    dest_root.mkdir(parents=True, exist_ok=True)
    print(f"Extracting {archive_path.name} into {dest_root} ...")
    with tarfile.open(archive_path, mode="r:bz2") as tf:
        members = tf.getmembers()
        for member in members:
            member_path = Path(member.name)
            if member_path.is_absolute() or ".." in member_path.parts:
                raise RuntimeError(f"Unsafe archive member path: {member.name!r}")
            target_path = dest_root / member_path
            if not _is_within_dir(dest_root, target_path):
                raise RuntimeError(f"Archive member escapes destination: {member.name!r}")
            if member.issym() or member.islnk():
                raise RuntimeError(f"Refusing symlink/hardlink in archive: {member.name!r}")
        tf.extractall(dest_root, members=members, filter="data")


def _verify_sherpa_zh_dir(model_dir: Path) -> None:
    has_model = any(
        (model_dir / name).is_file() and (model_dir / name).stat().st_size > 0
        for name in ("model.int8.onnx", "model.onnx")
    )
    required_files = ("voices.bin", "tokens.txt", "lexicon-zh.txt")
    required_dirs = ("espeak-ng-data", "dict")
    missing: list[str] = []
    if not has_model:
        missing.append("model.int8.onnx|model.onnx")
    for name in required_files:
        p = model_dir / name
        if not p.is_file() or p.stat().st_size <= 0:
            missing.append(name)
    for name in required_dirs:
        p = model_dir / name
        if not p.is_dir():
            missing.append(f"{name}/")
    if missing:
        raise RuntimeError(
            f"Incomplete sherpa-onnx model directory {model_dir}: missing {', '.join(missing)}"
        )


def _verify_en_v1_dir(model_dir: Path) -> None:
    required_files = ("kokoro-v1.0.int8.onnx", "voices-v1.0.bin")
    missing = [
        name
        for name in required_files
        if not (model_dir / name).is_file() or (model_dir / name).stat().st_size <= 0
    ]
    if missing:
        raise RuntimeError(
            f"Incomplete Kokoro v1.0 model directory {model_dir}: missing {', '.join(missing)}"
        )


def install_sherpa_zh(dest_root: Path, *, skip_existing: bool) -> Path:
    target_dir = dest_root / SHERPA_ZH_DIR_NAME
    if skip_existing and target_dir.is_dir():
        try:
            _verify_sherpa_zh_dir(target_dir)
            print(f"[SKIP] {target_dir} already present and verified.")
            return target_dir
        except RuntimeError:
            print(f"[INFO] {target_dir} is incomplete; re-downloading.")

    archive_path = dest_root / f"{SHERPA_ZH_DIR_NAME}.tar.bz2"
    staging_dir = dest_root / f".{SHERPA_ZH_DIR_NAME}.staging"
    try:
        _download_atomic(SHERPA_ZH_ARCHIVE_URL, archive_path)
        if staging_dir.exists():
            shutil.rmtree(staging_dir)
        _extract_tar_bz2_safe(archive_path, staging_dir)
        extracted_dir = staging_dir / SHERPA_ZH_DIR_NAME
        if not extracted_dir.is_dir():
            subdirs = [p for p in staging_dir.iterdir() if p.is_dir()]
            extracted_dir = subdirs[0] if len(subdirs) == 1 else staging_dir
        _verify_sherpa_zh_dir(extracted_dir)
        if target_dir.exists():
            shutil.rmtree(target_dir)
        shutil.move(str(extracted_dir), str(target_dir))
        print(f"[OK] Installed {target_dir}")
        return target_dir
    finally:
        if archive_path.exists():
            archive_path.unlink(missing_ok=True)
        if staging_dir.exists():
            shutil.rmtree(staging_dir, ignore_errors=True)


def install_en_v1(dest_root: Path, *, skip_existing: bool) -> Path:
    target_dir = dest_root / EN_V1_DIR_NAME
    if skip_existing and target_dir.is_dir():
        try:
            _verify_en_v1_dir(target_dir)
            print(f"[SKIP] {target_dir} already present and verified.")
            return target_dir
        except RuntimeError:
            pass

    target_dir.mkdir(parents=True, exist_ok=True)
    for filename, url in (
        ("kokoro-v1.0.int8.onnx", EN_V1_MODEL_URL),
        ("voices-v1.0.bin", EN_V1_VOICES_URL),
    ):
        dest_file = target_dir / filename
        if skip_existing and dest_file.is_file() and dest_file.stat().st_size > 0:
            print(f"[SKIP] {dest_file} already present.")
            continue
        _download_atomic(url, dest_file)
    _verify_en_v1_dir(target_dir)
    print(f"[OK] Installed {target_dir}")
    return target_dir


def main(argv: list[str] | None = None) -> int:
    default_dest = Path(__file__).resolve().parents[1] / "models"
    parser = argparse.ArgumentParser(
        description="Download offline CPU-only ONNX TTS models for win-computer-use."
    )
    parser.add_argument(
        "--dest",
        type=Path,
        default=default_dest,
        help=f"Models root directory (default: {default_dest})",
    )
    parser.add_argument(
        "--no-skip-existing",
        action="store_true",
        help="Re-download models even if already verified on disk.",
    )
    parser.add_argument(
        "--with-en-v1",
        action="store_true",
        help="Also download English kokoro-v1.0.int8.onnx and voices-v1.0.bin.",
    )
    args = parser.parse_args(argv)
    dest_root = args.dest.expanduser().resolve()
    skip_existing = not args.no_skip_existing

    install_sherpa_zh(dest_root, skip_existing=skip_existing)
    if args.with_en_v1:
        install_en_v1(dest_root, skip_existing=skip_existing)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
