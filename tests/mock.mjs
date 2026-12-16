import {DatabaseSync} from 'node:sqlite';
import handler from './fixture.mjs';
const db=new DatabaseSync(':memory:');
const env={MY_AI_MEMORY:{prepare(s){let q=db.prepare(s),args=[];return {bind(...a){args=a;return this},run(){return q.run(...args)},first(){return q.get(...args)},all(){return {results:q.all(...args)}}}}},MYAI_ACCESS_TOKEN:'test',GROQ_API_KEY:'fake',AI:{run:async()=>({response:'test result'})}};
const call=async (b,token='test')=>{let r=await handler.fetch(new Request('https://local/api/agents',{method:'POST',headers:{Origin:'https://mjeed279.github.io',Authorization:'Bearer '+token},body:JSON.stringify(b)}),env);return [r.status,await r.json()]};
export {call,env,db};
