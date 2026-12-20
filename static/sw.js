// Network only. Never cache personal pages, API data, files or failed writes.
const offline = `<!doctype html>
<html lang="uk">
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="theme-color" content="#142138">
<title>CVIT CRM · Немає зв’язку</title>
<style>
*{box-sizing:border-box}body{margin:0;min-height:100vh;min-height:100dvh;display:grid;place-items:center;background:#f1f4fb;color:#192541;font:16px/1.5 system-ui;padding:16px}
main{max-width:460px;background:white;border-radius:24px;padding:clamp(22px,6vw,36px);box-shadow:0 12px 50px #22365b15}
strong{color:#574eb9}h1{line-height:1.2;font-size:26px}p{color:#52607a}
button{font:600 16px system-ui;padding:14px 18px;width:100%;border-radius:14px;border:0;background:#534ab2;color:white;cursor:pointer}
@media(prefers-color-scheme:dark){body{background:#101727;color:#fff}main{background:#202c43}p{color:#d6dcef}strong{color:#c2bafa}}
</style>
<main><strong>CVIT CRM</strong><h1>Сервер недоступний</h1>
<p>Перевірте підключення до мережі компанії та спробуйте знову. Коли зв’язок відновиться, ви зможете повернутися до цієї сторінки.</p>
<button type="button" onclick="location.reload()">Спробувати знову</button>
</main></html>`;

self.addEventListener("activate",event=>event.waitUntil(self.clients.claim()));
self.addEventListener("fetch",event=>{
  const request=event.request;
  if(request.method!=="GET"||request.mode!=="navigate")return;
  const url=new URL(request.url);
  if(url.origin!==self.location.origin||/^\/(crm\/)?(api|static)(\/|$)/.test(url.pathname))return;
  event.respondWith(fetch(request).catch(()=>new Response(offline,{
    status:503,
    headers:{"Content-Type":"text/html; charset=utf-8","Cache-Control":"no-store"},
  })));
});
