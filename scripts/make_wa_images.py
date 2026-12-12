"""Draw the Salon Shastra auto-reply images (WhatsApp) in the brand style.

Brand (salonshastra.com, see app.css): primary #c04000, dark #893815, soft #ffe3d5, tint #fff6f1, text #111,
muted #5a5a5a; headings Montserrat, body Open Sans; the logo from static/brand/logo.png.
Output: teamos/static/brand/wa/<step key>.png, 1200 x 628 (WhatsApp's header-image shape), under 300 KB each.

    python scripts/make_wa_images.py
"""
from __future__ import annotations

import math
import os
import sys

from PIL import Image, ImageDraw, ImageFilter, ImageFont

ROOT = os.path.join(os.path.dirname(__file__), "..", "teamos", "static", "brand")
OUT = os.path.join(ROOT, "wa")
S = 2                                   # drawn at 2x, then reduced: smooth edges
W, H = 1200 * S, 628 * S
BRAND, DARK, SOFT, TINT, INK, MUTED = "#c04000", "#893815", "#ffe3d5", "#fff6f1", "#111111", "#5a5a5a"
WHITE = "#ffffff"


def font(name: str, size: int, weight: int) -> ImageFont.FreeTypeFont:
    f = ImageFont.truetype(os.path.join(ROOT, "fonts", name), size * S)
    try:
        axes = f.get_variation_axes()
        f.set_variation_by_axes([weight] + [a["default"] for a in axes[1:]] if axes[0]["name"] in (b"Weight", "Weight")
                                else [a["default"] for a in axes[:-1]] + [weight])
    except Exception:  # noqa: BLE001 — a static font file: use as it is
        pass
    return f


def head(size, w=700):
    return font("Montserrat-VF.ttf", size, w)


def body(size, w=400):
    f = ImageFont.truetype(os.path.join(ROOT, "fonts", "OpenSans-VF.ttf"), size * S)
    try:
        f.set_variation_by_axes([w, 100])          # weight, width 100
    except Exception:  # noqa: BLE001
        pass
    return f


def wrap(d: ImageDraw.ImageDraw, text: str, f, width: int) -> list[str]:
    lines, cur = [], ""
    for word in text.split():
        t = (cur + " " + word).strip()
        if d.textlength(t, font=f) <= width:
            cur = t
        else:
            lines.append(cur)
            cur = word
    return lines + [cur] if cur else lines


def canvas() -> tuple[Image.Image, ImageDraw.ImageDraw]:
    im = Image.new("RGB", (W, H), TINT)
    # soft warm gradient, left (tint) → right (soft)
    grad = Image.linear_gradient("L").rotate(90).resize((W, H))
    im = Image.composite(Image.new("RGB", (W, H), TINT), Image.new("RGB", (W, H), SOFT), grad)
    d = ImageDraw.Draw(im)
    # quiet decorative rings, bottom-left and top-right
    for cx, cy, r, a in ((-60, H + 40, 260, 70), (W - 80, -40, 230, 55)):
        layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        ImageDraw.Draw(layer).ellipse((cx - r * S, cy - r * S, cx + r * S, cy + r * S), outline=(192, 64, 0, a),
                                      width=3 * S)
        im.paste(layer, (0, 0), layer)
    return im, ImageDraw.Draw(im)


def logo(im: Image.Image, x: int, y: int, h: int = 64) -> None:
    lg = Image.open(os.path.join(ROOT, "logo.png")).convert("RGBA")
    w = round(lg.width * h * S / lg.height)
    lg = lg.resize((w, h * S), Image.LANCZOS)
    im.paste(lg, (x * S, y * S), lg)


def footer(d: ImageDraw.ImageDraw) -> None:
    d.rectangle((0, H - 10 * S, W, H), fill=BRAND)
    d.text((64 * S, H - 52 * S), "salonshastra.com", font=body(22, 600), fill=DARK)


def text_block(d, eyebrow: str, title: str, sub: str, width: int = 640, top: int = 150) -> int:
    y = top * S
    d.text((64 * S, y), eyebrow.upper(), font=head(20, 700), fill=BRAND)
    y += 42 * S
    hf = head(54 if len(title) < 34 else 46, 800)
    for ln in wrap(d, title, hf, width * S):
        d.text((64 * S, y), ln, font=hf, fill=INK)
        y += round(hf.size * 1.12)
    y += 14 * S
    bf = body(25, 400)
    for ln in wrap(d, sub, bf, width * S):
        d.text((64 * S, y), ln, font=bf, fill=MUTED)
        y += round(bf.size * 1.42)
    return y // S


