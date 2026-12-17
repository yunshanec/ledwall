from PIL import Image, ImageDraw, ImageFont

S = 2
W, H = 1700, 1080
img = Image.new("RGB", (W*S, H*S), "white")
d = ImageDraw.Draw(img)

def F(sz, bold=False):
    p = r"C:\Windows\Fonts\msyhbd.ttc" if bold else r"C:\Windows\Fonts\msyh.ttc"
    return ImageFont.truetype(p, sz*S)

def txt(x, y, s, sz=26, col=(20,20,20), bold=False, anchor="la"):
    d.text((x*S, y*S), s, font=F(sz, bold), fill=col, anchor=anchor)

def box(x1, y1, x2, y2, col=(60,60,60), w=3, fill=(250,251,252), dash=False):
    if dash:
        # crude dashed border
        for x in range(int(x1), int(x2), 16):
            d.line([x*S, y1*S, min(x+8, x2)*S, y1*S], fill=col, width=w*S)
            d.line([x*S, y2*S, min(x+8, x2)*S, y2*S], fill=col, width=w*S)
        for y in range(int(y1), int(y2), 16):
            d.line([x1*S, y*S, x1*S, min(y+8, y2)*S], fill=col, width=w*S)
            d.line([x2*S, y*S, x2*S, min(y+8, y2)*S], fill=col, width=w*S)
    else:
        d.rectangle([x1*S, y1*S, x2*S, y2*S], outline=col, width=w*S, fill=fill)

def arrow(x1, y1, x2, y2, col=(30,30,30), w=4):
    d.line([x1*S, y1*S, x2*S, y2*S], fill=col, width=w*S)
    # 箭头
    import math
    ang = math.atan2(y2-y1, x2-x1)
    L = 16
    for da in (2.6, -2.6):
        d.line([x2*S, y2*S, (x2 - L*math.cos(ang+da))*S, (y2 - L*math.sin(ang+da))*S],
               fill=col, width=w*S)

txt(40, 24, "5A-75E V8.2 接线：USB Blaster / 电源 / 网线 / 面板", 34, bold=True)
txt(40, 70, "USB Blaster 的两头：USB 插电脑，10P 排线插板子的 JTAG 焊盘（不是网口）", 22, (90,90,90))

# ---- PC ----
box(50, 300, 300, 470, (70,70,70))
txt(175, 350, "电脑", 28, anchor="mm", bold=True)
txt(175, 400, "USB 口", 22, (90,90,90), anchor="mm")

# ---- USB Blaster ----
box(380, 320, 660, 450, (40,90,170))
txt(520, 365, "USB Blaster", 26, (40,90,170), bold=True, anchor="mm")
txt(520, 405, "10P 排线头在一侧", 20, (90,90,90), anchor="mm")
arrow(305, 385, 375, 385, (40,90,170))
txt(340, 340, "USB 线", 20, (40,90,170), anchor="mm")

# ---- 板子 ----
box(760, 170, 1330, 900, (30,110,60), 4)
txt(1045, 200, "Colorlight 5A-75E V8.2", 26, (30,110,60), bold=True, anchor="mm")

# JTAG 焊盘
box(790, 260, 1010, 420, (150,40,40), 2, (253,245,245))
txt(900, 285, "JTAG 焊盘", 22, (150,40,40), bold=True, anchor="mm")
for i, (px, py, name) in enumerate([
        (830, 330, "J34"), (830, 380, "J33"),
        (940, 330, "J32"), (985, 330, "J30"), (940, 380, "J31"), (985, 380, "J27")]):
    d.ellipse([(px-9)*S, (py-9)*S, (px+9)*S, (py+9)*S], outline=(150,40,40), width=2*S, fill="white")
    txt(px, py+22, name, 16, (150,40,40), anchor="mm")

arrow(665, 385, 785, 385, (40,90,170))
txt(725, 355, "6 根线", 20, (40,90,170), anchor="mm")

# 电源
box(1050, 470, 1310, 560, (200,120,0), 3, (255,248,235))
txt(1180, 500, "5V 电源输入", 24, (200,120,0), bold=True, anchor="mm")
txt(1180, 535, "（按板上丝印 5V/GND）", 18, (120,90,40), anchor="mm")

# RJ45
box(880, 620, 1010, 710, (60,60,180), 3, (245,245,255))
box(1060, 620, 1190, 710, (60,60,180), 3, (245,245,255))
txt(945, 665, "RJ45 ①", 22, (60,60,180), bold=True, anchor="mm")
txt(1125, 665, "RJ45 ②", 22, (60,60,180), bold=True, anchor="mm")
txt(1045, 740, "两个网口：一个是上网口，一个是菊花链下游口", 19, (90,90,90), anchor="mm")
txt(1045, 768, "单卡接路由器：先插 ①，不通再换 ②", 19, (90,90,90), anchor="mm")

# J1
box(800, 780, 940, 860, (120,60,160), 3, (250,245,255))
txt(870, 820, "J1（面板）", 20, (120,60,160), anchor="mm")

# 电源适配器
box(1420, 430, 1660, 560, (200,120,0), 3, (255,248,235))
txt(1540, 480, "5V 电源", 26, (200,120,0), bold=True, anchor="mm")
txt(1540, 520, "≥1A（卡）", 20, (120,90,40), anchor="mm")
arrow(1415, 520, 1315, 520, (200,120,0))

# 路由器
box(430, 640, 760, 780, (60,60,180), 3, (245,245,255))
txt(595, 690, "路由器 / 交换机", 24, (60,60,180), bold=True, anchor="mm")
txt(595, 730, "（和电脑同一个网段）", 19, (90,90,90), anchor="mm")
arrow(875, 665, 765, 665, (60,60,180))

# 面板（未到货）
box(330, 860, 640, 1000, (120,120,120), 3, (250,250,250), dash=True)
txt(485, 905, "LED 面板（未到货）", 22, (110,110,110), anchor="mm")
txt(485, 945, "P2.5 128×64", 19, (110,110,110), anchor="mm")
d.line([(870)*S, (865)*S, (870)*S, (930)*S], fill=(120,60,160), width=3*S)
d.line([(870)*S, (930)*S, (645)*S, (930)*S], fill=(120,60,160), width=3*S)

# 底部说明
txt(40, 1000, "要点：10P 排线接头只接板子 JTAG（6 根线），不能插 RJ45；两个 RJ45 都是网口，单卡插任意一个都行。",
    21, (140,30,30))

img.resize((W, H), Image.LANCZOS).save(r"E:\Project\ledwall\_bench\WIRING-topology.png")
print("ok")
