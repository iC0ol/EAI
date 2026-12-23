"""Draw an outcome grid from the audited CSV. No simulator or model imports."""
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
from matplotlib import pyplot as plt
from matplotlib.font_manager import FontProperties
from matplotlib.patches import FancyBboxPatch

from summarize import HERE, CASES, parse, read_csv

INK, DIM, RULE = "#132f42", "#486576", "#dce4e6"
COLORS = {"稳": ("#d6efe8", "#006453"), "未": ("#ffebbc", "#805100"),
          "碰": ("#fae2dd", "#943d32"), "失": ("#e1e6ed", "#35465a")}
LABELS = [("S0", "本侧", "关闭"), ("X0", "对侧", "关闭"),
          ("SS", "本侧", "本侧"), ("XS", "对侧", "本侧"),
          ("SX", "本侧", "对侧"), ("XX", "对侧", "对侧")]


def render(rows):
    fig = plt.figure(figsize=(12.2, 8.0), facecolor="#fafbf9")
    fonts = [FontProperties(fname=str(Path("/usr/share/fonts/opentype/noto") / f"NotoSansCJK-{w}.ttc"))
             for w in ("Regular", "Bold")]

    def text(x, y, label, size=10, color=INK, bold=False, align="center"):
        fig.text(x, y, label, ha=align, va="center", color=color, fontsize=size,
                 fontproperties=fonts[int(bold)])

    def rect(x, y, w, height, fill, rounding=.004):
        fig.add_artist(FancyBboxPatch((x - w/2, y - height/2), w, height,
                       boxstyle=f"round,pad=0,rounding_size={rounding}",
                       fc=fill, ec="none", transform=fig.transFigure))

    text(.034, .954, "同样在 150 毫秒重看，谁用对了画面？", 19, bold=True, align="left")
    text(.035, .901, "每列固定一个物理世界。竖着比较六种输入，只有这一次查询允许交换画面。", 11, DIM, align="left")
    for x, symbol, label in [(.631, "稳", "放稳"), (.732, "未", "达标未放稳"), (.884, "碰", "碰门")]:
        bg, fg = COLORS[symbol]
        rect(x, .952, .029, .036, bg)
        text(x, .952, symbol, 9, fg, True)
        text(x + .021, .952, label, 9.4, DIM, align="left")
    for top, b in ((.84, "J"), (.437, "L")):
        rect(.5, top + .027, .931, .0017, RULE, 0.)
        text(.051, top - .005, b, 13, bold=True)
        for x, title in ((.121, "模型"), (.19, "纠偏"), (.862, "达标"), (.939, "放稳")):
            text(x, top - .005, title, 10.1, bold=True)
        def xpos(j):
            return .266 + .0464 * j + .007 * (j//2)
        for j, (i, s) in enumerate(CASES):
            text(xpos(j), top - .005, f"{i}{'左' if s < 0 else '右'}", 8.6, DIM, bold=True)
        for row, (a, m, c) in enumerate(LABELS):
            y = top - .056 - .048 * row - .012 * (row//2)
            text(.051, y, a, 9.5, DIM, True)
            text(.121, y, m, 10)
            text(.19, y, c, 10, "#006453" if c == "本侧" else DIM, c == "本侧")
            g = p = 0
            for j, (i, s) in enumerate(CASES):
                r = rows[b, i, s, a]
                g += r["goal"]
                p += r["physical"]
                mark = "稳" if r["physical"] else "未" if r["goal"] else "碰" if r["hit_ms"] else "失"
                bg, fg = COLORS[mark]
                rect(xpos(j), y, .0427, .0414, bg)
                text(xpos(j), y, mark, 9.2, fg, bold=True)
            text(.862, y, f"{g}/12", 10.4, DIM)
            text(.939, y, f"{p}/12", 10.6, INK, True)
    rect(.5, .072, .931, .0017, RULE, 0.)
    text(.035, .04, "达标要求无碰、合规通过并触发任务目标。放稳再检查其后两秒。J、L 共用六个开发初态，只改变采样键。", 9.6, DIM, align="left")
    fig.savefig(HERE / "outcomes.png", dpi=155)
    plt.close(fig)


if __name__ == "__main__":
    render(parse(read_csv()))