def chips(d, items: list[str], y: int, x: int = 64, maxw: int = 660) -> None:
    f = body(20, 600)
    cx, cy = x * S, y * S
    for it in items:
        w = d.textlength(it, font=f) + 36 * S
        if cx + w > (x + maxw) * S:
            cx, cy = x * S, cy + 52 * S
        d.rounded_rectangle((cx, cy, cx + w, cy + 40 * S), radius=20 * S, fill=WHITE, outline=SOFT, width=2 * S)
        d.text((cx + 18 * S, cy + 7 * S), it, font=f, fill=DARK)
        cx += w + 12 * S


# -- icons: white strokes inside the orange medallion; (cx, cy) centre, u = unit (1/100 of the medallion) --
def medallion(im, d, cx=930, cy=300, r=200, accent=True):
    cx, cy, r = cx * S, cy * S, r * S
    sh = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    ImageDraw.Draw(sh).ellipse((cx - r, cy - r + 18 * S, cx + r, cy + r + 18 * S), fill=(137, 56, 21, 70))
    sh = sh.filter(ImageFilter.GaussianBlur(24 * S))
    im.paste(sh, (0, 0), sh)
    d.ellipse((cx - r, cy - r, cx + r, cy + r), fill=BRAND)
    d.ellipse((cx - r + 14 * S, cy - r + 14 * S, cx + r - 14 * S, cy + r - 14 * S), outline=(255, 227, 213), width=2 * S)
    if accent:
        a = 46 * S
        ax, ay = cx + r * 0.72, cy + r * 0.70
        d.ellipse((ax - a, ay - a, ax + a, ay + a), fill=DARK, outline=TINT, width=6 * S)
    return cx, cy, r / 100


def ic_store(d, cx, cy, u, lock=False):
    lw = round(7 * u)
    d.rectangle((cx - 52 * u, cy - 10 * u, cx + 52 * u, cy + 50 * u), outline=WHITE, width=lw)
    for i in range(5):                                       # scalloped awning
        x0 = cx - 60 * u + i * 24 * u
        d.pieslice((x0, cy - 34 * u, x0 + 24 * u, cy - 6 * u), 0, 180, fill=WHITE)
    d.rectangle((cx - 60 * u, cy - 44 * u, cx + 60 * u, cy - 20 * u), fill=WHITE)
    d.rectangle((cx - 14 * u, cy + 12 * u, cx + 14 * u, cy + 50 * u), fill=WHITE)
    if lock:
        lx, ly = cx + 72 * u, cy + 70 * u
        d.rounded_rectangle((lx - 22 * u, ly - 8 * u, lx + 22 * u, ly + 26 * u), radius=5 * u, fill=WHITE)
        d.arc((lx - 14 * u, ly - 30 * u, lx + 14 * u, ly + 4 * u), 180, 360, fill=WHITE, width=round(6 * u))


def ic_growth(d, cx, cy, u):
    lw = round(8 * u)
    for i, h in enumerate((30, 52, 78)):
        x = cx - 50 * u + i * 36 * u
        d.rounded_rectangle((x, cy + 50 * u - h * u, x + 24 * u, cy + 50 * u), radius=4 * u, fill=WHITE)
    d.line((cx - 58 * u, cy - 10 * u, cx - 18 * u, cy - 34 * u, cx + 8 * u, cy - 20 * u, cx + 56 * u, cy - 58 * u),
           fill=WHITE, width=lw, joint="curve")
    d.polygon((cx + 62 * u, cy - 64 * u, cx + 36 * u, cy - 60 * u, cx + 58 * u, cy - 38 * u), fill=WHITE)


def ic_cap(d, cx, cy, u):
    d.polygon((cx, cy - 52 * u, cx + 74 * u, cy - 18 * u, cx, cy + 16 * u, cx - 74 * u, cy - 18 * u), fill=WHITE)
    d.pieslice((cx - 44 * u, cy - 30 * u, cx + 44 * u, cy + 50 * u), 0, 180, fill=WHITE)
    d.line((cx + 60 * u, cy - 12 * u, cx + 60 * u, cy + 34 * u), fill=WHITE, width=round(5 * u))
    d.ellipse((cx + 52 * u, cy + 30 * u, cx + 68 * u, cy + 46 * u), fill=WHITE)


