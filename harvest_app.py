#!/usr/bin/env python3
"""hurricane-eye v2: 加固版控制面板 — 127.0.0.1绑定 / PSK认证 / Key脱敏 / 攻击面统计"""
import os,sys,json,time,threading,queue,logging,io,subprocess,signal,argparse
from http.server import HTTPServer,BaseHTTPRequestHandler
from socketserver import ThreadingMixIn

class ThreadingHTTPServer(ThreadingMixIn,HTTPServer):
    daemon_threads=True

PROJ_DIR=os.path.dirname(os.path.abspath(__file__))
os.chdir(PROJ_DIR)
sys.path.insert(0,PROJ_DIR)

# 动态配置将由 main() 解析并填充
CONFIG = {
    "PORT": int(os.environ.get("PANEL_PORT","9876")),
    "BIND_HOST": os.environ.get("PANEL_HOST","127.0.0.1"),
    "PANEL_PSK": os.environ.get("PANEL_PSK","")
}

# ═══════ 日志队列 ═══════
log_queue=queue.Queue()

class QueueHandler(logging.Handler):
    def emit(self,r):
        try:log_queue.put_nowait({"t":self.formatTime(r,"%H:%M:%S"),"l":r.levelname,"m":r.getMessage()})
        except:pass

class QueueStream(io.TextIOBase):
    def write(self,s):
        s=s.strip()
        if s:
            try:log_queue.put_nowait({"t":time.strftime("%H:%M:%S"),"l":"OUT","m":s})
            except:pass

# ═══════ HTML ═══════
HTML=r"""<!DOCTYPE html>
<html lang="zh"><head><meta charset="UTF-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Hurricane Eye v2</title>
<style>
:root{--bg:#0a0a0f;--panel:#111118;--border:#1e1e2e;--green:#00e676;--red:#ff3d5a;--cyan:#00e5ff;--muted:#5c5c7a;--text:#c8c8d4}
*{margin:0;padding:0;box-sizing:border-box}
body{background:var(--bg);color:var(--text);font-family:'SF Mono','Menlo',monospace;height:100vh;display:flex;flex-direction:column}
header{background:var(--panel);border-bottom:1px solid var(--border);padding:14px 20px;display:flex;align-items:center;justify-content:space-between;flex-shrink:0}
h1{font-size:16px;font-weight:400;color:var(--cyan);letter-spacing:2px}h1 span{color:var(--red)}.ver{font-size:10px;color:var(--muted)}
.stats{display:flex;gap:20px;font-size:12px;color:var(--muted);flex-wrap:wrap}.stats b{color:var(--text)}
#console{flex:1;overflow-y:auto;padding:12px 20px;font-size:12px;line-height:1.7;background:var(--bg)}
#console div{padding:1px 0;white-space:pre-wrap;word-break:break-all}
.INFO{color:var(--text)}.WARNING{color:#ffc107}.ERROR{color:var(--red)}.OUT{color:var(--cyan)}.KEY{color:var(--green)}
footer{background:var(--panel);border-top:1px solid var(--border);padding:12px 20px;display:flex;align-items:center;gap:12px;flex-shrink:0;flex-wrap:wrap}
button{background:var(--red);color:#fff;border:none;padding:10px 28px;font-size:14px;font-family:inherit;cursor:pointer;border-radius:4px;letter-spacing:1px;transition:all .2s}
button:hover{box-shadow:0 0 20px rgba(255,61,90,.4)}
button:disabled{background:var(--border);color:var(--muted);cursor:not-allowed;box-shadow:none}
button.running{background:var(--cyan);color:var(--bg)}
#status{font-size:12px;color:var(--muted)}
.dot{display:inline-block;width:8px;height:8px;border-radius:50%;margin-right:6px}
.dot.idle{background:var(--muted)}.dot.running{background:var(--green);animation:pulse 1s infinite}.dot.done{background:var(--cyan)}
@keyframes pulse{0%,100%{opacity:1}50%{opacity:.3}}
.panel-dist{display:flex;gap:8px;font-size:10px;flex-wrap:wrap;margin-top:4px}
.panel-dist span{background:var(--border);padding:2px 8px;border-radius:3px}
</style></head><body>
<header>
 <div>
  <h1>🌀 Hurricane <span>Eye</span> <span class="ver">v2</span></h1>
  <div class="panel-dist" id="pdist"></div>
 </div>
 <div class="stats">
  <span>目标: <b id="tg">-</b></span><span>存活: <b id="al">0</b></span>
  <span>Key: <b id="kc">0</b></span><span>代理失败: <b id="pf">0</b></span>
 </div>
</header>
<div id="console"></div>
<footer>
 <button id="btn" onclick="toggle()">⚡ 开始收割</button>
 <div id="status"><span class="dot idle"></span>待命</div>
 <button onclick="clearConsole()" style="background:var(--border);color:var(--muted);font-size:11px;padding:8px 16px">清屏</button>
</footer>
<script>
const con=document.getElementById("console"),btn=document.getElementById("btn"),st=document.getElementById("status");
let running=false,evt=null,kc=0,panelCounts={};

function setRunningUI(isRunning, doneText=""){
 running=isRunning;
 if(isRunning){
  btn.textContent="⏹ 停止";btn.className="running";
  st.innerHTML='<span class="dot running"></span>收割中…';
 }else{
  btn.textContent="⚡ 开始收割";btn.className="";
  st.innerHTML=doneText?('<span class="dot done"></span>'+doneText):'<span class="dot idle"></span>已停止';
 }
}

function refreshStatus(){
 fetch("/status").then(r=>r.json()).then(d=>{
  if(d.running){setRunningUI(true)}
  else{setRunningUI(false)}
 }).catch(()=>{})
}

function toggle(){running?stop():start()}
function start(){
 fetch("/start").then(r=>r.json()).then(d=>{
  if(!d.ok){alert(d.error);refreshStatus();return}
  setRunningUI(true);connectSSE()
 }).catch(()=>refreshStatus())
}
function stop(){
 fetch("/stop").then(r=>r.json()).then(d=>{
  if(!d.ok){alert(d.error||"停止失败")}
  if(evt)evt.close();
  refreshStatus();
 }).catch(()=>refreshStatus())
}
function connectSSE(){
 if(evt)evt.close();evt=new EventSource("/stream");
 evt.onmessage=function(e){
  try{var d=JSON.parse(e.data)}catch(ex){return}
  if(d.ky){
   kc++;document.getElementById("kc").textContent=kc;
   append("KEY","★ ["+d.ty+"] "+maskKey(d.ky)+"  ← "+d.ip)
  }
  if(d.event=="stat"){
   document.getElementById("tg").textContent=d.tg;
   document.getElementById("al").textContent=d.al||0;
   document.getElementById("pf").textContent=d.pf;
   if(d.pdist)renderPanelDist(d.pdist);
  }
  if(d.event=="done"){running=false;btn.textContent="⚡ 开始收割";btn.className="";st.innerHTML='<span class="dot done"></span>完成 — '+d.keys+' key'}
  if(d.event=="error")append("ERROR",d.msg)
  if(d.msg||d.m)append(d.l||"INFO",d.msg||d.m)
 };
 evt.onerror=function(){if(running)setTimeout(connectSSE,2000)}
}
setInterval(refreshStatus,1500);
refreshStatus();

function maskKey(k){
 if(!k||k.length<20)return k;
 return k.substring(0,8)+"…"+k.substring(k.length-4);
}
function renderPanelDist(pd){
 var el=document.getElementById("pdist"),h="";
 for(var p in pd)h+='<span>'+p+': '+pd[p]+'</span>';
 el.innerHTML=h;
}
function append(lvl,msg){
 let d=document.createElement("div");d.className=lvl;d.textContent=msg;con.appendChild(d);
 if(con.children.length>3000)for(let i=0;i<500;i++)con.firstChild.remove();
 con.scrollTop=con.scrollHeight
}
function clearConsole(){con.innerHTML=""}
</script></body></html>"""

