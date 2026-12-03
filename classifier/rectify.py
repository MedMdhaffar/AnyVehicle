"""Crop the reference photos and flatten them to the 520x110 mm plate shape."""
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
PX_PER_MM = 4
SIZE = (520 * PX_PER_MM, 110 * PX_PER_MM)

# Outer plate corners in the original photo: TL, TR, BR, BL.
CORNERS = {
    1: ("1.png", [(2, 4), (648, 5), (645, 141), (1, 142)]),
    2: ("2.png", [(3, 2), (648, 5), (645, 142), (4, 143)]),
    3: ("3.png", [(111, 197), (514.5, 195.5), (517, 280), (108, 281.5)]),
    4: ("4.webp", [(9, 11), (1328, 8), (1335, 298), (28, 294)]),
    5: ("5.png", [(20.5, 3), (327, 18.5), (316.5, 82), (10.5, 70)]),
    6: ("6.png", [(3, 36), (588, 4), (593, 141), (12, 171)]),
}


def solve(a, b):
    """Solve a small linear system by Gaussian elimination with pivoting."""
    n = len(b)
    m = [row[:] + [v] for row, v in zip(a, b)]
    for i in range(n):
        p = max(range(i, n), key=lambda r: abs(m[r][i]))
        m[i], m[p] = m[p], m[i]
        for r in range(n):
            if r != i:
                f = m[r][i] / m[i][i]
                m[r] = [x - f * y for x, y in zip(m[r], m[i])]
    return [m[i][n] / m[i][i] for i in range(n)]


def homography(dst, src):
    """Coefficients mapping output (dst) points to input (src) points."""
    a, b = [], []
    for (x, y), (u, v) in zip(dst, src):
        a += [[x, y, 1, 0, 0, 0, -u * x, -u * y], [0, 0, 0, x, y, 1, -v * x, -v * y]]
        b += [u, v]
    return solve(a, b)


def rectify(cls):
    name, corners = CORNERS[cls]
    img = Image.open(ROOT / "references/originals" / name).convert("RGB")
    w, h = SIZE
    coef = homography([(0, 0), (w, 0), (w, h), (0, h)], corners)
    return img.transform(SIZE, Image.PERSPECTIVE, coef, Image.BICUBIC)


if __name__ == "__main__":
    for c in CORNERS:
        rectify(c).save(ROOT / f"references/rectified/class_{c}.png")