def ic_scissors(d, cx, cy, u, scale=1.0):
    u *= scale
    lw = round(8 * u)
    for sx in (-1, 1):
        d.ellipse((cx + sx * 30 * u - 18 * u, cy + 30 * u - 18 * u, cx + sx * 30 * u + 18 * u, cy + 30 * u + 18 * u),
                  outline=WHITE, width=lw)
        d.line((cx + sx * 18 * u, cy + 16 * u, cx - sx * 34 * u, cy - 58 * u), fill=WHITE, width=lw)
    d.ellipse((cx - 5 * u, cy - 9 * u, cx + 5 * u, cy + 1 * u), fill=BRAND)


def ic_briefcase(d, cx, cy, u):
    lw = round(8 * u)
    d.rounded_rectangle((cx - 62 * u, cy - 26 * u, cx + 62 * u, cy + 50 * u), radius=10 * u, fill=WHITE)
    d.rounded_rectangle((cx - 24 * u, cy - 50 * u, cx + 24 * u, cy - 20 * u), radius=8 * u, outline=WHITE, width=lw)
    d.rectangle((cx - 62 * u, cy + 4 * u, cx + 62 * u, cy + 10 * u), fill=BRAND)
    d.rounded_rectangle((cx - 10 * u, cy - 4 * u, cx + 10 * u, cy + 20 * u), radius=3 * u, fill=BRAND)


def ic_check(d, cx, cy, u):
    d.ellipse((cx - 62 * u, cy - 62 * u, cx + 62 * u, cy + 62 * u), outline=WHITE, width=round(8 * u))
    d.line((cx - 30 * u, cy + 2 * u, cx - 8 * u, cy + 26 * u, cx + 34 * u, cy - 24 * u), fill=WHITE,
           width=round(12 * u), joint="curve")


def ic_phone(d, cx, cy, u):
    d.rounded_rectangle((cx - 36 * u, cy - 64 * u, cx + 36 * u, cy + 64 * u), radius=14 * u, outline=WHITE,
                        width=round(8 * u))
    d.rounded_rectangle((cx - 12 * u, cy - 52 * u, cx + 12 * u, cy - 46 * u), radius=3 * u, fill=WHITE)
    d.ellipse((cx - 7 * u, cy + 42 * u, cx + 7 * u, cy + 56 * u), fill=WHITE)


def ic_moon(d, cx, cy, u):
    d.ellipse((cx - 56 * u, cy - 56 * u, cx + 56 * u, cy + 56 * u), fill=WHITE)
    d.ellipse((cx - 26 * u, cy - 78 * u, cx + 82 * u, cy + 30 * u), fill=BRAND)
    for sx, sy, r in ((44, 30, 7), (64, -4, 5), (22, 58, 4)):
        d.ellipse((cx + sx * u - r * u, cy + sy * u - r * u, cx + sx * u + r * u, cy + sy * u + r * u), fill=WHITE)


def ic_glow(d, cx, cy, u):
    """A face with sparkles: facial / skin treatments."""
    lw = round(7 * u)
    d.ellipse((cx - 40 * u, cy - 56 * u, cx + 40 * u, cy + 50 * u), outline=WHITE, width=lw)        # face
    d.arc((cx - 24 * u, cy + 4 * u, cx + 24 * u, cy + 30 * u), 20, 160, fill=WHITE, width=round(5 * u))  # smile
    for sx in (-1, 1):                                                                        # closed, relaxed eyes
        d.arc((cx + sx * 18 * u - 10 * u, cy - 18 * u, cx + sx * 18 * u + 10 * u, cy - 2 * u), 20, 160, fill=WHITE,
              width=round(5 * u))

    def spark(x, y, r):
        d.polygon((x, y - r, x + r * .28, y - r * .28, x + r, y, x + r * .28, y + r * .28, x, y + r,
                   x - r * .28, y + r * .28, x - r, y, x - r * .28, y - r * .28), fill=WHITE)
    spark(cx + 62 * u, cy - 50 * u, 16 * u)
    spark(cx - 64 * u, cy - 24 * u, 10 * u)
    spark(cx + 58 * u, cy + 24 * u, 8 * u)


