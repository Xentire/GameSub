from __future__ import annotations

import argparse
import os
import re
import struct
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from gamesub.version import APP_NAME, __version__  # noqa: E402

ASSETS_DIR = ROOT / "assets"
ICON_PATH = ASSETS_DIR / "gamesub.ico"
BUILD_DIR = ROOT / "build" / "pyinstaller"
DIST_DIR = ROOT / "dist"


def _version_tuple(version: str) -> tuple[int, int, int, int]:
    numbers = [int(part) for part in re.findall(r"\d+", str(version or "0"))[:4]]
    while len(numbers) < 4:
        numbers.append(0)
    return (numbers[0], numbers[1], numbers[2], numbers[3])


def _render_icon_png() -> bytes:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtCore import QBuffer, QByteArray, QIODevice, QRect, Qt
    from PySide6.QtGui import QColor, QFont, QPainter, QPixmap
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    _ = app
    size = 256
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor("#2f6fd0"))
    painter.drawRoundedRect(8, 8, size - 16, size - 16, 52, 52)
    painter.setPen(QColor("#ffffff"))
    font = QFont("Microsoft YaHei UI")
    font.setBold(True)
    font.setPixelSize(136)
    painter.setFont(font)
    painter.drawText(QRect(0, 0, size, size), Qt.AlignmentFlag.AlignCenter, "译")
    painter.end()

    data = QByteArray()
    buffer = QBuffer(data)
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    pixmap.save(buffer, "PNG")
    buffer.close()
    return bytes(data)


def ensure_icon() -> Path:
    if ICON_PATH.is_file():
        return ICON_PATH
    ASSETS_DIR.mkdir(parents=True, exist_ok=True)
    png = _render_icon_png()
    # ICO 文件头 + 单个 256x256 PNG 条目（Windows Vista+ 支持 PNG 压缩图标）
    header = struct.pack("<HHH", 0, 1, 1)
    entry = struct.pack("<BBBBHHII", 0, 0, 0, 0, 1, 32, len(png), 22)
    ICON_PATH.write_bytes(header + entry + png)
    return ICON_PATH


def write_version_file(path: Path) -> Path:
    v = _version_tuple(__version__)
    text = f"""VSVersionInfo(
  ffi=FixedFileInfo(
    filevers={v},
    prodvers={v},
    mask=0x3f,
    flags=0x0,
    OS=0x40004,
    fileType=0x1,
    subtype=0x0,
    date=(0, 0)
  ),
  kids=[
    StringFileInfo([
      StringTable(
        '080404b0',
        [StringStruct('CompanyName', 'GameSub'),
         StringStruct('FileDescription', 'GameSub 游戏实时字幕翻译'),
         StringStruct('FileVersion', '{__version__}'),
         StringStruct('InternalName', 'GameSub'),
         StringStruct('OriginalFilename', 'GameSub.exe'),
         StringStruct('ProductName', 'GameSub'),
         StringStruct('ProductVersion', '{__version__}')]
      )
    ]),
    VarFileInfo([VarStruct('Translation', [2052, 1200])])
  ]
)
"""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def build(*, onefile: bool = True, clean: bool = True) -> Path:
    if not (ROOT / "run_gamesub.py").is_file():
        raise FileNotFoundError(f"找不到入口文件：{ROOT / 'run_gamesub.py'}")
    icon = ensure_icon()
    version_file = write_version_file(BUILD_DIR / "version_info.txt")

    cmd = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--name",
        APP_NAME,
        "--distpath",
        str(DIST_DIR),
        "--workpath",
        str(BUILD_DIR),
        "--specpath",
        str(BUILD_DIR),
        "--icon",
        str(icon),
        "--version-file",
        str(version_file),
        "--windowed",
        "--onefile" if onefile else "--onedir",
        "--hidden-import",
        "windows_capture",
        "--collect-data",
        "rapidocr_onnxruntime",
        "--collect-binaries",
        "windows_capture",
        "--exclude-module",
        "tkinter",
        "--exclude-module",
        "pytest",
    ]
    data_dir = ROOT / "gamesub" / "data"
    if data_dir.is_dir():
        # 英文词形布隆过滤器等静态数据；运行时按 _MEIPASS/gamesub/data 查找
        cmd.extend(["--add-data", f"{data_dir}{os.pathsep}gamesub/data"])
    if clean:
        cmd.append("--clean")
    cmd.append(str(ROOT / "run_gamesub.py"))

    print("[build] " + " ".join(cmd))
    subprocess.run(cmd, cwd=str(ROOT), check=True)
    output = DIST_DIR / f"{APP_NAME}.exe"
    if not output.is_file():
        raise FileNotFoundError(f"构建完成但未找到输出：{output}")
    size_mb = output.stat().st_size / (1024 * 1024)
    print(f"[build] 完成：{output}（{size_mb:.1f} MB，版本 {__version__}）")
    return output


def main() -> int:
    parser = argparse.ArgumentParser(description="把 GameSub 打包成 Windows exe（PyInstaller）")
    parser.add_argument("--onedir", action="store_true", help="打成分发目录（启动更快，但需要整个目录分发）")
    parser.add_argument("--no-clean", action="store_true", help="不清理上一次的构建缓存（增量构建更快）")
    parser.add_argument("--clean-icon", action="store_true", help="重新生成 assets/gamesub.ico")
    args = parser.parse_args()
    if args.clean_icon and ICON_PATH.exists():
        ICON_PATH.unlink()
    build(onefile=not args.onedir, clean=not args.no_clean)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
