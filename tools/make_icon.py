"""生成 BattLab 应用图标（assets/battlab.ico）。

依赖 Pillow，仅构建期使用，不会被打进 exe。
用法：python tools/make_icon.py
"""
from pathlib import Path

from PIL import Image, ImageDraw

S = 1024
OUT_DIR = Path(__file__).resolve().parents[1] / "assets"


def _lerp(a: int, b: int, t: float) -> int:
    return int(round(a + (b - a) * t))


def make() -> Path:
    # 背景：上浅下深的蓝色渐变
    grad = Image.new("RGB", (1, 96))
    top, bottom = (59, 130, 246), (29, 78, 216)
    for i in range(96):
        t = i / 95
        grad.putpixel((0, i), (_lerp(top[0], bottom[0], t),
                               _lerp(top[1], bottom[1], t),
                               _lerp(top[2], bottom[2], t)))
    grad = grad.resize((S, S), Image.BILINEAR)

    # 圆角遮罩
    mask = Image.new("L", (S, S), 0)
    ImageDraw.Draw(mask).rounded_rectangle(
        [0, 0, S - 1, S - 1], radius=int(S * 0.23), fill=255)

    img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    img.paste(grad, (0, 0), mask)

    d = ImageDraw.Draw(img)
    white = (255, 255, 255, 255)

    # 电池外壳（白色描边圆角矩形）
    bx0, by0, bx1, by1 = S * 0.155, S * 0.29, S * 0.735, S * 0.71
    bw = int(S * 0.058)
    d.rounded_rectangle([bx0, by0, bx1, by1],
                        radius=int(S * 0.075), outline=white, width=bw)

    # 电池正极帽
    d.rounded_rectangle([S * 0.755, S * 0.415, S * 0.855, S * 0.585],
                        radius=int(S * 0.03), fill=white)

    # 内部电量条（约 68%）
    pad = bw + S * 0.033
    ix0, iy0, ix1, iy1 = bx0 + pad, by0 + pad, bx1 - pad, by1 - pad
    fill_w = (ix1 - ix0) * 0.68
    d.rounded_rectangle([ix0, iy0, ix0 + fill_w, iy1],
                        radius=int(S * 0.04), fill=(52, 211, 153, 255))

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    ico = OUT_DIR / "battlab.ico"
    img.save(ico, format="ICO",
             sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
    img.resize((256, 256), Image.LANCZOS).save(OUT_DIR / "battlab-icon.png")
    print("saved:", ico)
    return ico


if __name__ == "__main__":
    make()
