from PIL import Image, ImageDraw, ImageFont

S = 2
W, H = 1500, 900
img = Image.new("RGB", (W*S, H*S), "white")
d = ImageDraw.Draw(img)

def F(sz, bold=False):
    p = r"C:\Windows\Fonts\msyhbd.ttc" if bold else r"C:\Windows\Fonts\msyh.ttc"
    return ImageFont.truetype(p, sz*S)

def txt(x, y, s, sz=24, col=(20,20,20), bold=False, anchor="la"):
    d.text((x*S, y*S), s, font=F(sz, bold), fill=col, anchor=anchor)

txt(40, 24, "USB Blaster 10P 排线 → 5A-75E JTAG 焊盘", 32, bold=True)
txt(40, 70, "只用 6 根。排线红边是 1 脚，插座缺口对准 1 脚。", 21, (90,90,90))

bx, by, gap = 170, 250, 78
txt(bx + 60, 200, "10P 插座（俯视）", 24, (40,40,40), bold=True, anchor="mm")
pins = {1: (bx, by), 2: (bx + gap, by), 3: (bx, by + gap), 4: (bx + gap, by + gap),
        5: (bx, by + 2*gap), 6: (bx + gap, by + 2*gap), 7: (bx, by + 3*gap),
        8: (bx + gap, by + 3*gap), 9: (bx, by + 4*gap), 10: (bx + gap, by + 4*gap)}
used = {1: (200,30,30), 3: (0,140,70), 5: (210,110,0), 9: (20,80,200), 4: (150,0,170), 2: (60,60,60), 10: (60,60,60)}
for n, (x, y) in pins.items():
    col = used.get(n, (200,200,200))
    d.rectangle([(x-26)*S, (y-26)*S, (x+26)*S, (y+26)*S], outline=col, width=4*S,
                fill=(255,255,255) if n in used else (240,240,240))
    txt(x, y, str(n), 24, col, bold=True, anchor="mm")
txt(bx + gap/2, by + 4*gap + 60, "1 脚在红边一侧", 19, (120,120,120), anchor="mm")

txt(980, 200, "板子焊盘（U33 旁）", 24, (40,40,40), bold=True, anchor="mm")
pads = {
    "J34": (930, 260, (60,60,60)),
    "J33": (930, 360, (150,0,170)),
    "J32": (1000, 500, (20,80,200)),
    "J30": (1120, 500, (0,140,70)),
    "J31": (1000, 620, (210,110,0)),
    "J27": (1120, 620, (200,30,30)),
}
for name, (x, y, col) in pads.items():
    d.ellipse([(x-18)*S, (y-18)*S, (x+18)*S, (y+18)*S], outline=col, width=5*S, fill="white")
    txt(x, y + 34, name, 20, col, bold=True, anchor="mm")

links = [(1, "J27", (200,30,30)), (3, "J30", (0,140,70)), (5, "J31", (210,110,0)),
         (9, "J32", (20,80,200)), (4, "J33", (150,0,170)), (2, "J34", (60,60,60))]
for pin, pad, col in links:
    x1, y1 = pins[pin]
    x2, y2 = pads[pad][0], pads[pad][1]
    d.line([(x1+30)*S, y1*S, (x2-22)*S, y2*S], fill=col, width=4*S)

txt(40, 745, "1 TCK→J27    3 TDO→J30    5 TMS→J31    9 TDI→J32    4 3.3V→J33    2/10 GND→J34",
    23, (30,30,30), bold=True)
txt(40, 800, "6 / 7 / 8 空着不接。VCC(TRGT) 只接 3.3V 做电平参考，绝不能接 5V。",
    21, (140,30,30))
txt(40, 845, "接错信号线不会烧板（都是 3.3V 逻辑），只是扫不到 JTAG 链。",
    20, (100,100,100))

img.resize((W, H), Image.LANCZOS).save(r"E:\Project\ledwall\_bench\WIRING-10p.png")
print("ok")
