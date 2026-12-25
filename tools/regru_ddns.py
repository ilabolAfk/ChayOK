#!/usr/bin/env python3
"""Обновляет A-запись chayok.just-sources.com на текущий внешний IP роутера (REG.API 2).

Сначала сверяет DNS через DoH (dns.google / cloudflare-dns.com) без обращения к REG.API.
REG.API вызывается только если запись отличается или DNS не проверился.
При лимите REG.API (IP_EXCEEDED_ALLOWED_CONNECTION_RATE) скрипт делает паузу на час
и не дёргает API каждую минуту.
"""
import fcntl
import json
import os
import re
import socket
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

DOMAIN = "just-sources.com"
SUBDOMAIN = "chayok"
HOST = SUBDOMAIN + "." + DOMAIN
API = "https://api.reg.ru/api/regru2"
SECRETS = "/home/pi/ChayOK/secrets/regru.txt"
STATE = "/home/pi/ChayOK/secrets/regru_ddns_state.json"
LOCK = "/tmp/regru_ddns.lock"
UPNP_CTRL = "http://192.168.1.1:1900/ctl/IPConn"
UPNP_SVC = "urn:schemas-upnp-org:service:WANIPConnection:1"
DOH_URLS = (
    "https://dns.google/resolve?name=%s&type=A",
    "https://cloudflare-dns.com/dns-query?name=%s&type=A",
)
RATE_LIMIT_COOLDOWN = 3600

IPV4_RE = re.compile(r"^(?:\d{1,3}\.){3}\d{1,3}$")


def log(msg):
    print("%s %s" % (time.strftime("%Y-%m-%d %H:%M:%S"), msg), flush=True)


