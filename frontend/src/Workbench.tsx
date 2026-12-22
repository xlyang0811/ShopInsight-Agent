import {AnswerText} from "./components/AnswerText";
import {useState} from "react";
import {Clock3,Activity, ArrowRight, Boxes, ChartNoAxesCombined, Database, FileClock, Home, MessagesSquare, Network,  Plus, Search, Sparkles, Star, Trash2, Users} from "lucide-react";
import {Overview,Trend} from "./Overview";
import {DataDictionary} from "./components/DataDictionary";
import {MessageBubble, Evidence} from "./components/MessageBubble";
import type {SavedSession} from "./lib/storage";
import type {ChatMessage} from "./types/agent";
import type {ReactNode, RefObject} from "react";
import "./workbench.css";

const menu=[
  ["overview","经营概览",Home],["chat","AI 智能分析",MessagesSquare],
  ["records","分析记录",FileClock],["dictionary","数据中心",Database]
] as const;
export type Page=typeof menu[number][0];

const scenarios=[
  ["分段归因","3月1日至8日销售额是先升后降吗？分阶段比较主要贡献指标，并继续下钻主因。",ChartNoAxesCombined],
  ["异常日期","3月份销售额有哪些异常波动？",Activity],
  ["周度趋势","3月份各完整自然周的销售趋势如何？",FileClock],
  ["周末效应","3月周末和工作日的日均销售额有什么差别？",Home],
  ["商品集中度","3月销售额前10个商品占比是多少？",Boxes],
  ["重复购买","3月有多少人重复购买？复购率是多少？",Users],
  ["销售结构","3月自营和第三方销售额占比是多少？",Network],
  ["销售波动","3月12—18日比5—11日为什么少卖了？主要是自营还是第三方？",ChartNoAxesCombined],
  ["条件分析","3月15日至3月16日比3月1日至3月2日，先报告整体销售额变化金额。若自营净贡献率大于90%，只看自营，分析内部各会员身份的变化金额，否则停止。请明确条件是否成立。",Network],
  ["品牌排行","3月成交额最高的前5个品牌",Boxes],
  ["用户结构","2018年3月19日至25日，各城市等级的成交额和客单价是多少？",Users]
] as const;

// 场景只预填问题，保留用户编辑和确认发送的机会。
const topics=[
  ["销售复盘",[0,1,7,8]],["时间对比",[2,3]],["商品与用户",[4,5,6,9,10]]
] as const;

// 各页使用相同的线条语言，曲线只作背景，不表示业务数据。
function Motif({archive=false}:{archive?:boolean}){
  return <svg className="motif" viewBox="0 0 640 180" preserveAspectRatio="none" aria-hidden="true">
    {Array.from({length:34},(_,i)=><path key={i} d={archive?
      "M0 "+(170-i*3)+" L280 "+(45+i*4)+" L460 "+(132-i*3)+" L650 "+(i*4-20):
      "M0 "+(65+i*5)+" C250 "+(270-i*7)+" 350 "+(-120+i*10)+" 660 "+(130-i*4)}/>)}
  </svg>
}

function StartAnalysis({draft,composer}:{draft:(q:string)=>void;composer:ReactNode}){
  const [topic,setTopic]=useState(0);
  return <div className="welcome">
    <div className="ask-hero"><Motif/>
    <h2><Sparkles size={26}/>今天想分析什么？</h2>
    <p>直接提问，或从下方选择一个问题继续编辑。</p>
    {composer}</div>
    <div className="pills">{topics.map(([label],i)=><button key={label} aria-pressed={topic===i} onClick={()=>setTopic(i)}>{label}</button>)}</div>
    <div className="suggestions">{topics[topic][1].map(i=>{
      const [label,q,Icon]=scenarios[i];
      return <button key={label} onClick={e=>{
        draft(q);
        e.currentTarget.closest(".welcome")?.querySelector("textarea")?.focus();
      }}><b><Icon size={17}/>{label}</b><span>{q}</span><ArrowRight size={16}/></button>
    })}</div>
  </div>
}

