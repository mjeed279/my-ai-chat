const vm=require('vm'),assert=require('assert/strict'),fs=require('fs'),html=fs.readFileSync("index.html","utf8");
const node=()=>({children:[],style:{},dataset:{},setAttribute(k,v){this[k]=v},addEventListener(){},append(x){this.children.push(x)},querySelector(){return null},showModal(){this.open=true}});
const ui={},$=id=>ui[id]??=node(),chat={},modes=["","code","design"].map(task=>({...node(),dataset:{task}}));
$("workModes").querySelectorAll=()=>modes;
const ctx={document:{createElement:node},$,current:()=>chat,busy:false,setStatus(){},save(){}};
vm.runInNewContext(html.slice(html.indexOf("  const taskMode="),html.indexOf("  function engSync()")),ctx);
for(const b of modes){$("workModes").onclick({target:{closest:()=>b}});assert.equal(chat.specialty,b.dataset.task);assert.equal(b["aria-pressed"],"true")}
let messages=Array.from({length:100},(_,i)=>({role:i%2?"user":"assistant",content:String(i)}));assert(ctx.recentMessages(messages).length<=50);assert.equal(ctx.recentMessages(messages).at(-1).content,'99');
const body=node();ctx.fileTools(body,"<html><script>alert(1)</script></html>","html");body.children[0].children[0].onclick();const frame=$("designView").children[0];assert.equal(frame.sandbox,"");assert(frame.srcdoc.includes("default-src 'none'"));console.log("UI modes, history, preview passed with mock DOM");
