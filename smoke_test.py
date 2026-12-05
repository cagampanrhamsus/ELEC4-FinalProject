import http.cookiejar, urllib.request, urllib.parse, re

BASE = "http://127.0.0.1:5001"
cj = http.cookiejar.CookieJar()
opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))


def get(path):
    r = opener.open(BASE + path, timeout=20)
    return r.status, r.read().decode(), r.geturl()


def post(path, data):
    b = urllib.parse.urlencode(data).encode()
    req = urllib.request.Request(BASE + path, data=b, method="POST")
    try:
        r = opener.open(req, timeout=20)
        return r.status, r.read().decode(), r.geturl(), dict(r.headers)
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode(), e.headers.get("Location"), dict(e.headers)


# 1. Login as household01
s, body, url, hdrs = post("/login", {"username": "household01", "password": "house123"})
print("LOGIN:", s, "| final URL:", url, "| Set-Cookie:", bool(hdrs.get("Set-Cookie")))

# 2. Dashboard
s, body, url = get("/")
print("DASHBOARD:", s, "| URL:", url)
print("  'Monthly usage':", "Monthly usage" in body, "| 'kWh':", "kWh" in body)
m = re.search(r"([\d.,]+)\s*kWh", body)
print("  kWh sample:", m.group(0) if m else "none")

# 3. Readings page
s, body, url = get("/readings")
print("READINGS:", s, "| URL:", url)
print("  'Meter Reading Log':", "Meter Reading Log" in body, "| 'View Meter Readings':", "View Meter Readings" in body)

# 4. API readings (JSON) - check cumulative kwh_used values
s, body, url = get("/api/readings")
print("API /readings:", s)
import json
data = json.loads(body)
if data:
    print("  sample reading:", {k: data[0].get(k) for k in ("id", "meter_reading", "kwh_used", "reading_date")})

print("\nSMOKE TEST COMPLETE")
