// 仅为原始文字添加层级，数值、正负号与解释均来自接口。React 负责转义。
function emphasize(line:string){
  return line.split(/(\*\*[^*\n]+\*\*|[+−-]?[¥￥]?\d[\d,]*(?:\.\d+)?\s*(?:%|％|万元|元\/单|元|单|件|人|倍|次)|先升后降|先降后升)/g)
    .map((part,i)=>i%2?<strong key={i} className={/^[−-]/.test(part)?"negative":undefined}>{part.replace(/^\*\*|\*\*$/g,"")}</strong>:part);
}

export function AnswerText({text,summary=false}:{text:string;summary?:boolean}){
  // 保留小数与日期，长段落只在中文句末断开。
  const lines=text.split(/\n+/).flatMap(line=>line.length>88?line.split(/(?<=[。！？])(?=[^”」])/):[line]).filter(line=>line.trim());
  const title=/^3月.+日 · /.test(lines[0]||"");
  const paragraphs=lines.map((line,i)=>{
    const note=/^(?:成交额含赠品|各阶段按|拆解针对|取超出|口径[：:]|注[：:]|说明[：:]|数据来源|数据批次|仅作参考|以上仅)/.test(line);
    const key=/均以.+为主|按贡献绝对值比较|主走势不符|条件成立|条件不成立|主要由|核心结论/.test(line);
    const tone=title&&i===0?"scope":note?"note":key||i===(title?1:0)?"lead":/未完整执行|未通过核验|无法验证|未完成：/.test(line)?"caution":"detail";
    return {line,tone};
  });
  // 对话保留全文，报告优先显示结论，读者可展开查看完整依据。
  const render=({line,tone}:typeof paragraphs[number],i:number)=><p key={i} className={tone}>{emphasize(line)}</p>;
  const highlights=paragraphs.filter(p=>p.tone==="lead"||p.tone==="caution");
  const compact=summary&&highlights.length>0&&paragraphs.length>highlights.length+1;
  return <div className="answer-copy">
    {(compact?highlights:paragraphs).map(render)}
    {compact&&<details><summary>查看分析明细与口径</summary>{paragraphs.filter(p=>!highlights.includes(p)).map(render)}</details>}
  </div>
}