def accent_icon(d, kind, cx, cy, u):
    """Small symbol in the dark accent dot (bottom-right of the medallion)."""
    ax, ay = cx + 72 * u, cy + 70 * u
    if kind == "check":
        d.line((ax - 16 * u, ay, ax - 4 * u, ay + 12 * u, ax + 18 * u, ay - 12 * u), fill=WHITE, width=round(6 * u),
               joint="curve")
    elif kind == "lock":
        d.arc((ax - 11 * u, ay - 24 * u, ax + 11 * u, ay - 2 * u), 180, 360, fill=WHITE, width=round(5 * u))
        d.line((ax - 11 * u, ay - 13 * u, ax - 11 * u, ay - 2 * u), fill=WHITE, width=round(5 * u))
        d.line((ax + 11 * u, ay - 13 * u, ax + 11 * u, ay - 2 * u), fill=WHITE, width=round(5 * u))
        d.rounded_rectangle((ax - 17 * u, ay - 4 * u, ax + 17 * u, ay + 20 * u), radius=4 * u, fill=WHITE)
        d.ellipse((ax - 3 * u, ay + 3 * u, ax + 3 * u, ay + 9 * u), fill=DARK)
    elif kind == "rupee":
        d.text((ax, ay + 2 * u), "₹", font=head(round(30 * u / S), 800), fill=WHITE, anchor="mm")
    elif kind == "scissors":
        ic_scissors(d, ax, ay + 4 * u, u, scale=0.32)
    elif kind == "star":
        pts = []
        for i in range(10):
            r = (20 if i % 2 == 0 else 8) * u
            a = math.pi / 2 + i * math.pi / 5
            pts += [ax + r * math.cos(a), ay - r * math.sin(a)]
        d.polygon(pts, fill=WHITE)
    elif kind == "clock":
        d.ellipse((ax - 18 * u, ay - 18 * u, ax + 18 * u, ay + 18 * u), outline=WHITE, width=round(5 * u))
        d.line((ax, ay - 10 * u, ax, ay, ax + 9 * u, ay + 6 * u), fill=WHITE, width=round(5 * u))


