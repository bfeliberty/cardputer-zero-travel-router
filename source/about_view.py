"""320 x 170 About screen and build identity."""

from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageDraw

from core import VERSION, DEBIAN_VERSION
from style_ui import glyph

APP_NAME = 'Travel Router'
REVISION_DATE = "2026-12-17"
CREDIT = "Created by: Brian Feliberty"


@lru_cache(maxsize=1)
def chatgpt_mark():
    with Image.open(Path(__file__).with_name("chatgpt-mark.png")) as image:
        mark = image.convert("RGBA")
    mark.thumbnail((110, 34), Image.Resampling.LANCZOS)
    return mark


def about_frame(background, ink, accent, title_font, body_font, small_font):
    frame = Image.new("RGB", (320,170), background)
    draw = ImageDraw.Draw(frame)
    symbol={"Travel Router":"router","ZeroWifi":"wifi","ZeroKM":"keyboard"}[APP_NAME]
    glyph(draw,symbol,17,13,accent)
    draw.text((35,13),"About",font=body_font,fill=ink,anchor="lm")
    draw.text((309,13),"Settings",font=small_font,fill=accent,anchor="rm")
    draw.line((7,26,312,26),fill=accent)
    draw.text((13,46),APP_NAME,font=title_font,fill=accent,anchor="lm")
    draw.text((13,74),"Version "+VERSION+"    Debian "+DEBIAN_VERSION,font=body_font,fill=ink,anchor="lm")
    draw.text((13,96),"Revised "+REVISION_DATE,font=small_font,fill=ink,anchor="lm")
    draw.text((13,127),CREDIT,font=small_font,fill=ink,anchor="lm")
    mark=chatgpt_mark()
    frame.paste(mark,(309-mark.width,31),mark)
    draw.line((7,147,312,147),fill=accent)
    draw.text((158,159),"ESC",font=small_font,fill=accent,anchor="rm")
    draw.text((162,159),"Back",font=small_font,fill=ink,anchor="lm")
    return frame