function DataCenter(){
  const [tab,set]=useState(0);
  return <div className="canvas">
    <div className="page-title section-hero"><Motif/><div><h2>数据中心</h2><small>京东订单样本　/　2018.03.01 — 2018.03.31</small></div><div className="source-total"><b>549,989</b> 行订单明细</div></div>
    <div className="pills">{["数据字典","指标口径","表关联"].map((name,i)=><button key={name} aria-pressed={tab===i} onClick={()=>set(i)}>{name}</button>)}</div>
    {tab===0?<DataDictionary/>:tab===1?<div className="panel definitions">
      {[
        ["商品成交额","Σ（商品件数 × 实付单价）","保留赠品分摊，不重复扣优惠，未扣退款。"],
        ["订单量","去重订单编号数","同一订单中的多个 SKU 只计一单。"],
        ["购买人数","去重用户编号数","跨期或分组后不能直接累加人数。"],
        ["客单价","商品成交额 ÷ 订单量","先汇总再求比值，分母为零时不可算。"],
        ["销量","Σ 商品件数","包含赠品。"],
        ["净贡献率","分组成交额变化 ÷ 当前范围成交额变化","其他组反向抵消时可能超过 100%，总变化为零时不计算。"]
      ].map(([name,formula,note])=><div key={name}><b>{name}</b><span>{formula}</span><small>{note}</small></div>)}
    </div>:<div className="panel relations"><h3>以订单明细为中心关联</h3>
      <div><b>v_fact_order_item</b><p>订单明细 · 549,989 行</p></div>
      <div className="links"><div><small>↓ user_ID</small><b>v_dim_user</b><p>用户档案 · 会员与城市等级</p></div><div><small>↓ sku_ID</small><b>v_dim_sku</b><p>商品档案 · 匿名 SKU 与品牌</p></div></div>
      <small>以订单为主表，按需左连接维表。327 个商品编号缺少维表记录，对应交易仍计入总额。</small>
    </div>}
  </div>
}

// 仅根据两条结构化周期记录绘制对比，不从回答文字推算缺失指标。
function Report({m}:{m:ChatMessage}){
  const pair=Array.isArray(m.result)&&m.result.length===2&&m.result.every(r=>r?.周期&&r["销售额（元）"]!=null)?m.result:null;
  const values:number[]=pair?.map(r=>Number(String(r["销售额（元）"]).split(",").join("")))??[];
  const report=m.insight;
  // 仅用接口返回的连续逐日明细绘图。
  const series=report?.window_mode&&Array.isArray(m.result)&&m.result.length>1&&m.result.every(r=>typeof r?.日期==="string"&&typeof r["销售额（元）"]==="number")?m.result:null;
  const scope=report?.result_scope || (report?.period_task?.scope?.ownership==="1"?"自营":report?.period_task?.scope?.ownership==="2"?"第三方":"当前范围");
  return <section className="report panel">
    <div className="spread"><h3>{report?.window_mode || (report?.period_task?"经营分析报告":"查询结果")}</h3>
    </div>
    <small>{m.query}</small>
    <AnswerText summary text={m.answer||m.content}/>
    {series&&<Trend metric={0} start={Number(series[0].日期.split("/")[1])} values={series.map(r=>r["销售额（元）"])}/>}
    {pair&&values.every(Number.isFinite)&&<div className="pair">
      {pair.map((r,i)=><div key={i}><small>{scope} · {r.周期}</small><b>¥{r["销售额（元）"]}</b>
        <div className="track"><div style={{background:i?"#414246":"#c4b693",width:Math.max(0,100*values[i]/Math.max(1,...values))+"%"}}/></div></div>)}</div>}
    {report?.contributions?.map(({scope,dimension,groups},i)=>{
      const amounts=groups.map(g=>Number(g.amount.split(",").join("")));
      const max=Math.max(...amounts.map(Math.abs),1);
      return <div className="waterfall" key={i}>
        <div className="spread"><b>{scope} / {dimension}</b><small>变化金额（元） · 净贡献率</small></div>
        {groups.map((g,j)=><div className="signed" key={g.label}>
          <span>{g.label}</span><div><i style={{[amounts[j]<0?"right":"left"]:"50%",background:amounts[j]<0?"#b95750":"#414246",width:Math.abs(amounts[j])/max*50+"%"}}/></div>
          <b>{g.amount}</b><span>{g.share}</span>
        </div>)}
      </div>
    })}

    {pair&&<b className="period-heading">{scope} · 两期明细</b>}
    <Evidence message={m}/>
  </section>
}

type Props={
  page:Page; go:(page:Page)=>void; sessions:SavedSession[]; messages:ChatMessage[];
  busy:boolean; composer:ReactNode; scroll:RefObject<HTMLDivElement|null>;
  create:()=>void; clear:()=>void; open:(s:SavedSession)=>void; star:(id:string)=>void;
  remove:(id:string)=>void; draft:(q:string)=>void;
};

