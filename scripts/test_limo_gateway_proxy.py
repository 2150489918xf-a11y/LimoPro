"""Portable tests for route selection and process-scoped proxy settings."""

import importlib.util
import io
import json
from pathlib import Path
import subprocess
import unittest
from unittest.mock import patch


spec = importlib.util.spec_from_file_location(
    'gateway_proxy', Path(__file__).with_name('limo-gateway-proxy.py'))
proxy = importlib.util.module_from_spec(spec)
spec.loader.exec_module(proxy)


class GatewayProxyTests(unittest.TestCase):
    def test_kernel_route_is_queried_again_after_gateway_changes(self):
        results = [subprocess.CompletedProcess([], 0, json.dumps([
            {'gateway': host, 'dev': interface}])) for host, interface in
            [('192.168.137.1', 'wlan0'), ('192.168.8.1', 'eth0')]]
        with patch.object(proxy.subprocess, 'run', side_effect=results) as run:
            self.assertEqual(proxy.gateway_route(), ('192.168.137.1', 'wlan0'))
            self.assertEqual(proxy.gateway_route(), ('192.168.8.1', 'eth0'))
            self.assertEqual(run.call_args[0][0],
                             ['ip', '-j', '-4', 'route', 'get', '1.1.1.1'])

    def test_missing_gateway_fails_instead_of_selecting_an_unrelated_interface(self):
        result = subprocess.CompletedProcess([], 0, '[{"dev":"tun0"}]')
        with patch.object(proxy.subprocess, 'run', return_value=result):
            with self.assertRaises(ValueError):
                proxy.gateway_route()

    def test_child_environment_has_both_casings_and_does_not_change_parent(self):
        original = {'NO_PROXY': '*', 'ALL_PROXY': 'socks5://old:1080',
                    'ROS_DOMAIN_ID': '2', 'PATH': '/usr/bin'}
        env = proxy.proxy_environment(original, 'http://192.168.137.1:7890')
        for key in ['HTTP_PROXY', 'HTTPS_PROXY', 'http_proxy', 'https_proxy']:
            self.assertEqual(env[key], 'http://192.168.137.1:7890')
        self.assertNotIn('ALL_PROXY', env)
        self.assertEqual(env['NO_PROXY'], 'localhost,127.0.0.1,::1')
        self.assertEqual(env['ROS_DOMAIN_ID'], '2')
        self.assertEqual(original['NO_PROXY'], '*')
        self.assertIn('ALL_PROXY', original)

    def test_unreachable_proxy_does_not_launch_the_command(self):
        with patch.object(proxy.socket, 'create_connection', side_effect=TimeoutError), \
                patch.object(proxy.os, 'execvpe') as execute, \
                patch('sys.stderr', io.StringIO()):
            result = proxy.main(['--host', '192.168.137.1', '--', 'python3', 'upload.py'])
        self.assertEqual(result, 1)
        execute.assert_not_called()

    def test_explicit_host_preserves_command_arguments_without_a_shell(self):
        with patch.object(proxy.socket, 'create_connection'), \
                patch.object(proxy.os, 'execvpe') as execute, \
                patch.object(proxy, 'gateway_route') as route, \
                patch('sys.stderr', io.StringIO()):
            result = proxy.main(['--host', 'proxy.local', '--port', '8080', '--',
                                 'python3', 'a file.py', '--label', 'a; b'])
        self.assertEqual(result, 0)
        route.assert_not_called()
        self.assertEqual(execute.call_args[0][:2],
                         ('python3', ['python3', 'a file.py', '--label', 'a; b']))
        self.assertEqual(execute.call_args[0][2]['HTTPS_PROXY'], 'http://proxy.local:8080')

    def test_unsafe_proxy_authority_and_unverified_target_are_rejected(self):
        with self.assertRaises(ValueError):
            proxy.proxy_url('user:password@host/path', 7890)
        with self.assertRaises(ValueError):
            proxy.check_https('localhost', 7890, 'http://example.com/', 1)
        self.assertEqual(proxy.proxy_url('::1', 7890), 'http://[::1]:7890')


if __name__ == '__main__':
    unittest.main()