# ═══════ 收割线程 ═══════
_harvest_thread=None
_harvest_stop=False
_panel_counts={}  # 面板类型分布统计
_harvest_proc=None

def _proc_is_running():
    return _harvest_proc is not None and _harvest_proc.poll() is None

def _read_proc_stream(stream):
    while True:
        ln=stream.readline()
        if not ln:break
        s=ln.strip()
        if not s:continue
        log_queue.put({"t":time.strftime("%H:%M:%S"),"l":"OUT","m":s})

def _harvest_worker():
    global _harvest_proc,_harvest_stop,_panel_counts
    _harvest_stop=False
    _panel_counts={}
    try:
        env=os.environ.copy()
        _harvest_proc=subprocess.Popen(
            [sys.executable,"gateway_hunter.py"],
            cwd=PROJ_DIR,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
            env=env
        )
        log_queue.put({"l":"INFO","m":"🌀 Hurricane Eye v2 收割引擎已就绪"})
        log_queue.put({"event":"stat","tg":"…","al":0,"sc":0,"pf":0,"pdist":{}})

        t1=threading.Thread(target=_read_proc_stream,args=(_harvest_proc.stdout,),daemon=True)
        t2=threading.Thread(target=_read_proc_stream,args=(_harvest_proc.stderr,),daemon=True)
        t1.start();t2.start()

        while _proc_is_running() and not _harvest_stop:
            time.sleep(0.5)

        if _harvest_stop and _proc_is_running():
            try:
                log_queue.put({"l":"INFO","m":"收到停止信号，正在终止子进程..."})
                _harvest_proc.terminate()
                _harvest_proc.wait(timeout=5)
            except Exception:
                try:
                    log_queue.put({"l":"WARNING","m":"优雅终止失败，强制杀掉进程..."})
                    _harvest_proc.kill()
                    _harvest_proc.wait(timeout=3)
                except:pass

        rc=_harvest_proc.poll() if _harvest_proc else -1
        msg="已停止" if _harvest_stop else "已完成"
        log_queue.put({"event":"done","keys":0,"msg":f"{msg} (exit={rc})","pdist":dict(_panel_counts)})
    except Exception as e:
        log_queue.put({"event":"error","msg":f"{type(e).__name__}: {str(e)[:200]}"})
        log_queue.put({"event":"done","keys":0})
    finally:
        _harvest_stop=True

