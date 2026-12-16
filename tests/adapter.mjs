const CODER_ID="stub";
const jsonResponse=(data,status)=>Response.json(data,{status});
const bytesToBase64=bytes=>Buffer.from(bytes).toString('base64');
const studioHandler={async fetch(req,env){
 if(new URL(req.url).pathname==='/api/chat')return fetch('https://example.invalid/');
 if(req.headers.get('authorization')!=='Bearer '+env.MYAI_ACCESS_TOKEN)return new Response('{}',{status:401});
 return agentRoute(req,env,'https://mjeed279.github.io');
}};
export default studioHandler;
