"""Build a self-contained Chinese case explorer. It only reads the audited export."""
import json
from summarize import HERE, CASES, ARMS, parse, read_csv, shift
from supplement import review


def payload(rows):
    samples = []
    for b in "JL":
        for i, s in CASES:
            for a in ARMS:
                x = rows[b, i, s, a]
                ref = rows[b, i, s, "S0"]
                motion = shift(x, ref) if (x["hit_ms"] or 999) > 200 else None
                samples.append(dict(b=b, i=i, s=s, a=a, m=x["model_view"], c=x["cue"],
                                    hit=x["hit_ms"], goal=x["goal"], ok=x["physical"],
                                    goalStep=x["goal_at"], drift=x["drift"], release=x["released"],
                                    book=round(motion["book_mm"], 4) if motion else None))
    return dict(rows=samples, extra=review(rows))


TEMPLATE = r"""<!doctype html>
<html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>CAC 讲解 02 · 交换画面，看看哪一步改变了</title>
<style>
:root{--ink:#143246;--mid:#475e6c;--line:#d7e0e1;--green:#07634e;--soft:#e1f3ed}
*{box-sizing:border-box}body{margin:0;background:#f5f6f2;color:var(--ink);font:16px/1.65 system-ui,"Noto Sans CJK SC",sans-serif}
main{width:min(1040px,94%);margin:30px auto 60px}header,section{margin-bottom:20px}h1,h2,p{margin:0 0 9px}h1{font-size:clamp(25px,4vw,36px);letter-spacing:-.03em}h2{font-size:20px}
small,.muted{color:var(--mid)}.kicker{font-size:13px;font-weight:700;letter-spacing:.08em;color:var(--green)}
section{padding:20px 24px;border:1px solid var(--line);border-radius:15px;background:white}
.bar,.stats{display:flex;flex-wrap:wrap;gap:12px;align-items:center}.bar{margin:15px 0 20px}
label,button,select{font:inherit}label{display:flex;align-items:center;gap:9px}button,select{border:1px solid #a9bdc5;border-radius:7px;background:#fff;padding:6px 12px;color:var(--ink);cursor:pointer}
button:hover,select:hover{background:var(--soft)}button:focus-visible,select:focus-visible{outline:3px solid #057464;outline-offset:2px}
.stats{align-items:stretch;margin:12px 0}.stats>div{flex:1;min-width:150px;background:#f2f6f7;padding:11px 15px;border-radius:9px}
.stats b{display:block;font-size:20px}#explain{border-left:3px solid #278470;background:#f2f8f5;padding:11px 15px;margin:12px 0 18px}
table{min-width:570px;width:100%;text-align:left;border-collapse:collapse;font-variant-numeric:tabular-nums}td,th{padding:8px;border-bottom:1px solid #e1e7e8;white-space:nowrap}
th{font-size:14px;color:var(--mid);font-weight:600}.scroll{overflow-x:auto;margin-bottom:8px}
tr.active{background:#edf7f4}tr.active button{color:white;background:var(--green);border-color:var(--green)}
td button{padding:3px 9px;min-width:58px;font-weight:600}
.good,.bad,.partial{font-weight:650}.good{color:#006453}.bad{color:#963527}.partial{color:#875800}
details{margin-top:16px;color:var(--mid)}summary{cursor:pointer;font-weight:650;color:var(--ink)}
footer{font-size:14px;color:var(--mid)}a{color:#126353}
@media(max-width:680px){section{padding:14px}.stats>div{min-width:130px;padding:10px}.stats b{font-size:16px}body{font-size:15px}.bar{gap:9px}td,th{padding:6px}
.scroll::before{content:"向左滑动表格可看全部结果 →";font-size:13px;color:var(--mid);display:block;margin:6px 0}
tr>:first-child{position:sticky;left:0;background:white;box-shadow:1px 0 var(--line)}tr.active>:first-child{background:#edf7f4}}
</style>
<main>
<header><div class="kicker">CAC　 /　 讲解 02　 /　 搬书过门</div>
<h1>交换画面，保持门向不变</h1>
<p class="muted">先看 J 组的 39 右。把模型画面从本侧换到对侧，再打开本侧纠偏。哪一步改变了过门，哪一步改变了放稳？</p></header>
<section><h2>01　固定物理世界，切换 150 毫秒时的输入</h2>
<div class="bar">
<label>采样键<select id="batch"><option>J</option><option>L</option></select></label>
<label>初态<select id="init"><option>36</option><option>37</option><option>38</option><option selected>39</option><option>40</option><option>41</option></select></label>
<label>实际门向<select id="world"><option value="1">向右</option><option value="-1">向左</option></select></label>
<button id="reset">回到 39 右</button></div>
<p>前三步一样。第 4 步前，模型接收外相机和腕相机。纠偏规则比较首帧与当前外相机，只修改四步平移。点击下表编号，查看一个分支。</p>
<div id="stats" class="stats" aria-live="polite"></div><div id="explain"></div>
<div class="scroll"><table><thead><tr><th>切换</th><th>模型看到</th><th>纠偏看到</th><th>200 ms 书心差</th><th>首次碰门</th><th>最终结局</th></tr></thead><tbody id="rows"></tbody></table></div>
<small>书心差以本局 S0 为基准，正值表示沿实际门向多移动。已经碰撞的运动不再比较。X 取自同一初态的反向世界，仅供诊断。</small>
<details><summary>怎样读编号和时间？</summary>
<p>S 表示真实画面，X 表示反方向的画面，0 表示不开纠偏。第一个位置给模型，第二个给纠偏。交换只发生一次。第 500 毫秒起模型恢复看本世界的新画面。提前碰门立即记失败。</p>
<p>放稳需要先无碰合规触发目标，再继续两秒。最后半秒检查书的位置、脱手、支撑和稳定性。最大漂移不超过 2 mm 只是其中一项。</p></details></section>
<section><h2>02　如果必须提前选好一个方向呢？</h2>
<p>模型始终看真图。每一行只选一种纠偏方式，同时应付左、右两个未来。比较最后两列，看看先知道结局的固定选择能拿几分。</p>
<div class="scroll"><table><thead><tr><th>初态</th><th>总向左</th><th>关闭</th><th>总向右</th><th>三选一最高</th><th>按真实画面</th></tr></thead><tbody id="limits"></tbody></table></div>
<p id="note"></p><small>逐行挑最好相当于在六个初态上检查全部 3⁶ = 729 种分配。每行分母为 2。这个上限只适用于这三种选择。</small></section>
<footer>本页只浏览已保存的 144 条结果，无需联网或启动模拟器。J 与 L 共享六个开发初态。　<a href="README.md">研究报告</a>　<a href="runs.csv">逐条数据</a>　<a href="experiment.py">执行代码</a></footer>
</main>
<script id="cases" type="application/json">__DATA__</script>
<script>
const data=JSON.parse(document.getElementById('cases').textContent);
const el=id=>document.getElementById(id);
const side=s=>s===1?'向右':s===-1?'向左':'关闭';
const label=r=>r.ok?'放稳':r.goal?'达标未放稳':'碰门';
const cls=r=>r.ok?'good':r.goal?'partial':'bad';
const mm=x=>x===null?'碰撞后不计':(x>0?'+':'')+x.toFixed(3)+' mm';
let selected='S0';
function render(){
  const b=el('batch').value,i=Number(el('init').value),s=Number(el('world').value);
  const group=data.rows.filter(r=>r.b===b && r.i===i && r.s===s);
  const cur=group.find(r=>r.a===selected);
  const tile=(k,v)=>'<div><small>'+k+'</small><b>'+v+'</b></div>';
  el('stats').innerHTML=tile('真实门向',i+' '+side(s))+tile('当前方案',cur.a+' · '+label(cur))+tile('书心差',mm(cur.book))+tile('末半秒最大漂移',cur.goal?cur.drift+' mm':'未到放置');
  const timing=cur.hit?'在 '+cur.hit+' 毫秒碰门。':'第 '+cur.goalStep+' 步触发了目标。'+(cur.ok?'随后通过放稳检查。':'随后未通过放稳检查。'+(cur.release==='0'?'最后半秒仍有手或机械臂接触。':''));
  el('explain').textContent='模型看到门'+side(cur.m)+'。'+(cur.c?'纠偏规则让书'+side(cur.c)+'调整。':'没有附加纠偏。')+timing;
  const order=['S0','X0','SS','XS','SX','XX'];
  el('rows').innerHTML=order.map(a=>{
    const r=group.find(x=>x.a===a);
    return '<tr class="'+(a===selected?'active':'')+'"><td><button data-arm="'+a+'" aria-pressed="'+(a===selected)+'">'+a+'</button></td><td>'+side(r.m)+'</td><td>'+side(r.c)+'</td><td>'+mm(r.book)+'</td><td>'+(r.hit?r.hit+' ms':'无')+'</td><td class="'+cls(r)+'">'+label(r)+'</td></tr>';
  }).join('');
  const bound=data.extra[b];let total=[0,0,0,0,0];
  el('limits').innerHTML=Object.entries(bound.fixed_left_off_right).map(([n,v])=>{
    const fresh=data.rows.filter(r=>r.b===b && r.i===Number(n) && r.a==='SS').reduce((a,r)=>a+r.ok,0);
    const vals=v.concat([Math.max(...v),fresh]);
    vals.forEach((t,j)=>total[j]+=t);
    return '<tr class="'+(Number(n)===i?'active':'')+'"><td>'+n+'</td>'+vals.map(t=>'<td>'+t+'/2</td>').join('')+'</tr>';
  }).join('')+'<tr><th>合计</th>'+total.map(t=>'<th>'+t+'/12</th>').join('')+'</tr>';
  el('note').textContent=b+' 组即使每一行都提前挑到最好，也只能放稳 '+total[3]+' 次。按画面纠偏放稳 '+total[4]+' 次，多了 '+(total[4]-total[3])+' 次。';
}
for(const id of ['batch','init','world'])el(id).onchange=render;
el('rows').onclick=e=>{const a=e.target.dataset.arm;if(a){selected=a;render();el('rows').querySelector('[data-arm="'+a+'"]').focus({preventScroll:true})}};
el('reset').onclick=()=>{el('batch').value='J';el('init').value='39';el('world').value='1';selected='S0';render()};
render();
</script></html>"""


def build():
    data = json.dumps(payload(parse(read_csv())), ensure_ascii=False, separators=(",", ":"))
    return TEMPLATE.replace("__DATA__", data) + "\n"


if __name__ == "__main__":
    (HERE / "lesson.html").write_text(build(), encoding="utf-8")
