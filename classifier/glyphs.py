"""Plate digits drawn as vectors. All units are millimetres.

Every digit fits a w x h box. `s` is the stroke width and `tick` adds the small
left serif on the 7 (seen on the National Guard and official plates).
"""
import math

import cairo


def one_width(w, s):
    return max(0.5 * w, 1.9 * s)


def digit_width(ch, w, s):
    return one_width(w, s) if ch == "1" else w


def _arc(ctx, cx, cy, rx, ry, a0, a1, ccw=False):
    ctx.save()
    ctx.translate(cx, cy)
    ctx.scale(rx, ry)
    (ctx.arc_negative if ccw else ctx.arc)(0, 0, 1, math.radians(a0), math.radians(a1))
    ctx.restore()


def _tangent(cx, cy, r, px, py):
    """Right-hand point where the line from (px, py) touches the circle."""
    d = math.hypot(px - cx, py - cy)
    base = math.atan2(py - cy, px - cx)
    a = base - math.acos(r / d)
    return a, (cx + r * math.cos(a), cy + r * math.sin(a))


def _zero(ctx, w, h, s, tick):
    c, r = s / 2, (w - s) / 2
    ctx.arc(w / 2, c + r, r, math.pi, 0)
    ctx.arc(w / 2, h - c - r, r, 0, math.pi)
    ctx.close_path()
    ctx.stroke()


def _one(ctx, w, h, s, tick):
    w = one_width(w, s)
    pts = [(w, 0), (w - 0.95 * s, 0), (0, 0.17 * h), (0.16 * w, 0.28 * h),
           (w - s, 0.19 * h), (w - s, h), (w, h)]
    for p in pts:
        ctx.line_to(*p)
    ctx.fill()


def _two(ctx, w, h, s, tick):
    c, r = s / 2, (w - s) / 2
    cx, cy, px, py = w / 2, c + r, 0.62 * s, h - c
    a, _ = _tangent(cx, cy, r, px, py)
    ctx.arc(cx, cy, r, math.radians(188), a + 2 * math.pi)
    ctx.line_to(px, py)
    ctx.stroke()
    ctx.rectangle(0, h - s, w, s)
    ctx.fill()


def _three(ctx, w, h, s, tick):
    c, m = s / 2, 0.475 * h
    _arc(ctx, w / 2, (c + m) / 2, (w - s) / 2 * 0.95, (m - c) / 2, 198, 450)
    ctx.line_to(0.36 * w, m)
    ctx.stroke()
    _arc(ctx, w / 2, (m + h - c) / 2, (w - s) / 2, (h - c - m) / 2, -90, 158)
    ctx.stroke()


def _four(ctx, w, h, s, tick):
    bar = 0.775 * h
    top, left = 0.58 * w, 0.5 * s
    k = (top - left) / bar
    ctx.move_to(top + k * s, -s)
    ctx.line_to(left, bar)
    ctx.stroke()
    ctx.rectangle(0, bar - s / 2, w, s)
    ctx.rectangle(0.72 * w - s / 2, 0.5 * h, s, 0.5 * h)
    ctx.fill()


def _five(ctx, w, h, s, tick):
    c, top = s / 2, 0.385 * h
    ctx.rectangle(0.02 * w, 0, 0.9 * w, s)
    ctx.rectangle(0.02 * w, 0, s, 0.56 * h)
    ctx.fill()
    _arc(ctx, w / 2, (top + c + h - c) / 2, (w - s) / 2, (h - c - top - c) / 2, 212, 518)
    ctx.stroke()


def _six(ctx, w, h, s, tick):
    c, r, top = s / 2, (w - s) / 2, 0.40 * h
    ry = (h - c - top - c) / 2
    cy = top + c + ry
    _arc(ctx, w / 2, cy, r, ry, 0, 360)
    ctx.close_path()
    ctx.stroke()
    ctx.arc_negative(w / 2, c + r, r, math.radians(-22), math.radians(-180))
    ctx.line_to(c, cy)
    ctx.stroke()


def _seven(ctx, w, h, s, tick):
    x0, x1 = 0.12 * w + s / 2, w - 0.55 * s
    k = (x1 - x0) / h
    ctx.move_to(x1, 0)
    ctx.line_to(x0 - k * s, h + s)
    ctx.stroke()
    ctx.rectangle(0, 0, w, s)
    if tick:
        ctx.rectangle(0, 0, 0.8 * s, s + tick)
    ctx.fill()


def _eight(ctx, w, h, s, tick):
    c, m, r = s / 2, 0.475 * h, (w - s) / 2
    for y0, y1, rx in ((c, m, 0.94 * r), (m, h - c, r)):
        _arc(ctx, w / 2, (y0 + y1) / 2, rx, (y1 - y0) / 2, 0, 360)
        ctx.close_path()
        ctx.stroke()


def _nine(ctx, w, h, s, tick):
    ctx.translate(w, h)
    ctx.rotate(math.pi)
    _six(ctx, w, h, s, tick)


DIGITS = dict(zip("0123456789", (_zero, _one, _two, _three, _four,
                                 _five, _six, _seven, _eight, _nine)))


def draw_digit(ctx, ch, x, y, w, h, s, tick=0):
    """Draw one digit with its top-left corner at (x, y)."""
    ctx.save()
    ctx.translate(x, y)
    ctx.rectangle(0, 0, digit_width(ch, w, s), h)
    ctx.clip()
    ctx.set_line_width(s)
    ctx.set_line_cap(cairo.LINE_CAP_BUTT)
    ctx.set_line_join(cairo.LINE_JOIN_MITER)
    ctx.new_path()
    DIGITS[ch](ctx, w, h, s, tick)
    ctx.restore()
