"""Simulated roadside camera: how a plate looks from about 10 m.

The settings were fitted to the 12 class 2 plates visible in the reference
video (1080p25, H.264 Main profile, about 2 Mb/s, fixed roadside camera).
Video medians, and what the defaults below give on class 2:

    plate scale         0.255 px/mm          0.25 px/mm (130 x 28 px plate)
    flat black R / B    12.4 / 31            12.5 / 28
    luma p50 / p98      15 / 160             15.5 / 166
    brightest 0.5 %     181                  176
    crushed pixels      29 %                 25 %
    vertical gradient   0.109                0.110
    high-frequency      0.566                0.572

Light is handled in linear units, the way a sensor collects it, so a white
plate gets the same exposure as white lettering on a black plate.
"""
import random
import statistics
import subprocess
from dataclasses import dataclass

from PIL import Image, ImageChops, ImageFilter

# Hi-res renders are 4 px/mm (see rectify.PX_PER_MM).
HI_PX_PER_MM = 4
# 0.25 px/mm: the video's median plate is 0.255 px/mm, about 132 x 28 px.
PX_PER_MM = 0.25
SIZE = (144, 40)                                     # output image, px
FIELD = (SIZE[0] * HI_PX_PER_MM * 4, SIZE[1] * HI_PX_PER_MM * 4)  # hi-res px
PLATE_AT = ((FIELD[0] - 2080) // 2, (FIELD[1] - 440) // 2)     # plate offset
BUMPER = (34, 36, 42)            # dark bumper plastic around the plate (sRGB)

# H.264 frames: 12 x 16 tiles of 160 x 64 px, each image at (8, 12) in its tile.
FRAME = (1920, 1024)
TILE = (160, 64)
TILE_AT = (8, 12)
PER_FRAME = (FRAME[0] // TILE[0]) * (FRAME[1] // TILE[1])


@dataclass(frozen=True)
class Look:
    exposure: float = 0.38      # linear gain applied before the tone curve
    black: float = 18.0         # red black point; green and blue sit lower,
    blue_toe: tuple = (3.3, 9.0)  # by these amounts, giving the video's blue blacks
    lift: tuple = (0, 1, 9)     # floor of R, G, B in the deepest shadows
    resolve: float = 0.55       # optical resolution as a fraction of the pixel grid
    sharpen: int = 80           # in-camera unsharp mask strength, percent
    sharpen_radius: float = 1.2  # unsharp mask radius, px
    noise: float = 4.5          # sensor noise before compression, 8-bit sigma
    qp: int = 37                # H.264 quantiser (x264 Main profile)


LOOK = Look()


def _srgb_to_linear():
    return [((v / 255 + 0.055) / 1.055) ** 2.4 if v > 10 else v / 255 / 12.92
            for v in range(256)]


_TO_LINEAR = _srgb_to_linear()
_TONE_CACHE = {}


def _tone_lut(look, channel):
    """Map linear light (0-65535) to an 8-bit camera value."""
    black = look.black - (0, *look.blue_toe)[channel]
    key = (black, look.lift[channel])
    if key not in _TONE_CACHE:
        lut = []
        for v in range(65536):
            encoded = 255 * (v / 65535) ** (1 / 2.2)
            out = max(0, encoded - black) * 255 / (255 - look.black) + look.lift[channel]
            lut.append(max(0, min(255, round(out))))
        _TONE_CACHE[key] = lut
    return _TONE_CACHE[key]


def compose(plate):
    """Mount the hi-res RGBA plate on a bumper, at 4 px/mm."""
    canvas = Image.new("RGB", FIELD, BUMPER)
    canvas.paste(plate, PLATE_AT, plate)
    return canvas


def expose(canvas, look=LOOK):
    """Optics, sensor and tone curve: hi-res sRGB canvas to the final 8-bit image."""
    inner = (max(1, round(SIZE[0] * look.resolve)), max(1, round(SIZE[1] * look.resolve)))
    bands = []
    for c, band in enumerate(canvas.split()):
        lin = band.point(_TO_LINEAR, "F").reduce(4)           # 1 px/mm, linear light
        lin = lin.resize(inner, Image.BOX).resize(SIZE, Image.BICUBIC)
        gain = 65535 * look.exposure
        bands.append(lin.point(lambda v, g=gain: v * g).convert("I")
                     .point(_tone_lut(look, c), "L"))
    img = Image.merge("RGB", bands)
    if look.sharpen:
        img = img.filter(ImageFilter.UnsharpMask(look.sharpen_radius, look.sharpen, 0))
    return img


def background(look=LOOK):
    """The camera's value for plain bumper, used to fill around each tile."""
    return expose(Image.new("RGB", FIELD, BUMPER), look).getpixel((SIZE[0] // 2, SIZE[1] // 2))


def _gauss_lut(sigma):
    inv = statistics.NormalDist(0, sigma).inv_cdf
    return [max(-128, min(127, round(inv((i + 0.5) / 256)))) for i in range(256)]


def add_noise(frame, sigma, seed):
    """Add the same grey noise to all channels (what survives in-camera denoising)."""
    if sigma <= 0:
        return frame
    lut = [v + 128 for v in _gauss_lut(sigma)]
    rng = random.Random(seed)
    grain = Image.frombytes("L", frame.size, rng.randbytes(frame.size[0] * frame.size[1]))
    grain = Image.merge("RGB", [grain.point(lut)] * 3)
    return ImageChops.add(frame, grain, 1, -128)


def h264_frame(images, look=LOOK, seed=0):
    """Encode up to PER_FRAME images as one H.264 frame, decode, and crop them back."""
    if len(images) > PER_FRAME:
        raise ValueError(f"at most {PER_FRAME} images per frame")
    cols = FRAME[0] // TILE[0]
    frame = Image.new("RGB", FRAME, background(look))
    boxes = []
    for k, img in enumerate(images):
        x = (k % cols) * TILE[0] + TILE_AT[0]
        y = (k // cols) * TILE[1] + TILE_AT[1]
        frame.paste(img, (x, y))
        boxes.append((x, y, x + SIZE[0], y + SIZE[1]))
    frame = add_noise(frame, look.noise, seed)
    raw = frame.tobytes()
    cmd = ["ffmpeg", "-v", "error", "-f", "rawvideo", "-pix_fmt", "rgb24",
           "-s", f"{FRAME[0]}x{FRAME[1]}", "-r", "25", "-i", "-",
           "-c:v", "libx264", "-profile:v", "main", "-preset", "medium",
           "-qp", str(look.qp), "-threads", "1", "-pix_fmt", "yuv420p", "-f", "h264", "-"]
    encoded = subprocess.run(cmd, input=raw, capture_output=True, check=True).stdout
    cmd = ["ffmpeg", "-v", "error", "-f", "h264", "-i", "-", "-threads", "1",
           "-f", "rawvideo", "-pix_fmt", "rgb24", "-"]
    decoded = subprocess.run(cmd, input=encoded, capture_output=True, check=True).stdout
    if len(decoded) != len(raw):
        raise RuntimeError(f"decoded {len(decoded)} bytes, expected {len(raw)}")
    out = Image.frombytes("RGB", FRAME, decoded)
    return [out.crop(b) for b in boxes]


def capture(plates, look=LOOK, seed=0):
    """Full chain for a batch of hi-res RGBA plates: returns the final images."""
    return h264_frame([expose(compose(p), look) for p in plates], look, seed)