def save(im: Image.Image, key: str) -> str:
    os.makedirs(OUT, exist_ok=True)
    p = os.path.join(OUT, key + ".png")
    small = im.resize((W // S, H // S), Image.LANCZOS).convert("P", palette=Image.ADAPTIVE, colors=256)
    small.save(p, optimize=True)
    if os.path.getsize(p) > 300_000:
        im.resize((W // S, H // S), Image.LANCZOS).save(p[:-4] + ".jpg", quality=88, optimize=True)
        os.remove(p)
        p = p[:-4] + ".jpg"
    return p


# -- the cards -------------------------------------------------------------------------------------
def card(key, eyebrow, title, sub, icon, accent=None, tags=None):
    im, d = canvas()
    logo(im, 64, 44)
    y = text_block(d, eyebrow, title, sub)
    if tags:
        chips(d, tags, y + 18)
    cx, cy, u = medallion(im, d, accent=bool(accent))
    icon(d, cx, cy, u)
    if accent:
        accent_icon(d, accent, cx, cy, u)
    footer(d)
    return save(im, key)


def card_start():
    im, d = canvas()
    logo(im, 64, 44)
    y = text_block(d, "India's salon business exchange", "Welcome to Salon Shastra",
                   "Sell your salon, invest in one, learn the craft or find your next salon job — "
                   "pick what you need below.", width=560)
    tiles = [("Sell my salon", ic_store), ("Invest & own", ic_growth), ("Academy", ic_cap), ("Salon jobs", ic_briefcase)]
    x0, y0, tw, th, g = 690, 118, 220, 196, 22
    for i, (label, ic) in enumerate(tiles):
        x, yy = (x0 + (i % 2) * (tw + g)) * S, (y0 + (i // 2) * (th + g)) * S
        sh = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        ImageDraw.Draw(sh).rounded_rectangle((x, yy + 10 * S, x + tw * S, yy + th * S + 10 * S), radius=22 * S,
                                             fill=(137, 56, 21, 45))
        sh = sh.filter(ImageFilter.GaussianBlur(14 * S))
        im.paste(sh, (0, 0), sh)
        d.rounded_rectangle((x, yy, x + tw * S, yy + th * S), radius=22 * S, fill=BRAND if i % 3 == 0 else DARK)
        ic(d, x + tw * S / 2, yy + 78 * S, 0.62 * S)
        d.text((x + tw * S / 2, yy + 160 * S), label, font=head(22, 700), fill=WHITE, anchor="mm")
    footer(d)
    return save(im, "start")


def card_seller_how():
    im, d = canvas()
    logo(im, 64, 44)
    text_block(d, "Selling with Salon Shastra", "How selling your salon works",
               "Confidential from the first message to the final handover.", width=1000)
    steps = [("1", "Share details", "A private form — your salon's name is never shown"),
             ("2", "Valuation & checks", "We value it and verify the documents"),
             ("3", "Verified buyers", "Serious, checked buyers only — you decide")]
    x0, y0, cw, g = 64, 352, 340, 26
    for i, (n, t, s) in enumerate(steps):
        x = (x0 + i * (cw + g)) * S
        y = y0 * S
        d.rounded_rectangle((x, y, x + cw * S, y + 196 * S), radius=22 * S, fill=WHITE, outline=SOFT, width=2 * S)
        d.ellipse((x + 24 * S, y + 24 * S, x + 84 * S, y + 84 * S), fill=BRAND)
        d.text((x + 54 * S, y + 54 * S), n, font=head(30, 800), fill=WHITE, anchor="mm")
        d.text((x + 100 * S, y + 40 * S), t, font=head(21, 700), fill=INK)
        yy = y + 104 * S
        for ln in wrap(d, s, body(20, 400), (cw - 48) * S):
            d.text((x + 24 * S, yy), ln, font=body(20, 400), fill=MUTED)
            yy += 30 * S
        if i < 2:
            ax = x + cw * S + 4 * S
            d.polygon((ax, y + 86 * S, ax + 18 * S, y + 98 * S, ax, y + 110 * S), fill=BRAND)
    footer(d)
    return save(im, "seller_how")


def card_seminar():
    im, d = canvas()
    logo(im, 64, 44)
    y = text_block(d, "Hands-on seminar · Hyderabad", "Mummy Mask Facial, EMS Microcurrent & Dark Circles",
                   "Learn the latest skin treatments, live. Zion One Stop Solution, Manikonda.", width=640, top=140)
    chips(d, ["Mummy mask facial", "EMS microcurrent fingers", "Dark circles treatment"], y + 14)
    cx, cy, u = medallion(im, d, cy=290, accent=False)
    ic_glow(d, cx, cy, u)
    # the fee, as a badge on the medallion
    bx, by = cx + 120 * S, cy + 150 * S
    d.rounded_rectangle((bx - 118 * S, by - 44 * S, bx + 118 * S, by + 44 * S), radius=44 * S, fill=DARK,
                        outline=TINT, width=6 * S)
    d.text((bx, by - 2 * S), "Fee ₹499", font=head(32, 800), fill=WHITE, anchor="mm")
    footer(d)
    d.text((W - 64 * S, H - 52 * S), "Call / WhatsApp 78939 30002", font=body(22, 600), fill=DARK, anchor="ra")
    return save(im, "seminar_info")


def all_cards() -> list[str]:
    out = [card_start()]   # seminar_info: the partner's own flyer (seminar_info.jpg), not drawn here
    out.append(card("seller_menu", "For salon owners", "Sell your salon — confidentially",
                    "Sell, bring in a partner or get a free valuation. Your salon's name is never shared without "
                    "your OK.", lambda d, x, y, u: ic_store(d, x, y, u), accent="lock",
                    tags=["Free valuation", "Verified buyers", "100% confidential"]))
    out.append(card_seller_how())
    out.append(card("buyer_menu", "For investors", "Own a profitable salon",
                    "We find the location, set it up, hire and train the team — and run it with you.",
                    ic_growth, accent="rupee", tags=["Location", "Set-up", "Team & training", "Run together"]))
    out.append(card("academy_menu", "Salon Shastra Academy", "Learn the craft. Start your career.",
                    "Hands-on training in hair, barbering, colour, skin and nails — with placement support.",
                    ic_cap, accent="scissors"))
    out.append(card("academy_courses", "Academy courses", "Courses that get you salon-ready",
                    "Practical batches with real clients and placement support.", ic_scissors, accent="star",
                    tags=["Hairdressing", "Barbering", "Hair colour", "Skin & beauty", "Nail art"]))
    out.append(card("job_menu", "Salon jobs", "Your next salon job starts here",
                    "We place stylists, barbers, beauticians and managers in good salons across the city.",
                    ic_briefcase, accent="scissors", tags=["Stylist", "Barber", "Beautician", "Salon manager"]))
    out.append(card("details_thanks", "Thank you", "We've got your details",
                    "Your Salon Shastra advisor will call you soon. You can also call or WhatsApp them any time.",
                    ic_check))
    out.append(card("callback_booked", "Call-back booked", "Your advisor will call you shortly",
                    "Between 9 am and 9 pm. Keep your phone close — or reach your advisor directly.",
                    ic_phone, accent="check"))
    out.append(card("after_hours", "We're away for now", "We're back at 9 am",
                    "Thank you for your message. Your advisor will get back to you first thing in the morning.",
                    ic_moon, accent="clock"))
    return out


if __name__ == "__main__":
    for p in all_cards():
        print(os.path.relpath(p), os.path.getsize(p) // 1024, "KB")
    sys.exit(0)