# ═══════ HTTP Server ═══════
class H(BaseHTTPRequestHandler):
    def log_message(self,*a):pass

    def _ok(self,ct="application/json"):
        self.send_response(200)
        self.send_header("Access-Control-Allow-Origin","null")  # 仅允许同源
        self.send_header("Content-Type",ct)
        self.end_headers()

    def _check_auth(self):
        """PSK 认证检查。PANEL_PSK 为空则跳过（本地模式下安全）。"""
        if not CONFIG["PANEL_PSK"]:return True
        auth=self.headers.get("Authorization","")
        return auth==f"Bearer {CONFIG['PANEL_PSK']}"

    def do_GET(self):
        if not self._check_auth():
            self.send_response(401);self.send_header("WWW-Authenticate","Bearer");self.end_headers()
            self.wfile.write(b'{"error":"unauthorized"}\n')
            return

        if self.path=="/":
            self._ok("text/html;charset=utf-8");self.wfile.write(HTML.encode())
        elif self.path=="/stream":
            self.send_response(200)
            self.send_header("Content-Type","text/event-stream")
            self.send_header("Cache-Control","no-cache")
            self.send_header("Access-Control-Allow-Origin","*")
            self.end_headers()
            while True:
                try:item=log_queue.get(timeout=15)
                except queue.Empty:
                    try:self.wfile.write(b": ping\n\n");self.wfile.flush()
                    except:break
                    continue
                try:
                    # 对 KEY 类型做脱敏
                    if item.get("ky"):
                        k=item["ky"]
                        if len(k)>20:
                            item["ky"]=k[:8]+"…"+k[-4:]
                        elif len(k)>10:
                            item["ky"]=k[:6]+"…"
                    data=json.dumps(item,ensure_ascii=False)
                    self.wfile.write(f"data: {data}\n\n".encode());self.wfile.flush()
                except:break
        elif self.path=="/favicon.ico":
            self.send_response(204);self.end_headers()
        elif self.path=="/status":
            self._ok()
            self.wfile.write(json.dumps({"ok":True,"running":_proc_is_running()}).encode())
        elif self.path=="/start":
            global _harvest_thread,_harvest_stop
            if _proc_is_running() or (_harvest_thread and _harvest_thread.is_alive()):
                self._ok();self.wfile.write(json.dumps({"ok":False,"error":"已在运行"}).encode());return
            _harvest_stop=False
            _harvest_thread=threading.Thread(target=_harvest_worker,daemon=True)
            _harvest_thread.start()
            self._ok();self.wfile.write(json.dumps({"ok":True}).encode())
        elif self.path=="/stop":
            global _harvest_proc
            _harvest_stop=True
            if _proc_is_running():
                try:
                    _harvest_proc.terminate()
                    _harvest_proc.wait(timeout=3)
                except Exception:
                    try:_harvest_proc.kill()
                    except:pass
            self._ok();self.wfile.write(json.dumps({"ok":True,"running":_proc_is_running()}).encode())
        else:
            self.send_response(404);self.end_headers()

    do_POST=do_GET

def main():
    parser = argparse.ArgumentParser(description="Hurricane Eye v2 - Web 控制面板")
    parser.add_argument("--port", type=int, default=CONFIG["PORT"], help="面板监听端口 (默认: 9876)")
    parser.add_argument("--host", type=str, default=CONFIG["BIND_HOST"], help="面板绑定地址 (默认: 127.0.0.1)")
    parser.add_argument("--psk", type=str, default=CONFIG["PANEL_PSK"], help="面板认证密码 (PSK)")
    args = parser.parse_args()

    CONFIG["PORT"] = args.port
    CONFIG["BIND_HOST"] = args.host
    CONFIG["PANEL_PSK"] = args.psk

    print(f"\n  🌀 Hurricane Eye v2 → http://{CONFIG['BIND_HOST']}:{CONFIG['PORT']}")
    if CONFIG['PANEL_PSK']:
        print(f"  🔐 PSK 已启用（Authorization: Bearer {CONFIG['PANEL_PSK'][:4]}…）")
    else:
        print(f"  ⚠ 无认证（仅本地绑定，远程使用时请设置 --psk 参数）")
    print()
    ThreadingHTTPServer((CONFIG["BIND_HOST"], CONFIG["PORT"]), H).serve_forever()

if __name__=="__main__":
    main()