def load_creds():
    creds = {}
    with open(SECRETS, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            if "=" in line:
                k, v = line.split("=", 1)
                creds[k.strip()] = v.strip()
    if not creds.get("username") or not creds.get("password"):
        raise RuntimeError("в %s нужны строки username=... и password=..." % SECRETS)
    return creds["username"], creds["password"]


def load_state():
    try:
        with open(STATE, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_state(data):
    try:
        tmp = STATE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
        os.replace(tmp, STATE)
    except OSError:
        pass


def valid_ip(ip):
    if not ip or not IPV4_RE.match(ip):
        return False
    return all(0 <= int(p) <= 255 for p in ip.split("."))


def public_ip_upnp():
    body = ('<?xml version="1.0"?><s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/" '
            's:encodingStyle="http://schemas.xmlsoap.org/soap/encoding/"><s:Body>'
            '<u:GetExternalIPAddress xmlns:u="%s"></u:GetExternalIPAddress></s:Body></s:Envelope>' % UPNP_SVC)
    req = urllib.request.Request(UPNP_CTRL, data=body.encode(), headers={
        "Content-Type": 'text/xml; charset="utf-8"',
        "SOAPAction": '"%s#GetExternalIPAddress"' % UPNP_SVC,
    })
    xml = urllib.request.urlopen(req, timeout=5).read().decode("utf-8", "replace")
    m = re.search(r"<NewExternalIPAddress>([^<]+)</NewExternalIPAddress>", xml)
    return m.group(1).strip() if m else None


def public_ip_http():
    for url in ("https://api.ipify.org", "https://ifconfig.me/ip", "https://icanhazip.com"):
        try:
            ip = urllib.request.urlopen(url, timeout=8).read().decode().strip()
            if valid_ip(ip):
                return ip
        except Exception:
            continue
    return None


def get_public_ip():
    for fn in (public_ip_upnp, public_ip_http):
        try:
            ip = fn()
            if valid_ip(ip):
                return ip
        except Exception as e:
            log("не удалось получить IP через %s: %s" % (fn.__name__, e))
    return None


def resolve_a_doh(host=None):
    """A-записи через DoH (или системный резолвер). None — не удалось проверить."""
    host = host or HOST
    for template in DOH_URLS:
        try:
            url = template % urllib.parse.quote(host)
            req = urllib.request.Request(url, headers={
                "Accept": "application/dns-json",
                "User-Agent": "ChayOK-DDNS/1.0",
            })
            raw = urllib.request.urlopen(req, timeout=8).read().decode("utf-8", "replace")
            data = json.loads(raw)
            ips = []
            for answer in data.get("Answer", []) or []:
                if answer.get("type") == 1:
                    value = str(answer.get("data", "")).strip()
                    if valid_ip(value):
                        ips.append(value)
            if ips:
                return sorted(set(ips))
        except Exception:
            continue
    try:
        infos = socket.getaddrinfo(host, None, socket.AF_INET)
        return sorted({info[4][0] for info in infos if valid_ip(info[4][0])})
    except OSError:
        return None


def api_call(user, pwd, category, method, payload):
    form = {
        "username": user,
        "password": pwd,
        "output_format": "json",
        "input_format": "json",
        "input_data": json.dumps(payload, ensure_ascii=False),
    }
    req = urllib.request.Request("%s/%s/%s" % (API, category, method),
                                 data=urllib.parse.urlencode(form).encode(),
                                 method="POST",
                                 headers={"Content-Type": "application/x-www-form-urlencoded"})
    try:
        body = urllib.request.urlopen(req, timeout=30).read().decode("utf-8")
    except urllib.error.HTTPError as e:
        raise RuntimeError("HTTP %s: %s" % (e.code, e.read().decode("utf-8", "replace")[:500]))
    res = json.loads(body)
    if res.get("result") != "success":
        raise RuntimeError("%s/%s: %s" % (category, method, json.dumps(res, ensure_ascii=False)[:500]))
    return res.get("answer", {})


def norm_sub(name):
    name = (name or "").strip().lower().rstrip(".")
    if name == DOMAIN:
        return "@"
    if name.endswith("." + DOMAIN):
        return name[: -(len(DOMAIN) + 1)]
    return name


def current_a_records(user, pwd):
    ans = api_call(user, pwd, "zone", "get_resource_records",
                   {"domains": [{"dname": DOMAIN}]})
    ips = []
    for d in ans.get("domains", []):
        for rr in d.get("rrs", []):
            if str(rr.get("type", "")).upper() != "A":
                continue
            sub = rr.get("subname", rr.get("subdomain", rr.get("name", "")))
            if norm_sub(sub) == SUBDOMAIN:
                ips.append(str(rr.get("content", "")).strip())
    return sorted(set(ips))


def update_via_api(user, pwd, ip):
    dns_ips = current_a_records(user, pwd)
    if dns_ips == [ip]:
        return True, dns_ips
    log("обновляю: DNS=%s -> IP=%s" % (dns_ips or "нет A", ip))
    if ip not in dns_ips:
        api_call(user, pwd, "zone", "add_alias",
                 {"domains": [{"dname": DOMAIN}], "subdomain": SUBDOMAIN, "ipaddr": ip})
    for old in dns_ips:
        if old != ip:
            api_call(user, pwd, "zone", "remove_record",
                     {"domains": [{"dname": DOMAIN}], "subdomain": SUBDOMAIN,
                      "record_type": "A", "content": old})
    now_ips = current_a_records(user, pwd)
    log("итог: DNS=%s" % (now_ips or "нет A"))
    return now_ips == [ip], now_ips


def is_rate_limit(message):
    text = str(message)
    return ("IP_EXCEEDED_ALLOWED_CONNECTION_RATE" in text
            or "ACCESS_DENIED_FROM_IP" in text)


def main():
    with open(LOCK, "w") as lf:
        try:
            fcntl.flock(lf, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return 0
        now = time.time()
        state = load_state()
        ip = get_public_ip()
        if not ip:
            log("ERROR: не удалось определить внешний IP")
            return 1

        dns_ips = resolve_a_doh()
        if dns_ips == [ip]:
            state.update({"ip": ip, "checked": now})
            save_state(state)
            return 0

        cooldown_until = float(state.get("cooldown_until") or 0)
        if now < cooldown_until:
            return 0

        user, pwd = load_creds()
        if dns_ips is not None:
            log("DNS=%s, IP=%s — проверяю REG.API" % (dns_ips or "нет A", ip))
        try:
            ok, now_ips = update_via_api(user, pwd, ip)
        except RuntimeError as exc:
            if is_rate_limit(exc):
                until = now + RATE_LIMIT_COOLDOWN
                state.update({"ip": ip, "checked": now, "cooldown_until": until,
                              "error": "rate_limit"})
                save_state(state)
                log("лимит REG.API — пауза до %s" %
                    time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(until)))
                return 0
            raise
        if ok:
            state.update({"ip": ip, "checked": now, "cooldown_until": 0,
                          "error": ""})
            save_state(state)
            return 0
        state.update({"ip": ip, "checked": now, "error": "mismatch"})
        save_state(state)
        return 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as e:
        log("ERROR: %s" % e)
        sys.exit(1)