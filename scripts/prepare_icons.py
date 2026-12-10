"""Generate platform icon files from the supplied OmniConvert logo."""

from pathlib import Path

from PIL import Image


ROOT = Path(__file__).resolve().parent.parent
LOGO = ROOT / "assets" / "omniconvert-logo.png"
ANDROID_ICON = ROOT / "androidApp" / "src" / "main" / "res" / "drawable-nodpi" / "omniconvert_icon.png"
WINDOWS_ICON = ROOT / "assets" / "omniconvert.ico"


def main() -> None:
    with Image.open(LOGO) as source:
        image = source.convert("RGBA")
        if image.width != image.height:
            side = min(image.size)
            left = (image.width - side) // 2
            top = (image.height - side) // 2
            image = image.crop((left, top, left + side, top + side))

        ANDROID_ICON.parent.mkdir(parents=True, exist_ok=True)
        icon = image.resize((512, 512), Image.Resampling.LANCZOS)
        icon.save(ANDROID_ICON, format="PNG", optimize=True)
        image.save(WINDOWS_ICON, format="ICO", sizes=[(256, 256), (128, 128), (64, 64), (48, 48), (32, 32), (16, 16)])

    print(f"Generated {ANDROID_ICON.relative_to(ROOT)} and {WINDOWS_ICON.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
