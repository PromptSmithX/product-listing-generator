"""Generate small Windows icon and version resource from the one app version."""
import runpy
from pathlib import Path
from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent.parent
VERSION = runpy.run_path(str(ROOT / "app/__init__.py"))["__version__"]


def main():
    image = Image.new("RGBA", (256, 256), (18, 55, 91, 255))
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle((48, 32, 208, 224), radius=20, fill="white")
    draw.rectangle((72, 64, 184, 120), fill=(40, 160, 145))
    for y, end in ((144, 180), (168, 168), (192, 144)):
        draw.rounded_rectangle((72, y, end, y + 8), radius=4, fill=(18, 55, 91))
    image.save(ROOT / "packaging/app.ico", sizes=[(16, 16), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
    numbers = tuple(int(n) for n in VERSION.split(".")) + (0,)
    (ROOT / "build").mkdir(exist_ok=True)
    (ROOT / "build/version_info.txt").write_text(f'''VSVersionInfo(
      ffi=FixedFileInfo(filevers={numbers!r}, prodvers={numbers!r}, mask=0x3f, flags=0,
                        OS=0x40004, fileType=1, subtype=0, date=(0, 0)),
      kids=[StringFileInfo([StringTable('040904B0', [
        StringStruct('FileDescription', 'Product Listing Generator'),
        StringStruct('ProductName', 'Product Listing Generator'),
        StringStruct('FileVersion', '{VERSION}'), StringStruct('ProductVersion', '{VERSION}'),
        StringStruct('OriginalFilename', 'ProductListingGenerator.exe')])]),
        VarFileInfo([VarStruct('Translation', [1033, 1200])])])''', encoding="utf-8")


if __name__ == "__main__":
    main()
