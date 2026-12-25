// The price record of the former Worker "my-ai-paper-watch" (2026-12-19), taken over so that both need one Cron
// Trigger (the free plan has five for the whole account). Every quarter hour of the session it stores the public
// prices of SPY, QQQ, IWM and GLD under the same key, in the same form, in the same KV namespace, for 30 days.
// Everything above `snapshot` is that Worker's code, unchanged. No order, no key, nothing decided from it.

const symbols=['SPY','QQQ','IWM','GLD'];
const holidays=new Set(('2026-12-25 2027-01-01 2027-01-18 2027-02-15 2027-03-26 2027-05-31 2027-06-18 2027-07-05 2027-09-06 2027-11-25 2027-12-24 2028-01-17 2028-02-21 2028-04-14 2028-05-29 2028-06-19 2028-07-04 2028-09-04 2028-11-23 2028-12-25').split(' '));
const early=new Set(['2026-12-24','2027-11-26','2028-07-03','2028-11-24']);
const ny=new Intl.DateTimeFormat('en-CA',{timeZone:'America/New_York',year:'numeric',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',hourCycle:'h23'});
function slot(ms){
 const p=Object.fromEntries(ny.formatToParts(ms).map(x=>[x.type,x.value]));
 const day=p.year+'-'+p.month+'-'+p.day, minutes=Number(p.hour)*60+Number(p.minute),weekday=new Date(day).getUTCDay();
 const close=early.has(day)?780:960;
 return {day,hhmm:p.hour+p.minute,minutes,open:day<'2029-01-01'&&weekday>0&&weekday<6&&!holidays.has(day)&&minutes>=570&&minutes<=close}
}
function evaluate(symbol,m,time){
 if(!m||m.symbol!==symbol||m.currency!=='USD')throw Error('bad-symbol');
 const price=m.regularMarketPrice,previous=m.previousClose??m.chartPreviousClose,ts=m.regularMarketTime*1000;
 if(![price,previous,ts].every(x=>Number.isFinite(x)&&x>0))throw Error('bad-data');
 const age=Math.round((time-ts)/1000),stamp=slot(ts),now=slot(time);
 const fresh=age>=-60&&age<=1200&&stamp.day===now.day&&stamp.open;
 const pct=100*(price/previous-1);
 return {symbol,price,previous,ts:new Date(ts).toISOString(),ageSeconds:age,changePct:+pct.toFixed(4),status:fresh?'ok':'stale',threshold:fresh&&Math.abs(pct)>=2};
}
async function yahoo(symbol,now){
 try{
  const r=await fetch('https://query1.finance.yahoo.com/v8/finance/chart/'+symbol+'?range=1d&interval=15m&includePrePost=false',{signal:AbortSignal.timeout(5500),redirect:'manual',headers:{Accept:'application/json'}});
  if(!r.ok)return {symbol,status:'http-'+r.status};
  const data=await r.json();
  return evaluate(symbol,data.chart?.result?.[0]?.meta,now)
 }catch(e){return {symbol,status:['bad-symbol','bad-data'].includes(e.message)?e.message:'unavailable'}}
}
function nasdaqTime(raw){
 const m=/([a-z]{3})[a-z]*\s+(\d{1,2}),?\s+(\d{4}),?\s+(?:at\s+)?(\d{1,2}):(\d{2})(?::(\d{2}))?\s*(AM|PM)\s+E(?:S|D)?T/i.exec(raw);
 if(!m)return NaN;
 const month='jan feb mar apr may jun jul aug sep oct nov dec'.split(' ').indexOf(m[1].toLowerCase());
 const mins=(+m[4]%12+(m[7].toUpperCase()==='PM'?12:0))*60+(+m[5]);
 if(month<0||mins<570||mins>960)return NaN;
 const t=Date.UTC(+m[3],month,+m[2],0,mins,+m[6]||0);
 return [4,5].map(o=>t+3600000*o).find(x=>slot(x).minutes===mins)/1000
}
function priceNumber(x){return typeof x==='number'?x:/^[+$\d,.\-]+$/.test(x)?Number(x.replace(/[$,]/g,'')):NaN}
function parseExchange(symbol,html,now){
 const txt=html.replace(/<script[^>]*>[\s\S]*?<\/script>/gi,' ').replace(/<[^>]*>/g,' ').replace(/&nbsp;/gi,' ').replace(/\s+/g,' ').replace(/−/g,'-');
 const head=txt.split(/Overnight|Pre-market|After-hours/i).find(x=>x.includes(symbol)&&/stock (NYSE|NASDAQ) ETF/i.test(x))||'';
 const m=/stock (?:NYSE|NASDAQ) ETF (?:At Close |Market Open |Regular Market |Intraday |Live |Open )?([a-z]{3} \d{1,2}, \d{4} \d{1,2}:\d\d:\d\d [AP]M E[DS]T) ([\d,.]+) USD\s*([+-]?)\s*([\d.]+)\s*%\s*\(\s*([+-]?)\s*([\d.]+)\s*\)/i.exec(head);
 if(!m||!new RegExp('\\b'+symbol+'\\b').test(head.slice(Math.max(0,m.index-170),m.index)))throw Error('format');
 const price=priceNumber(m[2]),net=Number(m[5]+m[6]),previous=+(price-net).toFixed(5);
 if(Math.abs(100*net/previous-Number(m[3]+m[4]))>0.02)throw Error('inconsistent');
 return {...evaluate(symbol,{symbol,currency:'USD',regularMarketPrice:price,previousClose:previous,regularMarketTime:nasdaqTime(m[1])},now),source:'ChartExchange'}
}
async function quote(symbol,now){
 let cx;
 try{
 const url='https://chartexchange.com/symbol/'+(symbol==='QQQ'?'nasdaq':'nyse')+'-'+symbol.toLowerCase()+'/';
 const r=await fetch(url,{redirect:'manual',signal:AbortSignal.timeout(6500)});
 if(!r.ok)throw Error('http-'+r.status);
 const val=parseExchange(symbol,(await r.text()).slice(0,150000),now);
 if(val.status==='ok'||!slot(now).open)return val;
 cx='stale';
 }catch(e){cx=e.message.slice(0,40)}

 let reason='';
 try{
  const r=await fetch('https://api.nasdaq.com/api/quote/'+symbol+'/info?assetclass=etf',{headers:{Accept:'application/json'},signal:AbortSignal.timeout(6000)});
  if(!r.ok)reason='http-'+r.status;
  else{
   const d=(await r.json()).data,q=d?.primaryData;
   const price=priceNumber(q?.lastSalePrice),net=priceNumber(q?.netChange);
   const meta={symbol:d?.symbol,currency:'USD',regularMarketPrice:price,previousClose:price-net,regularMarketTime:nasdaqTime(q?.lastTradeTimestamp)};
   const val=evaluate(symbol,meta,now);
   if(val.status==='ok'||!slot(now).open)return {...val,source:'Nasdaq',realTime:q.isRealTime===true};
   reason='stale'
  }
 }catch(e){reason=e.name+':'+e.message.slice(0,65)}
 const v=await yahoo(symbol,now);
 return {...v,source:'Yahoo Finance',nasdaq:reason,chartExchange:cx};
}

// ms: the scheduled time of the tick. Every tick may ask: it works on the quarter hours of the open market only.
export async function snapshot(ms, env) {
 const current=slot(ms);
 if((!current.open||current.minutes%15!==0))return null;
 const key='ny:'+current.day+':'+current.hhmm;
 if(await env.WATCH.get(key))return null;
 const now=Date.now();
 const quotes=await Promise.all(symbols.map(s=>quote(s,now)));
 const record={mode:'paper-only',source:'ChartExchange / Nasdaq / Yahoo Finance',scheduled:new Date(ms).toISOString(),checked:new Date(now).toISOString(),ny:current,quotes};
 await env.WATCH.put(key,JSON.stringify(record),{expirationTtl:2592000});
 return record;
}
