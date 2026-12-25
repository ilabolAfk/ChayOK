#!/usr/bin/env python3
"""Следит за A-записью chayok.just-sources.com и предупреждает о смене внешнего IP.

DNS-зоной just-sources.com управляет хостинг reg.ru (ns1.hosting.reg.ru), а не
REG.API регистратора (zone/* возвращает DOMAIN_IS_NOT_USE_REGRU_NSS), поэтому
скрипт не пытается менять запись сам: сверяет IP с DNS через DoH и при
расхождении шлёт письмо через notifier (notify.json) — один раз на каждый новый IP.
"""
import fcntl
import json
import os
import re
import socket
import sys
import time
import urllib.parse
import urllib.request

DOMAIN = "just-sources.com"
SUBDOMAIN = "chayok"
HOST = SUBDOMAIN + "." + DOMAIN
STATE = "/home/pi/ChayOK/secrets/regru_ddns_state.json"
LOCK = "/tmp/regru_ddns.lock"
UPNP_CTRL = "http://192.168.1.1:1900/ctl/IPConn"
UPNP_SVC = "urn:schemas-upnp-org:service:WANIPConnection:1"
DOH_URLS = (
    "https://dns.google/resolve?name=%s&type=A",
    "https://cloudflare-dns.com/dns-query?name=%s&type=A",
)

IPV4_RE = re.compile(r"^(?:\d{1,3}\.){3}\d{1,3}$")


def log(msg):
    print("%s %s" % (time.strftime("%Y-%m-%d %H:%M:%S"), msg), flush=True)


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
        except Exception:
            continue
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


def send_alert(ip, dns_ips):
    try:
        sys.path.insert(0, "/home/pi/ChayOK")
        import notifier
        dns_text = ", ".join(dns_ips) if dns_ips else "нет A-записи"
        notifier.notify(
            "ЧайОК: сменился внешний IP (нужно обновить DNS)",
            "Внешний IP Pi: %s\nDNS %s сейчас: %s\n\n"
            "Обновите A-запись поддомена chayok в панели управления DNS "
            "(reg.ru / ISPmanager). Панель: http://%s:8000/"
            % (ip, HOST, dns_text, ip),
            key="ddns_ip_change_%s" % ip,
        )
        notifier.flush(8)
    except Exception as exc:
        log("не удалось отправить уведомление: %s" % exc)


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
        if dns_ips is None:
            day = time.strftime("%Y-%m-%d")
            if state.get("doh_error_day") != day:
                log("ERROR: не удалось проверить DNS через DoH")
                state["doh_error_day"] = day
                save_state(state)
            return 0

        if dns_ips == [ip]:
            if state.get("pending"):
                log("DNS снова совпадает с IP: %s" % ip)
            state.update({"ip": ip, "checked": now, "pending": None,
                          "doh_error_day": ""})
            save_state(state)
            return 0

        pending = state.get("pending") or {}
        if pending.get("ip") == ip and pending.get("dns") == dns_ips:
            return 0
        log("IP=%s, DNS=%s — запись устарела, шлю уведомление" %
            (ip, ",".join(dns_ips) if dns_ips else "нет A"))
        send_alert(ip, dns_ips)
        state.update({"ip": ip, "checked": now, "doh_error_day": "",
                      "pending": {"ip": ip, "dns": dns_ips, "at": now}})
        save_state(state)
        return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as e:
        log("ERROR: %s" % e)
        sys.exit(1)