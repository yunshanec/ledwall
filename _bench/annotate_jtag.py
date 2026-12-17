from PIL import Image, ImageDraw, ImageFont

S = 2
W, H = 1500, 980
img = Image.new("RGB", (W*S, H*S), "white")
d = ImageDraw.Draw(img)
F  = lambda s: ImageFont.truetype(r"C:\Windows\Fonts\msyh.ttc", s*S)
FB = lambda s: ImageFont.truetype(r"C:\Windows\Fonts\msyhbd.ttc", s*S)

def txt(x, y, s, font, col=(0,0,0), anchor="la"):
    d.text((x*S, y*S), s, font=font, fill=col, anchor=anchor)

txt(40, 26, "5A-75E V8.2 → USB Blaster：6 根线", FB(34))
txt(40, 78, "板子焊盘在 U33 右下方（2×2）和左上（1×2），按板上丝印 J27/J30/J31/J32、J33/J34 找。", F(21), (90,90,90))

rows = [
    ("1",  "TCK", "J27", (200,30,30)),
    ("2",  "GND", "J34", (60,60,60)),
    ("3",  "TDO", "J30", (0,140,70)),
    ("4",  "3.3V","J33", (150,0,170)),
    ("5",  "TMS", "J31", (210,110,0)),
    ("9",  "TDI", "J32", (20,80,200)),
]
y0, dy = 170, 110
for i, (pin, sig, pad, col) in enumerate(rows):
    y = y0 + i*dy
    # 板子焊盘
    d.ellipse([(320-26)*S, (y-26)*S, (320+26)*S, (y+26)*S], outline=col, width=6*S, fill=(252,252,252))
    txt(286, y, pad, FB(27), col, "rm")
    txt(430, y-26, sig, FB(27), col)
    # 连线
    d.line([346*S, y*S, 960*S, y*S], fill=col, width=4*S)
    # 10P 引脚
    d.rectangle([960*S, (y-34)*S, 1060*S, (y+34)*S], outline=col, width=3*S, fill=(250,250,250))
    txt(1010, y, pin, FB(28), col)

# 未使用的引脚
for pin, y in (("6", 170+6*dy-60), ("7", 170+6*dy+20), ("8", 170+7*dy-40)):
    pass
txt(1130, 170, "10P 排线", FB(26), (40,40,40))
txt(1130, 210, "6 / 7 / 8", F(24), (150,150,150))
txt(1130, 244, "空着不接", F(24), (150,150,150))
txt(1130, 170, "", F(20))

txt(40, 802, "2/10 都是 GND，任选一个；焊两根本更稳。", F(23), (60,60,60))
txt(40, 842, "4 脚 VCC(TRGT) 接 3.3V 只做电平参考 —— 绝对不能接 5V。", F(23), (140,30,30))
txt(40, 882, "接错不会烧板（都是 3.3V 逻辑），只是扫不到链；扫不到先对调 TDI/TDO。", F(23), (90,90,90))

img.resize((W, H), Image.LANCZOS).save(r"E:\Project\ledwall\_bench\WIRING-jtag.png")
print("ok")

