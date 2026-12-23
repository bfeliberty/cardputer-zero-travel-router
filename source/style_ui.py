"""Compact Cardputer controls, rendered at the panel's native resolution."""
import math
from PIL import ImageDraw

GOLD = "#ffc773"
TRACK = "#24394a"


def glyph(draw, kind, x, y, color):
    """Draw a compact purpose-specific symbol in a roughly 19 px square."""
    def line(*points, width=2):
        draw.line([(x+a,y+b) for a,b in points],fill=color,width=width)
    if kind == "settings":
        for deg in range(0,360,45):
            a=math.radians(deg)
            line((round(6*math.cos(a)),round(6*math.sin(a))), (round(9*math.cos(a)),round(9*math.sin(a))))
        draw.ellipse((x-6,y-6,x+6,y+6),outline=color,width=2)
        draw.ellipse((x-2,y-2,x+2,y+2),outline=color)
    elif kind == "wired":
        draw.rounded_rectangle((x-5,y-6,x+5,y+3),radius=2,outline=color,width=2)
        draw.rectangle((x-3,y-9,x+3,y-6),outline=color)
        line((0,3),(0,8),(6,8))
    elif kind == "bluetooth":
        line((-6,-5),(5,5),(0,9),(0,-9),(5,-5),(-6,5))
    elif kind == "activity":
        line((-9,2),(-5,2),(-2,-6),(1,7),(4,-1),(9,-1))
    elif kind == "info":
        draw.ellipse((x-8,y-8,x+8,y+8),outline=color,width=2)
        line((0,-1),(0,5))
        draw.ellipse((x-1,y-5,x+1,y-3),fill=color)
    elif kind == "power":
        draw.arc((x-7,y-6,x+7,y+8),-65,245,fill=color,width=2)
        line((0,-9),(0,0))
    elif kind == "router":
        draw.rounded_rectangle((x-9,y+1,x+9,y+8),radius=2,outline=color,width=2)
        line((-6,1),(-7,-7)); line((6,1),(7,-7))
        line((-4,4),(-3,4),width=1)
    elif kind == "keyboard":
        draw.rounded_rectangle((x-9,y-6,x+9,y+6),radius=2,outline=color,width=2)
        for r in (-3,0):
            for c in (-5,-2,1,4):
                draw.point((x+c,y+r),fill=color)
        line((-4,3),(4,3),width=1)
    else:
        for r in (5,9):
            draw.arc((x-r,y+3-r,x+r,y+3+r),220,320,fill=color,width=2)
        draw.ellipse((x-1,y+3,x+1,y+5),fill=color)


def fit(text, font, width):
    text=str(text)
    if font.getlength(text) <= width:
        return text
    while text and font.getlength(text+"…") > width:
        text=text[:-1]
    return text+"…"


def tile(draw, i, label, symbol, selected, panel, focus, edge, accent, ink, font, selected_ink=None):
    x,y=7+155*(i%2),32+39*(i//2)
    draw.rounded_rectangle((x,y,x+150,y+33),radius=7,fill=focus if selected else panel,
                           outline=accent if selected else edge,width=2 if selected else 1)
    lead=(selected_ink or accent) if selected else ink
    glyph(draw,symbol,x+21,y+17,lead)
    draw.text((x+41,y+17),fit(label,font,105),font=font,fill=lead,anchor="lm")


def setting_row(draw, j, label, value, selected, panel, focus, edge, accent, ink, label_font, value_font, selected_ink=None):
    y=30+19*j
    draw.rounded_rectangle((7,y,312,y+17),radius=4,fill=focus if selected else panel,
                           outline=accent if selected else edge,width=1)
    value=fit(value,value_font,146)
    width=277-value_font.getlength(value)
    lead=(selected_ink or accent) if selected else ink
    draw.text((15,y+9),fit(label,label_font,width),fill=lead,font=label_font,anchor="lm")
    draw.text((304,y+9),value,fill=(selected_ink or ink) if selected else ink,font=value_font,anchor="rm")


def exit_footer(image, background, font, progress):
    draw=ImageDraw.Draw(image)
    draw.rectangle((0,148,319,169),fill=background)
    draw.text((9,158),"Keep holding Esc to exit",font=font,fill=GOLD,anchor="lm")
    draw.rounded_rectangle((172,155,309,161),radius=3,fill=TRACK)
    width=max(0,min(138,int(progress*138)))
    if width:
        draw.rounded_rectangle((172,155,171+width,161),radius=min(3,width//2),fill=GOLD)
    return image
