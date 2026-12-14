"""توليد أيقونة التطبيق (PNG بمقاسات mipmap مختلفة) بدون ملفات خارجية."""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

HERE = Path(__file__).resolve().parent
RES = HERE / "res"
SIZES = {"mdpi": 48, "hdpi": 72, "xhdpi": 96, "xxhdpi": 144, "xxxhdpi": 192}


def font(size: int):
    for path in (
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    ):
        p = Path(path)
        if p.exists():
            return ImageFont.truetype(str(p), size)
    return ImageFont.load_default()


def build(size: int) -> Image.Image:
    img = Image.new("RGBA", (size, size), (11, 18, 32, 255))
    d = ImageDraw.Draw(img)
    # إطار
    d.rounded_rectangle([0, 0, size - 1, size - 1], radius=int(size * 0.22),
                        outline=(34, 197, 94, 255), width=max(2, int(size * 0.05)))
    # خط بياني صاعد
    pts = [(int(size * 0.16), int(size * 0.70)), (int(size * 0.38), int(size * 0.52)),
           (int(size * 0.56), int(size * 0.62)), (int(size * 0.84), int(size * 0.30))]
    d.line(pts, fill=(34, 197, 94, 255), width=max(2, int(size * 0.07)), joint="curve")
    d.ellipse([pts[-1][0] - size * 0.055, pts[-1][1] - size * 0.055,
               pts[-1][0] + size * 0.055, pts[-1][1] + size * 0.055],
              fill=(234, 179, 8, 255))
    # رقم 33
    f = font(int(size * 0.30))
    txt = "33"
    box = d.textbbox((0, 0), txt, font=f)
    d.text(((size - (box[2] - box[0])) / 2 - box[0], size * 0.12 - box[1]),
           txt, font=f, fill=(232, 238, 251, 255))
    return img


def main() -> None:
    for key, size in SIZES.items():
        out = RES / f"mipmap-{key}" / "ic_launcher.png"
        out.parent.mkdir(parents=True, exist_ok=True)
        build(size).save(out)
        print("saved", out)
    build(512).save(RES.parent / "icon-512.png")
    print("saved", RES.parent / "icon-512.png")


if __name__ == "__main__":
    main()
