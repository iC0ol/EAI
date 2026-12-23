"""A local HTML reader for audited, paired outcomes. No interpolation or extra simulation."""
import json
from score import HERE, ARMS, CASES, parse, read_csv, group, decision, frontier, tally


def package(data):
    out = {}
    for b in "JL":
        cells = data[b]
        cases = []
        for k in CASES:
            i, g, d = k
            c = cells[k]["C"]
            details = {}
            for a in ARMS:
                r = cells[k][a]
                details[a] = [r["physical"], r["goal"], r["hit_ms"], r["correction"],
                              r["replan"], r["drift"], r["source"], r["total_calls"]]
            cases.append(dict(i=i,g=g,d=d,kind=group(g,d),reached=c["eligible"],cue=c["cue"],
                              before=c["edge0"],now=c["edge3"],
                              error=c["error_m"],choice=decision(c),arms=details))
        out[b] = dict(cases=cases, budgets={m:frontier(cells, CASES, m) for m in ("CRP", ARMS)},
                      totals={a:tally(cells, CASES, a) for a in ARMS+"T"})
    return out


TEMPLATE = r"""<!doctype html>
<html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>CAC 讲解 03 · 第三步后怎么选</title>
<style>
:root{--ink:#123147;--sub:#4c6877;--line:#d3dfdf;--teal:#086650;--light:#edf6f3}
*{box-sizing:border-box}body{font:16px/1.62 system-ui,"Noto Sans CJK SC",sans-serif;color:var(--ink);margin:0;background:#f6f7f3}
main{width:min(1040px,94%);margin:28px auto 60px}p{margin:6px 0 12px}h1{font-size:clamp(25px,4vw,36px);line-height:1.35;margin:7px 0}
h2{font-size:20px;margin:0 0 8px}.top{color:var(--teal);font-weight:700;letter-spacing:.07em;font-size:13px}
section{padding:20px 24px;border:1px solid var(--line);border-radius:14px;background:white;margin-top:17px}
small,.sub,footer{color:var(--sub)}label,.filters,.tiles{display:flex;align-items:center;gap:9px}.filters,.tiles{flex-wrap:wrap;gap:14px;margin:12px 0}
button,select{font:inherit;color:var(--ink);background:white;border:1px solid #a4bbbd;padding:6px 11px;border-radius:7px;cursor:pointer}
button:hover,select:hover{background:var(--light)}button:focus-visible,select:focus-visible,input:focus-visible{outline:3px solid #137461;outline-offset:2px}
.tiles{align-items:stretch}.tiles>div{flex:1;min-width:150px;background:#f0f5f5;border-radius:10px;padding:10px 13px}
.tiles strong{display:block;font-size:20px}.note{padding:11px 14px;margin:13px 0;background:var(--light);border-left:3px solid var(--teal)}
table{width:100%;text-align:left;border-collapse:collapse;min-width:660px;font-variant-numeric:tabular-nums}
th,td{border-bottom:1px solid var(--line);padding:9px 7px;white-space:nowrap}
th{color:var(--sub);font-size:14px}.scroll{overflow-x:auto;margin:12px 0}.focus{background:var(--light)}
.good{color:var(--teal);font-weight:700}.bad{color:#a23f2d;font-weight:650}.partial{color:#8d5600;font-weight:650}
.switch{font-size:14px;font-weight:600}.switch[aria-pressed=true]{color:white;background:var(--teal)}
input[type=range]{width:100%;accent-color:var(--teal)}#budgetbar{display:grid;grid-template-columns:1fr auto;gap:15px;align-items:center}
footer{font-size:14px;margin-top:13px}a{color:var(--teal)}details{margin-top:12px}summary{cursor:pointer;font-weight:bold}
@media(max-width:720px){body{font-size:15px}section{padding:14px}.tiles{gap:9px}.tiles>div{padding:9px;min-width:130px}.tiles strong{font-size:17px}
.scroll:before{content:"向左滑动查看完整表格 →";font-size:13px;color:var(--sub)}
tr>:first-child{position:sticky;left:0;background:white;box-shadow:1px 0 var(--line)}tr.focus>:first-child{background:var(--light)}}
</style>
<main>
<header><div class="top">CAC　 /　 讲解 03　 /　 同一计划的不同选择</div>
<h1>门往右移，手也往右偏，还要追门吗？</h1>
<p class="sub">先固定手的偏移，切换门的方向。每个格子都对应一次实际记录。带偏差的前三步为模拟干扰，不能由机器人事后撤回。</p></header>
<section><h2>01　先看同一份计划遇到的三种环境</h2>
<div class="filters">
<label>采样键<select id="batch"><option>J</option><option>L</option></select></label>
<label>初态<select id="initial"><option>36</option><option>37</option><option>38</option><option>39</option><option>40</option><option>41</option></select></label>
<label>手的偏移<select id="bias"><option value="-1">向左</option><option value="0">无</option><option value="1" selected>向右</option></select></label>
<button id="flip">37 号切换手偏方向</button><button id="early">看 39 号提前碰撞</button><button id="reset">重置</button></div>
<p class="sub">试着连点两次“37 号切换手偏方向”。保持门往右，比较 P 和 B。两种方案的纠偏量相同，只有 B 先向模型要一份新计划。</p>
<div class="scroll"><table><thead><tr><th>切换门向</th><th>C　继续</th><th>R　重规划</th><th>P　追门</th><th>E　合并偏差</th><th>B　重规划再追门</th></tr></thead><tbody id="worlds"></tbody></table></div>
<small>“未稳”表示已经无碰合规通过并触发目标，随后没有通过两秒放稳检查。碰门时刻从显示门开始计算。只有 R、B 在 150 ms 新调用模型。</small>
</section>
<section><h2>02　用当时能看到的信号做决定</h2>
<div class="tiles" id="inputs" aria-live="polite"></div><div id="explain" class="note"></div>
<div class="scroll"><table><thead><tr><th>方案</th><th>第 4–7 步每步附加量</th><th>本次查询</th><th>结局</th><th>末段漂移</th><th>整局查询</th></tr></thead><tbody id="detail"></tbody></table></div>
<details><summary>为什么有些方案的结果完全一样？</summary>
<p>0 ms 预测十步。走完前三步以后，C 保留原计划余下七步，R 换成新块前七步。P、B 分别在 C、R 上按门的移动方向各加四步横移，E 在 C 上根据本体偏差调节横移量。额外指令沿门横轴，正值向右，负值向左。500 ms 后所有分支恢复相同的重规划频率。</p>
<p>门静止时 P 与 C 相同，B 与 R 相同。若前缀已撞门，所有方案都失败。对应的记录只用一次仿真。各方案的整局查询次数受提前终止影响。</p></details>
</section>
<section><h2>03　给重规划分配预算</h2>
<p>每个采样键下有 54 个情形。拖动滑块，限定在 150 ms 最多额外调用几次模型。比较原三种选择与加入两个强对照后的上限。</p>
<div id="budgetbar"><input aria-label="追加查询额度" id="budget" type="range" min="0" value="0" max="48"><b id="quota"></b></div>
<div class="tiles" id="ceilings"></div>
<p class="note" id="comparison"></p>
<small>两列上限提前知道所有成败。每次机会最多多救一局，若已有无需调用的成功方案就不花预算。预算只限制这一次决策，不能解释为同等全程耗时。</small>
</section>
<footer>数据来自同一批六个开发初态，两套采样键。此页不会运行模型。　<a href="README.md">实验报告</a>　<a href="runs.csv">逐条记录</a>　<a href="choice.py">分叉代码</a></footer></main>
<script id="data" type="application/json">__DATA__</script>
<script>
const records=JSON.parse(document.getElementById('data').textContent);
const el=id=>document.getElementById(id);
const modes=['C','R','P','E','B'];
const names={C:'继续',R:'重规划',P:'追门',E:'合并偏差',B:'重规划再追门',T:'事前规则'};
const titles={quiet:'平稳',gate:'仅门动',self:'仅手偏',aligned:'同向',opposed:'反向'};
const direction=g=>g<0?'向左':g>0?'向右':'静止';
const cell=v=>'<td class="'+(v[0]?'good':v[1]?'partial':'bad')+'">'+(v[0]?'放稳':v[1]?'未稳':v[2]?'碰门 '+v[2]+' ms':'未达标')+'</td>';
const tile=(k,v)=>'<div><small>'+k+'</small><strong>'+v+'</strong></div>';
let gate=1;
function showBudget(){
 const b=records[el('batch').value],q=el('budget'),arr=b.budgets.CRP.scores;
 q.max=arr.length-1;
 const n=Math.min(Number(q.value),arr.length-1);
 el('quota').textContent=n+' 次';
 el('ceilings').innerHTML=tile('C / R / P 事后上限',arr[n]+' / 54')+tile('加 E / B 后的事后上限',b.budgets.CRPBE.scores[n]+' / 54');
 const available=modes.concat(['T']).filter(a=>b.totals[a].query<=n);
 const summaries=available.map(a=>a+' 放稳 '+b.totals[a].physical+' 次（调用 '+b.totals[a].query+' 次）');
 el('comparison').textContent='该额度下可执行的整列方案和事前规则包括 '+summaries.join('、')+'。';
}
function draw(){
 const b=records[el('batch').value],i=Number(el('initial').value),d=Number(el('bias').value);
 const items=b.cases.filter(r=>r.i===i && r.d===d);
 const x=items.find(r=>r.g===gate);
 el('worlds').innerHTML=items.map(r=>'<tr class="'+(r.g===gate?'focus':'')+'"><td><button class="switch" data-g="'+r.g+'" aria-pressed="'+(r.g===gate)+'">'+direction(r.g)+'</button></td>'+modes.map(a=>cell(r.arms[a])).join('')+'</tr>').join('');
 const z=x.reached?(x.error*1000).toFixed(2)+' mm':'未决策';
 el('inputs').innerHTML=tile('实验条件',titles[x.kind])+tile('门框位置（像素）',x.reached?Number(x.before)+' → '+Number(x.now):'未决策')+tile('跟踪偏差估计',z)+tile('事前规则 T',x.reached?x.choice+'　'+names[x.choice]:'来不及');
 let why='';
 if(!x.reached){why='夹爪在 '+x.arms.C[2]+' ms 碰门，早于 150 ms。五个选项都来不及执行，记作相同的失败。'}
 else {
   if(!x.cue)why=x.choice==='C'?'门没动，偏差也小，继续执行。':'门没动，偏差超过阈值，尝试重新规划。';
   else why=x.choice==='C'?'手已向门移动的方向偏移，尝试继续旧计划。':'手的偏差小或与门向相反，尝试按画面追门。';
   const y=x.arms[x.choice];
   why+=(y[0]?'这次放稳了。':y[1]?'这次到达后没有放稳。':'这次未能完成。')+' T 事先固定，只读门框和跟踪偏差。';
 }
 el('explain').textContent=why;
 el('detail').innerHTML=modes.map(a=>{
   const v=x.arms[a],amount=v[3]===0?'0':(v[3]>0?'+':'')+v[3].toFixed(5);
   return '<tr class="'+(x.reached && x.choice===a?'focus':'')+'"><td>'+a+'　'+names[a]+'</td><td>'+(x.reached?amount:'—')+'</td><td>'+v[4]+'</td>'+cell(v)+'<td>'+(v[1]?v[5]+' mm':'—')+'</td><td>'+v[7]+'</td></tr>';
 }).join('');
 showBudget();
}
for(const id of ['batch','initial','bias'])el(id).onchange=draw;
el('worlds').onclick=e=>{const v=e.target.dataset.g;if(v!==undefined){gate=Number(v);draw();el('worlds').querySelector('[data-g="'+v+'"]').focus({preventScroll:true})}};
el('budget').oninput=showBudget;
el('flip').onclick=()=>{const prev=el('initial').value==='37' && el('bias').value==='-1';el('initial').value='37';el('bias').value=prev?'1':'-1';gate=1;draw()};
el('early').onclick=()=>{el('initial').value='39';el('bias').value='1';gate=1;draw()};
el('reset').onclick=()=>{el('initial').value='36';el('bias').value='1';el('batch').value='J';el('budget').value='0';gate=1;draw()};
draw();
</script></html>"""


def build():
    data = json.dumps(package(parse(read_csv())), separators=(",", ":"), allow_nan=False)
    return TEMPLATE.replace("__DATA__", data) + "\n"


if __name__ == "__main__":
    (HERE / "lesson.html").write_text(build(), encoding="utf-8")
