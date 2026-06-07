import requests,urllib3;urllib3.disable_warnings()
s=requests.Session();s.verify=False
BASE='http://106.15.58.163:18063'
r=s.post(f'{BASE}/login',json={'username':'admin','password':'CmcC4dm1n5591'},timeout=10)
tok=r.json().get('token','')
auth={'Authorization':f'Bearer {tok}'}

r=s.get(f'{BASE}/config',headers=auth,timeout=10)
print('=== /config ===')
print(r.text)

r2=s.get(f'{BASE}/v1/models',headers=auth,timeout=10)
print('\n=== /v1/models ===')
print(r2.text[:500])

print('\n=== /v1/chat/completions 测试 ===')
r3=s.post(f'{BASE}/v1/chat/completions',json={'model':'gpt-3.5-turbo','messages':[{'role':'user','content':'hi'}],'max_tokens':5},headers={**auth,'Content-Type':'application/json'},timeout=15)
print(f'Status: {r3.status_code}')
print(r3.text[:300])
