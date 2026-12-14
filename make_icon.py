# -*- coding: utf-8 -*-
"""生成网页版 exe 图标 app.ico（紫色渐变圆角底 + 白色对话气泡 + 三个点）。

python make_icon.py  ->  web/app.ico（多尺寸） 与 app.png（预览大图）
"""
import os
from PIL import Image, ImageDraw

SIZE = 1024
OUT_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "web")


def lerp(a, b, t):
    return tuple(int(a[i] + (b[i] - a[i]) * t) for i in range(3))


def make_canvas():
    img = Image.new("RGBA", (SIZE, SIZE), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    # 圆角底（整体绘制为圆角矩形后裁剪渐变层）
    top, bottom = (139, 92, 246), (109, 40, 217)  # #8b5cf6 -> #6d28d9，与记忆看板主色一致
    mask = Image.new("L", (SIZE, SIZE), 0)
    ImageDraw.Draw(mask).rounded_rectangle([8, 8, SIZE - 9, SIZE - 9], radius=210, fill=255)
    grad = Image.new("RGB", (SIZE, SIZE))
    gp = grad.load()
    for y in range(SIZE):
        c = lerp(top, bottom, y / SIZE)
        for x in range(SIZE):
            gp[x, y] = c
    grad.putalpha(mask)
    img.alpha_composite(grad)

    # 白色对话气泡（圆角矩形 + 左下尾巴）
    d.rounded_rectangle([205, 255, 825, 665], radius=95, fill=(255, 255, 255, 255))
    d.polygon([(300, 630), (300, 800), (475, 645)], fill=(255, 255, 255, 255))
    # 气泡里的三个紫色点
    for cx in (370, 515, 660):
        d.ellipse([cx - 42, 418, cx + 42, 502], fill=top)
    return img


def main():
    img = make_canvas()
    os.makedirs(OUT_DIR, exist_ok=True)
    ico = os.path.join(OUT_DIR, "app.ico")
    img.save(ico, format="ICO", sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
    png = os.path.join(OUT_DIR, "app.png")
    img.save(png, format="PNG")
    print("已生成:", ico, os.path.getsize(ico), "bytes")
    print("预览:  ", png)


if __name__ == "__main__":
    main()
