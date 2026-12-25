#!/usr/bin/env python3
"""Обновляет A-запись chayok.just-sources.com на текущий внешний IP роутера (REG.API 2)."""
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
API = "https://api.reg.ru/api/regru2"
SECRETS = "/home/pi/ChayOK/secrets/regru.txt"
LOCK = "/tmp/regru_ddns.lock"
UPNP_CTRL = "http://192.168.1.1:1900/ctl/IPConn"
UPNP_SVC = "urn:schemas-upnp-org:service:WANIPConnection:1"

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


def main():
    with open(LOCK, "w") as lf:
        try:
            fcntl.flock(lf, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return 0
        user, pwd = load_creds()
        ip = get_public_ip()
        if not ip:
            log("ERROR: не удалось определить внешний IP")
            return 1
        dns_ips = current_a_records(user, pwd)
        if dns_ips == [ip]:
            return 0
        log("обновляю: DNS=%s -> IP=%s" % (dns_ips or "нет A", ip))
        if ip not in dns_ips:
            api_call(user, pwd, "zone", "add_alias",
                     {"domains": [{"dname": DOMAIN}], "subdomain": SUBDOMAIN, "ipaddr": ip})
        for old in dns_ips:
            if old != ip:
                api_call(user, pwd, "zone", "remove_record",
                         {"domains": [{"dname": DOMAIN}], "subdomain": SUBDOMAIN,
                          "record_type": "A", "content": old})
        now = current_a_records(user, pwd)
        log("итог: DNS=%s" % (now or "нет A"))
        return 0 if now == [ip] else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as e:
        log("ERROR: %s" % e)
        sys.exit(1)