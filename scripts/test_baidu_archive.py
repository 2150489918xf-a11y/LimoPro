import importlib.util
import json
from pathlib import Path
import tempfile
import unittest

spec=importlib.util.spec_from_file_location('baidu_archive_cli',Path(__file__).with_name('baidu-archive.py'))
tool=importlib.util.module_from_spec(spec);spec.loader.exec_module(tool)


class FakeClient:
    def __init__(self,fail=None):self.events=[];self.fail=fail
    def upload(self,local,remote,expected_sha=None):
        self.events.append(remote)
        if self.fail and remote.endswith(self.fail):raise RuntimeError('Upload rejected')
        actual=tool.digest(local)
        if expected_sha:assert actual==expected_sha
        return {'path':remote,'sha256':actual,'bytes':Path(local).stat().st_size,'verified':True,'fs_id':1}
    def metadata(self,remote):return None


class ArchiveTests(unittest.TestCase):
    def test_paths_stay_under_configured_experiment_root(self):
        self.assertEqual(tool.validate_remote('/LIMO实验数据','/LIMO实验数据/experiments/a'),'/LIMO实验数据/experiments/a')
        for p in ['/LIMO实验数据','/LIMO实验数据2/other','/other/a','/LIMO实验数据/a/../b']:
            with self.assertRaises(ValueError):tool.validate_remote('/LIMO实验数据',p)

    def test_inventory_hashes_real_files_and_rejects_credential_names(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);(root/'data.json').write_text('{}')
            inv=tool.inventory(root);self.assertEqual(inv[0]['sha256'],tool.digest(root/'data.json'))
            (root/'baidu.local.json').write_text('{}')
            with self.assertRaises(ValueError):tool.inventory(root)

    def test_completion_is_last_after_all_payloads_and_manifest(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);(root/'one.txt').write_text('one');(root/'two.txt').write_text('two')
            client=FakeClient();r=tool.archive(client,root,'/LIMO实验数据/test',tool.inventory(root))
            self.assertEqual(client.events[-2:],['/LIMO实验数据/test/.archive-manifest.json','/LIMO实验数据/test/.archive-complete.json'])
            self.assertTrue(r['all_sha256_verified'])

    def test_failed_payload_cannot_publish_completion(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);(root/'bad.txt').write_text('bad');client=FakeClient(fail='bad.txt')
            with self.assertRaises(RuntimeError):tool.archive(client,root,'/LIMO实验数据/test',tool.inventory(root))
            self.assertFalse(any(p.endswith('.archive-complete.json') for p in client.events))


if __name__=='__main__':unittest.main()
