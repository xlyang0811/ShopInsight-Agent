import {useId,useState} from "react";
import "./fonts/instrument/font.css";
import {CalendarDays, ChevronDown, Sparkles, Wallet, ShoppingBag, Users, Receipt, CheckCircle2, TrendingDown, TrendingUp} from "lucide-react";
import periods from "./jdOverview.json";

const titles=["商品成交额","订单量","客单价","购买人数"];
const icons=[Wallet,ShoppingBag,Receipt,Users];
const ink="#414246",champagne="#ddc9a8",bronze="#a38350";
const fmt=(n:number)=>n.toLocaleString("zh-CN",{maximumFractionDigits:2});
const wan=(n:number)=>fmt(Math.round(n/100)/100)+" 万";
const days=(n:number)=>String(n).padStart(2,"0");

export function Trend({values,metric,start,highlight,night=false}:{values:number[];metric:number;start:number;highlight?:number;night?:boolean}){
  const shade=useId();
  const line=night?"#ecd397":ink;
  const [hover,setHover]=useState<number|null>(null);
  const peak=values.indexOf(Math.max(...values));
  // 初始标记和下方提示对应同一对相邻日期，悬停或方向键可改看其他天。
  const index=hover??highlight??peak;
  const unit=["元","单","元","人"][metric];
  const upper=Math.max(1,...values);
  const step=Math.pow(10,Math.floor(Math.log10(upper))-1);
  const max=Math.ceil(upper/(step*4))*step*4;
  const x=(i:number)=>100*i/(values.length-1);
  const y=(v:number)=>100-100*v/max;
  const points=values.map((v,i)=>[6*x(i),2*y(v)].join(",")).join(" ");
  return <div className="plot-card">
    <div className="spread"><h3>{titles[metric]}趋势</h3><small>每日 · {unit}</small></div>
    {/* 将读数放在绘图区外，避免遮挡相邻的峰值。 */}
    <div className="reading"><span/><time>03/{days(start+index)}</time><b>{fmt(values[index])} {unit}</b>
      {index===peak?<em>周期峰值</em>:index>0&&values[index-1]>0&&<em className={values[index]<values[index-1]?"fall":""}>较前日 {values[index]>values[index-1]?"+":""}{((values[index]/values[index-1]-1)*100).toFixed(2)}%</em>}
    </div>
    <div className="plot" tabIndex={0} role="slider" aria-label="每日趋势，左右键查看日期" aria-valuemin={start} aria-valuemax={start+values.length-1} aria-valuenow={start+index} aria-valuetext={fmt(values[index])+unit}
      onKeyDown={e=>{
        if(["ArrowLeft","ArrowRight","Home","End"].includes(e.key)){
          e.preventDefault();
          setHover(e.key==="Home"?0:e.key==="End"?values.length-1:Math.max(0,Math.min(values.length-1,index+(e.key==="ArrowRight"?1:-1))));
        }
      }}
      onPointerMove={e=>{const r=e.currentTarget.getBoundingClientRect();setHover(Math.round(Math.max(0,Math.min(1,(e.clientX-r.left)/r.width))*(values.length-1)))}}
      onBlur={()=>setHover(null)} onPointerLeave={()=>setHover(null)}>
      {[0,1,2,3,4].map(i=><div className="gridline" key={i} style={{top:i*25+"%"}}><span>{max>=40000?fmt(max*(4-i)/40000)+"万":fmt(max*(4-i)/4)}</span></div>)}
      <svg viewBox="0 0 600 200" preserveAspectRatio="none" width="100%" height="100%">
        <defs><linearGradient id={shade} x2="0" y2="1"><stop stopColor={line} stopOpacity=".21"/><stop offset="1" stopColor={line} stopOpacity=".01"/></linearGradient></defs>
        <polygon points={"0,200 "+points+" 600,200"} fill={"url(#"+shade+")"}/>
        <polyline points={points} stroke={line} strokeWidth="2.4" vectorEffect="non-scaling-stroke" fill="none" strokeLinejoin="round"/>
      </svg>
      {values.map((v,i)=><span key={i} style={{left:x(i)+"%",top:y(v)+"%",borderColor:line}} className={i===index?"point current":"point"}/>)}
      <div className="focusline" style={{left:x(index)+"%"}}/>
      <div className="axis" style={{marginInline:0}}>{Array.from({length:Math.min(6,values.length)},(_,k)=>Math.round(k*(values.length-1)/Math.min(5,values.length-1))).map(i=><span key={i} style={{position:"absolute",left:x(i)+"%",transform:"translateX(-50%)",bottom:0}}>03/{days(start+i)}</span>)}</div>
    </div>
  </div>
}

