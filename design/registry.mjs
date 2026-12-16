import {writeFile} from 'node:fs/promises'
for(const [name,url] of Object.entries({button:'https://ui.shadcn.com/r/styles/new-york-v4/button.json','number-ticker':'https://magicui.design/r/number-ticker.json'})){
 const res=await fetch(url,{signal:AbortSignal.timeout(20000)})
 if(!res.ok)throw Error(name+' '+res.status)
 const json=await res.json()
 if(json.name!==name) throw Error(name)
 const src=json.files.find(f=>f.path.endsWith(name+'.tsx')).content.replace(/from ["'](?:cn|@\/lib\/utils)["']/g,'from "./utils"')
 await writeFile(name+'.tsx',(name==='number-ticker'?'import * as React from "react";\n':'')+src)
}
