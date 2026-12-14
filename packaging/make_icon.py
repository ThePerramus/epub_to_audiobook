"""Draw the app icon (packaging/app.ico). Needs Pillow; only run when the design changes."""

from pathlib import Path

from PIL import Image, ImageDraw

SIZE = 1024  # drawn large, then scaled down for each icon size
BLUE = (0, 95, 184)
WHITE = (255, 255, 255)
PAGE_SHADE = (214, 230, 247)


def draw() -> Image.Image:
    image = Image.new("RGBA", (SIZE, SIZE), (0, 0, 0, 0))
    d = ImageDraw.Draw(image)
    d.rounded_rectangle((32, 32, SIZE - 32, SIZE - 32), radius=200, fill=BLUE)

    # Open book: two pages meeting at a spine, lifted at the outer edges.
    d.polygon([(130, 300), (490, 360), (490, 820), (130, 760)], fill=WHITE)
    d.polygon([(534, 360), (894, 300), (894, 760), (534, 820)], fill=WHITE)
    d.polygon([(490, 360), (512, 372), (534, 360), (534, 820), (512, 832), (490, 820)], fill=PAGE_SHADE)
    # Text lines on the left page, following its slant.
    for i in range(6):
        y = 420 + i * 62
        d.line((190, y, 430, y + 40), fill=PAGE_SHADE, width=24)

    # Sound waves on the right page.
    for i, radius in enumerate((70, 140, 210)):
        box = (590 - radius, 575 - radius, 590 + radius, 575 + radius)
        d.arc(box, start=-55, end=55, fill=BLUE, width=40 - i * 4)
    d.ellipse((565, 550, 615, 600), fill=BLUE)
    return image


def main() -> None:
    out = Path(__file__).with_name("app.ico")
    icon = draw().resize((256, 256), Image.LANCZOS)
    sizes = [(16, 16), (20, 20), (24, 24), (32, 32), (40, 40), (48, 48), (64, 64), (128, 128), (256, 256)]
    icon.save(out, sizes=sizes)
    icon.save(out.with_name("app.png"))
    print(out)


if __name__ == "__main__":
    main()