export default function Workbench({page,go,sessions,messages,busy,composer,scroll,create,clear,open,star,remove,draft}:Props){
  const [filter,search]=useState(""),[favorites,only]=useState(false);
  // 从分析页返回概览时保留当前周期与指标。
  const [period,change]=useState(0),[metric,select]=useState(0);
  const [picked,pick]=useState(""),[result,show]=useState(false);
  const active=messages.at(-1);
  const candidates=messages.filter(m=>m.role==="assistant"&&m.status==="done");
  const selected=candidates.find(m=>m.id===picked)??candidates.at(-1);
  const recent=[...sessions].filter(s=>s.messages.length).sort((a,b)=>b.updatedAt-a.updatedAt);
  const matches=recent.filter(s=>(!favorites||s.starred)&&(s.messages.find(m=>m.role==="user")?.content||s.title).includes(filter.trim()));
  function ask(q:string){
    if(busy)return;
    create();draft(q);pick("");show(false);
  }
  function resume(s:SavedSession){open(s);pick("");show(false)}
  return <div className="studio">
    <header className="mast">
      <div className="logo"><span><i/><i/><i/></span><strong>ShopInsight</strong></div>
      <nav>{menu.map(([id,label,Icon])=><button key={id} aria-label={label} title={label} aria-current={page===id?"page":undefined} onClick={()=>{go(id)}}><Icon size={18}/><span>{label}</span></button>)}
      </nav>
      <div className="utilities">
        <select aria-label="数据源" disabled={busy} value="jd" onChange={()=>location.assign("./")}><option value="jd">京东</option><option value="demo">教学版</option></select>
        <details className="history" onKeyDown={e=>{if(e.key==="Escape"){e.currentTarget.open=false;e.currentTarget.querySelector("summary")?.focus()}}} onBlur={e=>{if(!e.currentTarget.contains(e.relatedTarget))e.currentTarget.open=false}}>
          <summary aria-label="最近分析" title="最近分析"><Clock3 size={19}/></summary>
          <div className="recent"><b>最近分析</b>
            {recent.slice(0,5).map(s=><button disabled={busy} key={s.id} onClick={e=>{e.currentTarget.closest("details")?.removeAttribute("open");resume(s)}} title={s.title}>{s.title}</button>)}
            {!recent.length&&<p>暂无分析记录</p>}
          </div>
        </details>
        <button className="action" disabled={busy} onClick={()=>ask("")}><Plus size={17}/>新建分析</button>
      </div>
    </header>
    <main>
      {page==="overview"?<Overview ask={ask} busy={busy} period={period} change={change} metric={metric} select={select}/>:page==="dictionary"?<DataCenter/>:page==="records"?
      <div className="canvas"><div className="page-title section-hero"><Motif archive/><div><h2>分析记录</h2><small>{recent.length} 个会话 · {recent.filter(s=>s.starred).length} 个收藏 · 保存在此浏览器</small></div>
        <label className="dates"><Search size={16}/><input aria-label="搜索会话标题" placeholder="搜索会话标题" value={filter} onChange={e=>search(e.target.value)}/></label></div>
        <div className="pills">{["全部记录","我的收藏"].map((v,i)=><button key={v} aria-pressed={favorites===!!i} onClick={()=>only(!!i)}>{v}</button>)}</div>
        <div className="panel records">{matches.map(s=><div key={s.id}>
          <button aria-label={s.starred?"取消收藏":"收藏"} onClick={()=>star(s.id)}><Star size={18} fill={s.starred?"#ddc9a8":"none"}/></button>
          <button disabled={busy} onClick={()=>resume(s)}><b>{s.messages.find(m=>m.role==="user")?.content||s.title}</b><small>{new Date(s.updatedAt).toLocaleString("zh-CN")} · {s.messages.filter(m=>m.role==="user").length} 轮</small></button>
          <button aria-label="删除" disabled={busy} onClick={()=>confirm("确认删除此会话？")&&remove(s.id)}><Trash2 size={17}/></button>
        </div>)}{!matches.length&&<div className="empty-log"><FileClock size={28}/><b>{filter||favorites?"没有匹配的记录":"还没有分析记录"}</b>{filter||favorites?<button onClick={()=>{search("");only(false)}}>显示全部记录</button>:<button disabled={busy} onClick={()=>ask("")}>新建分析</button>}</div>}</div>
      </div>:
      <div className="conversation">
        {!!messages.length&&<div className="switch"><button aria-pressed={!result} onClick={()=>show(false)}>对话</button><button disabled={!selected} aria-pressed={result} onClick={()=>show(true)}>分析结果</button></div>}
        <div className={"split"+(selected?" populated":"")+(result&&selected?" show-report":"")}>
          <div className="dialog">
            <div className="messages" ref={scroll}>{!messages.length?
              <StartAnalysis draft={draft} composer={composer}/>:
              messages.map(m=><div key={m.id}><MessageBubble message={m} compact/>
                {m.role==="assistant"&&m.status==="done"&&<button className="read" onClick={()=>{pick(m.id);show(true)}}>查看本轮结果 <ArrowRight size={14}/></button>}</div>)}</div>
            {messages.length>0&&<button className="clear" disabled={busy} onClick={()=>{if(confirm("确认清空当前会话？"))clear()}}>清空当前会话</button>}
            {!!messages.length&&<div onSubmitCapture={()=>{if(!busy){pick("");show(false)}}} onKeyDownCapture={e=>{if(e.key==="Enter"&&!e.shiftKey&&!busy)pick("")}}>{composer}</div>}
          </div>
          {selected&&<div className="report-scroll" key={selected.id}>{active!==selected&&<button className="read" onClick={()=>pick("")}>{busy?"分析进行中 · 当前展示已完成结果":"查看最近完成的结果"}</button>}<Report m={selected}/></div>}
        </div>
      </div>}
    </main></div>
}
