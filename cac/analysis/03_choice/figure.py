"""Publication overview from the exported table. No simulation imports."""
from pathlib import Path
import matplotlib
matplotlib.use("Agg")
from matplotlib import pyplot as plt
from matplotlib.font_manager import FontProperties
from matplotlib.patches import FancyBboxPatch
from matplotlib.colors import LinearSegmentedColormap

from score import HERE, NAMES, parse, read_csv, summarize

ROWS = ("平稳", "仅门动", "仅手偏", "同向", "反向", "全部")
LABELS = ("C  继续", "R  重规划", "P  追门", "T  选一项", "E  合并偏差", "B  重规划＋追门")
DARK = "#143349"
DIM = "#476376"
GREEN = "#00624e"
RULE = "#d2dedd"
BG = "#fafbf9"
CJK = Path("/usr/share/fonts/opentype/noto")
FONT = [FontProperties(fname=str(CJK/f"NotoSansCJK-{w}.ttc")) for w in ("Regular", "Bold")]
SCALE = LinearSegmentedColormap.from_list("ratio", ["#f6e3d4","#eff1e4","#aedfcf","#247764"])


def draw(result):
    fig = plt.figure(figsize=(12.4, 9.3), facecolor=BG)
    def text(x, y, msg, size=10, color=DARK, bold=False, left=False):
        fig.text(x, y, msg, fontproperties=FONT[int(bold)], fontsize=size, color=color,
                 va="center", ha="left" if left else "center")
    def box(x,y,w,h,c,rad=.004):
        fig.add_artist(FancyBboxPatch((x-w/2,y-h/2),w,h,boxstyle=f"round,pad=0,rounding_size={rad}",
                                      fc=c, ec="none", transform=fig.transFigure))
    text(.035,.958,"门在动，手也偏了，哪种选择能把书放稳？",19,bold=True,left=True)
    text(.035,.912,"同一初态从第 3 步后分叉。每格为放稳数 / 总数，底色越深代表比例越高。提前碰门仍算失败。",11,DIM,left=True)
    for top,b in ((.853,"J"),(.454,"L")):
        box(.5,top+.024,.93,.0014,RULE,0.)
        text(.045,top-.004,b+" 组",12,GREEN,True,True)
        text(.153,top-.004,"可选 / 总数",9.2,DIM,True)
        for j,title in enumerate(LABELS):
            text(.277+j*.122,top-.004,title,10,DARK,True)
        for n,g in enumerate((*NAMES,"all")):
            y=top-.051-.048*n-(.009 if n==5 else 0)
            line=result[b][g]
            items=line["arms"]
            text(.045,y,ROWS[n],10.4,DARK,n==5,True)
            text(.153,y,f"{line['eligible']} / {items['C']['n']}",10,DIM)
            for j,a in enumerate("CRPTEB"):
                x=.277+j*.122
                p,total=items[a]["physical"],items[a]["n"]
                ratio=p/total
                box(x,y,.112,.041,SCALE(ratio))
                text(x,y,f"{p} / {total}",10.2,"#ffffff" if ratio>.86 else DARK,True)
        text(.045,top-.347,"150 ms 查询次数",9.5,DIM,True,True)
        for j,a in enumerate("CRPTEB"):
            text(.277+j*.122,top-.347,str(result[b]["all"]["arms"][a]["query"]),10,DIM,True)
    box(.5,.078,.93,.0014,RULE,0.)
    text(.035,.054,"T 在 C、R、P 中按事先规则选一项。E 用本体误差抵消一部分视觉修正。R、B 在可选时都额外调用一次模型。",9.6,DIM,left=True)
    text(.035,.025,"J、L 共用六个初态。每组 54 种情形，静止且无执行偏差的平稳组只有 6 种。可选数指到 150 ms 尚未终止的情形。",9.6,DIM,left=True)
    fig.savefig(HERE/"conditions.png",dpi=148)
    plt.close(fig)


if __name__ == "__main__":
    draw(summarize(parse(read_csv())))
