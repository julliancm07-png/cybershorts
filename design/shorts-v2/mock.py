import sys, subprocess
sys.path.insert(0, "/home/claude/cs-repo")
from cybershorts import recap_scenes as S
W, H = 1080, 1920
th = S.theme(None)
HDR = ("[Script Info]\nScriptType: v4.00+\nPlayResX: 1080\nPlayResY: 1920\nWrapStyle: 2\nScaledBorderAndShadow: yes\n\n"
       "[V4+ Styles]\nFormat: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
       "Style: Default,DejaVu Sans,40,&H00FFFFFF,&H00FFFFFF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,0,0,7,0,0,0,1\n\n"
       "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n")
WHITE, YEL, BLACK = "&HFFFFFF&", "&H0AD6FF&", "&H000000&"
RED, AMB, GRN, DIM = "&H3B30FF&", "&H00A5FF&", "&H58D130&", "&H5A4436&"

def cap(words, hi, s, e):
    t = " ".join((r"{\c%s}%s{\c%s}" % (YEL, w, WHITE)) if i == hi else w for i, w in enumerate(words))
    return [S.ev(30, s, e, r"{\an5\pos(540,1480)\fs74\b1\bord7\3c&H000000&\c&HFFFFFF&\fnDejaVu Sans}" + t.upper())]

def badge(text, s, e):
    w = 40 + len(text) * 30
    return [S.rr(540 - w / 2, 150, w, 84, 42, "&H3B30FF&", s, e, layer=10),
            S.tx(540, 192, text, 44, WHITE, s, e, an=5, layer=11)]

def meter(level, s, e, label):
    out = [S.rr(90, 380, 900, 560, 36, "&H26160F&", s, e, alpha="&H18&", layer=5),
           S.tx(540, 450, "SHOULD YOU WORRY?", 64, WHITE, s, e, an=5, layer=7)]
    cols = [GRN, GRN, AMB, RED, RED]
    for i in range(5):
        x = 150 + i * 160
        on = i < level
        out.append(S.rr(x, 540, 140, 150, 20, cols[level - 1] if on else DIM, s + 0.15 * i, e,
                        extra=r"\fad(120,0)\t(%d,%d,\fscx115\fscy115)\t(%d,%d,\fscx100\fscy100)" % (150*i, 150*i+120, 150*i+120, 150*i+240) if on else "", layer=6))
    out.append(S.tx(540, 760, f"{level}/5", 120, cols[level - 1], s + 0.8, e, an=5, layer=7))
    out.append(S.tx(540, 870, label, 46, "&HDDDDDD&", s + 1.0, e, an=5, layer=7))
    out += [S.rr(90, 990, 900, 300, 36, "&H1E3A14&", s + 1.2, e, layer=5, extra=r"\fad(200,0)"),
            S.tx(150, 1040, "DO THIS", 44, GRN, s + 1.2, e, an=7, layer=7),
            S.tx(150, 1110, "Delete the text. Pay tolls only", 50, WHITE, s + 1.3, e, an=7, layer=7),
            S.tx(150, 1180, "on the official toll site.", 50, WHITE, s + 1.3, e, an=7, layer=7)]
    return out

def frame(name, events, t, bg="foot"):
    open(f"{name}.ass", "w").write(HDR + "\n".join(x for x in events if x) + "\n")
    src = ["-i", "foot.mp4"] if bg == "foot" else ["-f", "lavfi", "-i", "color=c=0x0B0F1A:s=1080x1920:r=30:d=12"]
    subprocess.run(["ffmpeg", "-v", "error", "-y", *src, "-vf", f"ass={name}.ass", "-ss", str(t), "-frames:v", "1", f"{name}.png"], check=True)

E = 12
# 1 hook: footage, badge, huge hook, caption
hook = [S.ev(20, 0, E, r"{\an5\pos(540,620)\fs118\b1\bord9\3c&H000000&\c&H0AD6FF&\fnDejaVu Sans\fad(80,0)\t(0,160,\fscx112\fscy112)\t(160,300,\fscx100\fscy100)}FAKE TOLL\NTEXTS ARE BACK")]
frame("1_hook", badge("SCAM OF THE WEEK #4", 0, E) + hook + cap(["got", "a", "text", "about"], 2, 0, E), 0.6)
# 2 scam phone scene, vertical layout: big phone centred, red flags pop in below
def vscam(s, e):
    o = [S.rr(270, 290, 540, 64, 32, "&H2F2FD0&", s, e, layer=6),
         S.tx(540, 322, "EXAMPLE SCAM MESSAGE", 30, WHITE, s, e, an=5, layer=7),
         S.rr(190, 380, 700, 760, 60, "&H0A0705&", s, e, layer=4, extra=r"\bord4\3c&H5A4436&"),
         S.rr(480, 405, 120, 14, 7, "&H5A4436&", s, e, layer=5),
         S.tx(540, 470, "Toll Services", 40, WHITE, s, e, an=5, layer=6),
         S.rr(230, 520, 620, 3, 1, "&H3A2C24&", s, e, layer=5),
         S.rr(230, 560, 560, 330, 34, "&H3A2516&", s + 0.3, e, layer=5, extra=r"\fad(200,0)\t(0,200,\fscx104\fscy104)\t(200,320,\fscx100\fscy100)")]
    for i, line in enumerate(["Final notice: you owe", "$4.15 in unpaid tolls.", "Pay today to avoid a", "$50 late fee:"]):
        o.append(S.tx(265, 595 + i * 62, line, 44, WHITE, s + 0.3, e, an=7, layer=6, bold=0))
    o.append(S.rr(560, 788, 200, 46, 8, "&H3B30FF&", s + 0.3, e, layer=6))
    for i, f in enumerate(["Urgent deadline", "Tiny amount", "Strange link"]):
        y = 1170 + i * 0  # one row of chips
    chips = [("URGENT", 150), ("TINY AMOUNT", 470), ("WEIRD LINK", 830)]
    for i, (f, cx) in enumerate(chips):
        st = s + 1.0 + 0.5 * i
        w = 40 + len(f) * 26
        o.append(S.rr(cx - w / 2, 1180, w, 90, 45, "&H3B30FF&", st, e, layer=6, extra=r"\fad(120,0)\t(0,140,\fscx118\fscy118)\t(140,260,\fscx100\fscy100)"))
        o.append(S.tx(cx, 1225, "\u26a0 " + f if False else f, 40, WHITE, st, e, an=5, layer=7))
    return o

frame("2_scam", badge("SCAM OF THE WEEK #4", 0, E) + vscam(0, E) + cap(["it", "says", "you", "owe", "$4.15"], 4, 0, E), 3.2, bg="dark")
# 3 big stat over footage
st = {"type": "stat", "value": "10,000", "label": "fake toll texts reported", "context": "in one week"}
frame("3_stat", badge("SCAM OF THE WEEK #4", 0, E) + S.stat(st, S.Box(60, 420, 960, 760), 0, 3, th) + cap(["reports", "doubled"], 1, 0, E), 2.8)
# 4 worry meter + action
frame("4_worry", badge("SCAM OF THE WEEK #4", 0, E) + meter(3, 0, E, "Common scam · costs you if you click") + cap(["so", "here's", "what", "to", "do"], 4, 0, E), 2.4, bg="dark")