type Group=(string|number)[][];
function Breakdown({data,total,heading,mode}:{data:Group;total:number;heading:string;mode:string}){
  const share=(v:number|string)=>Number(v)*100/total;
  const a=share(data[0][1]);
  const c=mode==="city"?bronze:ink;
  return <section className={"panel "+mode}><div className="spread"><h3>{heading}</h3><small>成交额占比</small></div>
    <div className="breakdown">
      {mode==="ownership"&&<div className="donut">
        {/* 两条弧按真实占比绘制，白色分隔线只用于区分类别。 */}
        <svg viewBox="0 0 200 200" aria-hidden="true">
          <circle cx="100" cy="100" r="82" stroke={champagne}/>
          <circle cx="100" cy="100" r="82" pathLength="100" stroke={ink} strokeDasharray={a+" 100"} transform="rotate(-90 100 100)"/>
          {[0,a].map(angle=><path key={angle} d="M100 1V35" stroke="white" strokeWidth="4" transform={"rotate("+angle*3.6+" 100 100)"}/>)}
        </svg>
        <div><small>{data[0][0]}占比</small><strong>{a.toFixed(1)}<sup>%</sup></strong></div></div>}
      <div className="legend">{data.map(([k,v],i)=><div key={k} className="entry" title={fmt(Number(v))+" 元"}>
        <div className="spread"><span>{mode==="ownership"&&<i style={{background:i?champagne:ink}}/>}{k}</span>
        <span>¥{wan(Number(v))}</span><b>{share(v).toFixed(1)}%</b></div>
        {mode!=="ownership"&&<div className="track"><div style={{width:share(v)+"%",background:c,opacity:1-i*.09}}/></div>}
      </div>)}</div>
    </div></section>
}

export function Overview({ask,busy,period,change,metric,select}:{ask:(s:string)=>void;busy:boolean;period:number;change:(n:number)=>void;metric:number;select:(n:number)=>void}){
  const {metrics,daily,groups,start,end}=periods[period];
  // 从所选周期的原始日值计算最大相邻日金额变化，和分段归因的口径分开。
  const changes=daily.slice(1).map((row,i)=>row[0]-daily[i][0]);
  const jump=changes.reduce((best,v,i)=>Math.abs(v)>Math.abs(changes[best])?i:best,0);
  const delta=changes[jump];
  const date="3月"+start+"日至"+end+"日";
  return <div className="canvas overview">
    <div className="page-title"><div><h2>经营概览</h2><small>京东订单样本 · 2018 年 3 月 · 只读快照</small></div>
      <label className="dates"><CalendarDays size={16}/><select aria-label="统计周期" value={period} onChange={e=>change(+e.target.value)}>
        {periods.map((p,i)=><option value={i} key={i}>03/{days(p.start)} – 03/{days(p.end)}　{i?"第 "+i+" 个完整周":"全月"}</option>)}</select><ChevronDown size={14}/></label>
    </div>
    <section className="overview-sheet">
      {/* 等距曲线只用于总额背景，绘图区的每个点仍对应一个日值。 */}
      <svg className="silk" viewBox="0 0 520 300" preserveAspectRatio="none" aria-hidden="true">
        {Array.from({length:40},(_,i)=><path key={i} d={"M-10 "+(110+i*5)+" C120 "+(400-i*6)+" 270 "+(40+i*8)+" 530 "+(260-i*4)}/>)}
      </svg>
      <div className="headline">
        <span>{titles[metric]} · {date}</span>
        <strong title={fmt(metrics[metric])}>{metric===0&&<sup>¥</sup>}{metric===0?fmt(metrics[0]/10000):fmt(metrics[metric])}<small>{["万","单","元/单","人"][metric]}</small></strong>
        <div className="chart-action">{metric===0?(delta<0?<TrendingDown size={18}/>:<TrendingUp size={18}/>):<Sparkles size={17}/>}<span>{metric===0?
          <>03/{days(start+jump+1)} 变动最大，较前日<b>{delta<0?"减少":"增加"} {wan(Math.abs(delta))}元</b></>:
          <>查看{date}的{titles[metric]}明细</>}</span>
          <button disabled={busy} onClick={()=>ask(metric===0?date+"销售额波动是什么造成的？分阶段比较主要指标贡献并继续下钻主因。":date+"每天的"+titles[metric]+"是多少？")}>{metric===0&&<Sparkles size={15}/>}{metric===0?"分段归因":"查看明细"}</button>
        </div>
      </div>
      <Trend night key={period+"-"+metric} values={daily.map(r=>r[metric])} metric={metric} start={start} highlight={metric===0?jump+1:undefined}/>
      <div className="kpis" role="group" aria-label="切换趋势指标">{titles.map((t,i)=>{
        const Icon=icons[i];
        return <button aria-pressed={metric===i} key={t} onClick={()=>select(i)}>
          <Icon size={17}/>{t}{metric===i?<CheckCircle2 size={16}/>:<b>{[wan(metrics[0])+"元",fmt(metrics[1])+" 单",fmt(metrics[2])+" 元",fmt(metrics[3])+" 人"][i]}</b>}
        </button>
      })}</div>
    </section>
    <div className="ask-strip"><b><Sparkles size={16}/>继续分析</b>
      <button disabled={busy} onClick={()=>ask(date+"每天的"+titles[metric]+"是多少？")}>每日{titles[metric]}明细</button>
      <button disabled={busy} onClick={()=>ask(date+"各城市等级的成交额和客单价是多少？")}>对比城市表现</button>
      <button disabled={busy} onClick={()=>ask(period>1?date+"比3月"+(start-7)+"日至"+(end-7)+"日，销售额变化主要是订单量还是客单价驱动？":date+"自营和第三方销售额占比是多少？")}>{period>1?"分析周环比":"自营与第三方占比"}</button>
    </div>
    <div className="lower">
      <Breakdown data={groups[0]} total={metrics[0]} heading="自营与第三方" mode="ownership"/>
      <Breakdown data={groups[2]} total={metrics[0]} heading="城市等级分布" mode="city"/>
      <Breakdown data={groups[1]} total={metrics[0]} heading="会员结构" mode="members"/>
    </div>
    <small>成交额含赠品，未扣退款。会员身份取自 2 月 28 日档案。数据批次 bb12f56b263fe</small>
  </div>
}
