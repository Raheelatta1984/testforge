"""Project archive inventory stays bounded, honest, and receipt-gated."""
import io
from pathlib import Path
import json
import stat
import zipfile
import unittest
from unittest.mock import patch

from tests.bootstrap import ensure_test_env
ensure_test_env()
from fastapi.testclient import TestClient
from app.main import app
from app.project_migration import inspect_archive


def archive(entries):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w', zipfile.ZIP_DEFLATED) as z:
        for name, data in entries:
            z.writestr(name, data)
    return buffer.getvalue()


def _test_inventory_keeps_native_files_and_failed_records_visible():
    data = archive([
        ('Suite/project.pjs', '<Project/>'),
        ('Suite/KeywordTests/login.tcKDTest', '<KeywordTest/>'),
        ('exports/login.csv', 'action,selector,value\nnavigate,,https://example.test\nclick,#go,\n'),
        ('exports/bad.csv', 'action,selector,value\nunsupported,#go,\n'),
        ('exports/plan.json', json.dumps({'name': 'simple', 'steps': [{'action':'click', 'selector':{'primary':'#x'}}], 'variables': {'password': 'secret'}})),
    ])
    report = inspect_archive(data)
    assert report['total_files'] == 5
    assert report['ready_recordings'] == 2
    native, keyword, good, bad, variables = report['files']
    assert native['status'] == keyword['status'] == bad['status'] == 'manual_review'
    assert good['status'] == 'ready_for_test'
    assert len(good['preview']['steps']) == 2
    assert bad['preview']['diagnostics']
    assert variables['variables_notice']
    assert 'secret' not in json.dumps(report)
    assert report['source_executed'] is False


def unsafe_paths_test():
    for path in ['../escape.csv', '/root.csv', 'C:/outside.csv', 'folder\\escape.csv']:
        with unittest.TestCase().assertRaisesRegex(ValueError, 'unsafe path'):
            inspect_archive(archive([(path, 'a')]))


def _test_symlinks_and_duplicate_paths_rejected():
    link = zipfile.ZipInfo('link')
    link.create_system = 3
    link.external_attr = (stat.S_IFLNK | 0o777) << 16
    with unittest.TestCase().assertRaisesRegex(ValueError, 'link or special'):
        inspect_archive(archive([(link, 'target')]))
    with unittest.TestCase().assertRaisesRegex(ValueError, 'duplicate'):
        inspect_archive(archive([('a.csv', 'a'), ('A.csv', 'b')]))


def _test_size_entry_and_compression_limits():
    with unittest.TestCase().assertRaisesRegex(ValueError, '200 entries'):
        inspect_archive(archive([(f'{i}.txt', 'a') for i in range(201)]))
    with unittest.TestCase().assertRaisesRegex(ValueError, 'compression ratio'):
        inspect_archive(archive([('big.txt', b'a' * (2 * 1024 * 1024))]))
    with unittest.TestCase().assertRaisesRegex(ValueError, '8 MiB'):
        inspect_archive(b'x' * (8 * 1024 * 1024 + 1))
    with unittest.TestCase().assertRaisesRegex(ValueError, 'Invalid'):
        inspect_archive(b'not a zip')


def _test_api_inventory_and_cannot_save_without_receipt():
    data = archive([('test.csv', 'action,selector,value\nnavigate,,https://example.test\n')])
    with TestClient(app) as client:
        response = client.post('/api/imports/project-archive', content=data, headers={'Content-Type':'application/zip'})
        assert response.status_code == 200, response.text
        preview = response.json()['files'][0]['preview']
        assert preview['can_save']
        saved = client.post('/api/imports/save', json={'project_id':'some-project', 'name':'test', 'steps':preview['steps']})
        assert saved.status_code == 422
        assert 'passing draft_id' in saved.text
        assert client.post('/api/imports/project-archive', content=b'bad').status_code == 422


def _test_tab_is_present_in_both_navigation_modes():
    text = Path('app/static/index.html').read_text(encoding='utf-8')
    assert text.count('["migration", "📦", "Project Migration"]') == 2
    assert 'e(ProjectMigration, {project: activeProject' in text


class ProjectMigrationTests(unittest.TestCase):
    test_inventory_keeps_native_files_and_failed_records_visible = staticmethod(_test_inventory_keeps_native_files_and_failed_records_visible)
    test_unsafe_paths = staticmethod(unsafe_paths_test)
    test_symlinks_and_duplicate_paths_rejected = staticmethod(_test_symlinks_and_duplicate_paths_rejected)
    test_size_entry_and_compression_limits = staticmethod(_test_size_entry_and_compression_limits)
    test_api_inventory_and_cannot_save_without_receipt = staticmethod(_test_api_inventory_and_cannot_save_without_receipt)
    test_tab_is_present_in_both_navigation_modes = staticmethod(_test_tab_is_present_in_both_navigation_modes)

    def test_archive_candidate_receipt_gate_end_to_end(self):
        from app import library_store, import_drafts
        from tests.test_imports import fake_run_plan
        project = library_store.create_project('Migration test', '')
        data = archive([('login.csv', 'action,selector,value\nnavigate,,https://example.test\n')])
        with TestClient(app) as client, patch.object(library_store, '_finish', return_value=False):
            row = client.post('/api/imports/project-archive', content=data).json()['files'][0]
            payload = {'project_id': project['id'], 'name': row['preview']['name'], 'steps': row['preview']['steps']}
            for status in ('failed', 'passed'):
                with patch.object(import_drafts, 'run_plan', fake_run_plan(status)):
                    started = client.post('/api/imports/test', json=payload)
                    self.assertEqual(started.status_code, 202, started.text)
                    draft_id = started.json()['id']
                    for _ in range(400):
                        receipt = client.get('/api/imports/tests/' + draft_id).json()
                        if receipt['status'] not in {'queued', 'running'}:
                            break
                    self.assertEqual(receipt['status'], status, receipt)
                saved = client.post('/api/imports/save', json={**payload, 'draft_id': draft_id})
                self.assertEqual(saved.status_code, 201 if status == 'passed' else 422, saved.text)
            self.assertTrue(saved.json()['tested'])
