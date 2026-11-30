#!/usr/bin/env python3
"""Run an HTTP-aware program through the current hotspot gateway's proxy."""

import argparse
import http.client
import ipaddress
import json
import os
import re
import socket
import ssl
import subprocess
import sys
from urllib.parse import urlsplit


def gateway_route():
    # Ask the kernel for the selected route, rather than choosing the first
    # default entry, which may belong to a disconnected USB or VPN interface.
    result = subprocess.run(
        ['ip', '-j', '-4', 'route', 'get', '1.1.1.1'],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        encoding='utf-8', timeout=5, check=True)
    routes = json.loads(result.stdout)
    if not routes or not routes[0].get('gateway'):
        raise ValueError('当前出口路由没有 IPv4 网关；请用 --host 指定代理主机')
    route = routes[0]
    gateway = str(ipaddress.IPv4Address(route['gateway']))
    return gateway, route.get('dev', 'unknown')


def proxy_url(host, port):
    host = host.strip().strip('[]')
    try:
        address = ipaddress.ip_address(host)
        authority = '[{}]'.format(address) if address.version == 6 else str(address)
    except ValueError:
        if not re.fullmatch(r'[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?', host):
            raise ValueError('代理主机应是 IP 或主机名，不能包含协议、路径或认证信息')
        authority = host
    return 'http://{}:{}'.format(authority, port)


def proxy_environment(original, url):
    env = dict(original)
    for key in ['HTTP_PROXY', 'HTTPS_PROXY', 'http_proxy', 'https_proxy']:
        env[key] = url
    # Avoid an inherited SOCKS proxy or NO_PROXY=* silently changing this run.
    for key in ['ALL_PROXY', 'all_proxy']:
        env.pop(key, None)
    for key in ['NO_PROXY', 'no_proxy']:
        env[key] = 'localhost,127.0.0.1,::1'
    return env


def check_https(host, port, url, timeout):
    target = urlsplit(url)
    if (target.scheme != 'https' or not target.hostname or
            target.username is not None or target.password is not None):
        raise ValueError('--test-url 必须是无认证信息的 HTTPS 地址')
    # HTTP CONNECT goes to the gateway. TLS is then verified against the target
    # hostname; this does not rely on proxy variables or local target DNS.
    connection = http.client.HTTPSConnection(
        host, port, timeout=timeout, context=ssl.create_default_context())
    connection.set_tunnel(target.hostname, target.port or 443)
    try:
        path = target.path or '/'
        if target.query:
            path += '?' + target.query
        connection.request('HEAD', path)
        return connection.getresponse().status
    finally:
        connection.close()


def main(argv=None):
    parser = argparse.ArgumentParser(
        description='自动读取热点网关，仅为启动的程序设置 HTTP/HTTPS 代理。')
    parser.add_argument('--host', default='gateway',
                        help='默认 gateway 自动读取；也可指定代理电脑的 IP 或主机名')
    parser.add_argument('--port', type=int, default=7890)
    parser.add_argument('--timeout', type=float, default=8)
    parser.add_argument('--check', action='store_true', help='检查 TCP、HTTP CONNECT 和 TLS')
    parser.add_argument('--test-url', default='https://www.cloudflare.com/cdn-cgi/trace',
                        help='--check 使用的 HTTPS 目标；仅请求响应头')
    parser.add_argument('command', nargs=argparse.REMAINDER,
                        help='-- 后写需要通过代理启动的命令')
    args = parser.parse_args(argv)
    if not 1 <= args.port <= 65535:
        parser.error('--port 应在 1–65535 之间')
    if not 0 < args.timeout <= 60:
        parser.error('--timeout 应大于 0 且不超过 60 秒')
    command = args.command
    if command[:1] == ['--']:
        command = command[1:]
    if not args.check and not command:
        parser.error('请使用 --check 检查，或在 -- 后指定命令')
    try:
        if args.host == 'gateway':
            host, interface = gateway_route()
            print('当前出口：{}，网关：{}'.format(interface, host), file=sys.stderr, flush=True)
        else:
            host = args.host.strip().strip('[]')
        url = proxy_url(host, args.port)
        with socket.create_connection((host, args.port), timeout=args.timeout):
            pass
        print('本次程序使用代理：{}'.format(url), file=sys.stderr, flush=True)
        if args.check:
            status = check_https(host, args.port, args.test_url, args.timeout)
            print('代理 HTTPS 检查通过：HTTP {}，TLS 证书校验正常。'.format(status),
                  flush=True)
        if command:
            os.execvpe(command[0], command, proxy_environment(os.environ, url))
        return 0
    except (OSError, ValueError, subprocess.SubprocessError, http.client.HTTPException) as exc:
        print('代理启动失败：{}。命令未启动；请检查电脑代理、端口和防火墙。'.format(exc),
              file=sys.stderr, flush=True)
        return 1


if __name__ == '__main__':
    sys.exit(main())
