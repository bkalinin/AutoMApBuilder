import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from mapcombiner.contracts import sha256, write_json
from mapcombiner.credentials import TokenStore
from mapcombiner.modio_client import Client, ApiError, PART_SIZE, PLATFORMS, target_platforms
from mapcombiner.uploads import upload_run

TARGET = {'game_id': 5892, 'mod_id': 6214018, 'name': 'Tomato Sportsland'}


class FakeClient(Client):
    def __init__(self):
        super().__init__(5892, 'test-oauth-secret')
        self.created, self.fail, self.server = [], set(), []
        self.ambiguous = False

    def lookup(self, mod_id):
        return dict(TARGET)

    def add_file(self, mod_id, entry, **options):
        self.created.append(entry['platform'])
        if entry['platform'] in self.fail:
            raise ApiError('Rules engine validation failed', 422, 13002)
        result = {'id': len(self.created) + 100, 'mod_id': mod_id,
                  'platforms': [{'platform': p} for p in target_platforms(entry)]}
        self.server.append(result)
        if self.ambiguous:
            raise ApiError('Timeout')
        return result

    def reconcile(self, mod_id, entry):
        return self.server[-1] if self.server else None

    def modfile(self, mod_id, modfile_id):
        result = next((row for row in self.server if row['id'] == modfile_id), None)
        if result is None:
            raise ApiError('The requested file id could not be found.', 404, 14000)
        return result


class ModioTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.directory = self.root / 'run'
        self.directory.mkdir()
        self.state = self.root / 'state'

    def fixture(self, platforms=('steam',)):
        jobs = []
        for platform in platforms:
            path = self.root / (platform + '.zip')
            with zipfile.ZipFile(path, 'w') as archive:
                archive.writestr('meta', 'fixture metadata')
                archive.writestr('map.bundle', platform + ' fixture bundle')
            jobs.append({'step': platform, 'status': 'PASS', 'archive': str(path), 'archive_sha256': sha256(path)})
        self.manifest = self.directory / 'run-manifest.json'
        write_json(self.manifest, {'run_id': 'fixture', 'status': 'PASS', 'jobs': jobs})
        self.before = self.manifest.read_bytes()
        return jobs

    def test_partial_failure_retry_skips_success_even_after_restart(self):
        jobs = self.fixture(('steam', 'playstation', 'xbox'))
        client = FakeClient()
        client.fail = {'xbox'}
        first = upload_run(self.directory, self.state, TARGET, client)
        self.assertEqual(first['status'], 'PARTIAL')
        self.assertEqual([r['status'] for r in first['files']], ['UPLOADED', 'UPLOADED', 'FAILED'])
        other = FakeClient()
        other.server = list(client.server)
        second = upload_run(self.directory, self.state, TARGET, other)
        self.assertEqual(other.created, ['xbox'])
        self.assertEqual(second['status'], 'UPLOADED')
        self.assertEqual(self.before, self.manifest.read_bytes())
        self.assertTrue(all(Path(j['archive']).exists() for j in jobs))
        self.assertEqual([r['uploaded_platforms'] for r in second['files']],
                         [['windows'], ['ps4', 'ps5'], ['xboxone', 'xboxseriesx']])

    def test_ambiguous_post_is_reconciled_without_second_post(self):
        self.fixture()
        client = FakeClient()
        client.ambiguous = True
        report = upload_run(self.directory, self.state, TARGET, client)
        self.assertEqual(report['files'][0]['status'], 'UNCERTAIN')
        report = upload_run(self.directory, self.state, TARGET, client)
        self.assertEqual(report['files'][0]['status'], 'UPLOADED')
        self.assertEqual(client.created, ['steam'])

    def test_unresolved_post_never_retries_blindly(self):
        self.fixture()
        client = FakeClient()
        client.ambiguous = True
        upload_run(self.directory, self.state, TARGET, client)
        client.server.clear()
        report = upload_run(self.directory, self.state, TARGET, client)
        self.assertEqual(report['files'][0]['status'], 'UNCERTAIN')
        self.assertEqual(client.created, ['steam'])
        self.assertEqual(report['files'][0]['create_error'], 'Timeout')
        self.assertIn('Исходная ошибка: Timeout', report['files'][0]['message'])
        report = upload_run(self.directory, self.state, TARGET, client)
        self.assertEqual(report['files'][0]['message'].count('Исходная ошибка:'), 1)
        self.assertEqual(client.created, ['steam'])
        self.assertEqual(report['files'][0]['filesize'], (self.root / 'steam.zip').stat().st_size)

    def test_reconcile_matches_server_renamed_zip(self):
        client = Client(5892, 'test-oauth-secret')
        entry = {'filename': 'SunRise_Xbox_v2.zip', 'md5': 'ab' * 16,
                 'target_platform': 'xboxone', 'create_started': 1000, 'filesize': 123}
        row = {'id': 42, 'mod_id': TARGET['mod_id'], 'filename': 'sunrise_xbox_v2-abcd.zip',
               'filehash': {'md5': ('ab' * 16).upper()}, 'date_added': 1001,
               'filesize': 123, 'platforms': [{'platform': 'xboxone'}]}
        with patch.object(client, 'rows', return_value=[row]):
            self.assertEqual(client.reconcile(TARGET['mod_id'], entry), row)
        # Older journals did not store the size; they still recover by hash.
        entry.pop('filesize')
        with patch.object(client, 'rows', return_value=[row]):
            self.assertEqual(client.reconcile(TARGET['mod_id'], entry), row)

    def test_forced_retry_sends_uncertain_zip_once_even_after_worker_restart(self):
        self.fixture()
        client = FakeClient()
        client.ambiguous = True
        upload_run(self.directory, self.state, TARGET, client)
        with patch.object(client, 'reconcile', return_value=None):
            report = upload_run(self.directory, self.state, TARGET, client, force_retry_id='click-1')
            self.assertEqual(report['files'][0]['status'], 'UNCERTAIN')
            self.assertEqual(client.created, ['steam', 'steam'])
            # Same persisted queue request after a crash must not grant another POST.
            upload_run(self.directory, self.state, TARGET, client, force_retry_id='click-1')
            upload_run(self.directory, self.state, TARGET, client)
            self.assertEqual(client.created, ['steam', 'steam'])
            client.ambiguous = False
            report = upload_run(self.directory, self.state, TARGET, client, force_retry_id='click-2')
        self.assertEqual(report['status'], 'UPLOADED')
        self.assertEqual(client.created, ['steam', 'steam', 'steam'])
        history = report['files'][0]['forced_retries']
        self.assertEqual([row['id'] for row in history], ['click-1', 'click-2'])
        self.assertEqual(history[0]['create_error'], 'Timeout')
        self.assertEqual(self.manifest.read_bytes(), self.before)

    def test_forced_retry_keeps_successes_and_starts_fresh_multipart_session(self):
        self.fixture(('steam', 'xbox'))
        client = FakeClient()
        original = client.add_file
        def add_file(mod_id, entry, **kwargs):
            client.ambiguous = entry['platform'] == 'xbox'
            return original(mod_id, entry, **kwargs)
        with patch.object(client, 'add_file', side_effect=add_file):
            upload_run(self.directory, self.state, TARGET, client)
        journal_path = self.state / 'modio-uploads.json'
        journal = json.loads(journal_path.read_text(encoding='utf-8'))
        entry = next(row for row in journal['entries'].values() if row['platform'] == 'xbox')
        entry.update(upload_id='old-session', nonce='old-nonce')
        write_json(journal_path, journal)
        def multipart(mod_id, path, entry, save):
            self.assertNotIn('upload_id', entry)
            self.assertNotIn('nonce', entry)
            saved = json.loads(journal_path.read_text(encoding='utf-8'))
            consumed = next(row for row in saved['entries'].values() if row['platform'] == 'xbox')
            self.assertEqual(consumed['forced_retries'][0]['id'], 'retry-xbox')
            return 'new-session'
        client.ambiguous = False
        with patch.object(client, 'reconcile', return_value=None), \
                patch('mapcombiner.uploads.MULTIPART_THRESHOLD', 1), \
                patch.object(client, 'multipart', side_effect=multipart) as parts:
            report = upload_run(self.directory, self.state, TARGET, client, force_retry_id='retry-xbox')
        self.assertEqual(report['status'], 'UPLOADED')
        self.assertEqual(client.created, ['steam', 'xbox', 'xbox'])
        self.assertEqual(parts.call_count, 1)
        self.assertEqual(report['files'][1]['forced_retries'][0]['upload_id'], 'old-session')

    def test_forced_retry_reconciles_before_resending_and_does_not_ignore_get_failure(self):
        self.fixture()
        client = FakeClient()
        client.ambiguous = True
        upload_run(self.directory, self.state, TARGET, client)
        with patch.object(client, 'reconcile', side_effect=ApiError('Offline')):
            report = upload_run(self.directory, self.state, TARGET, client, force_retry_id='click')
        self.assertEqual(report['files'][0]['status'], 'UNCERTAIN')
        self.assertNotIn('forced_retries', report['files'][0])
        report = upload_run(self.directory, self.state, TARGET, client, force_retry_id='click')
        self.assertEqual(report['status'], 'UPLOADED')
        self.assertEqual(client.created, ['steam'])

    def test_deleted_platform_files_are_sent_again_and_new_ids_are_saved(self):
        jobs = self.fixture(('steam', 'playstation', 'xbox'))
        client = FakeClient()
        first = upload_run(self.directory, self.state, TARGET, client)
        old_ids = [row['modfile_id'] for row in first['files']]
        client.server.clear()  # User deleted all three files in mod.io Files.
        second = upload_run(self.directory, self.state, TARGET, client)
        self.assertEqual(second['status'], 'UPLOADED')
        self.assertEqual(client.created, ['steam', 'playstation', 'xbox'] * 2)
        self.assertFalse(set(old_ids) & {row['modfile_id'] for row in second['files']})
        self.assertEqual([row['removed_modfiles'][0]['modfile_id'] for row in second['files']], old_ids)
        third = upload_run(self.directory, self.state, TARGET, client)
        self.assertEqual(third['status'], 'UPLOADED')
        self.assertEqual(len(client.created), 6)
        self.assertTrue(all('уже есть' in row['message'] for row in third['files']))
        self.assertEqual(self.before, self.manifest.read_bytes())
        self.assertTrue(all(sha256(Path(row['archive'])) == row['archive_sha256'] for row in jobs))

    def test_only_deleted_platform_reuploads_with_fresh_multipart_session(self):
        self.fixture(('steam', 'playstation'))
        client = FakeClient()
        first = upload_run(self.directory, self.state, TARGET, client)
        deleted_id = first['files'][1]['modfile_id']
        client.server = [row for row in client.server if row['id'] != deleted_id]
        journal_path = self.state / 'modio-uploads.json'
        journal = json.loads(journal_path.read_text(encoding='utf-8'))
        entry = next(row for row in journal['entries'].values() if row['platform'] == 'playstation')
        entry.update(upload_id='consumed-session', nonce='old-nonce')
        write_json(journal_path, journal)
        def multipart(mod_id, path, entry, save):
            self.assertNotIn('modfile_id', entry)
            self.assertNotIn('upload_id', entry)
            self.assertNotIn('nonce', entry)
            return 'new-session'
        with patch('mapcombiner.uploads.MULTIPART_THRESHOLD', 1), \
                patch.object(client, 'multipart', side_effect=multipart) as parts:
            report = upload_run(self.directory, self.state, TARGET, client)
        self.assertEqual(report['status'], 'UPLOADED')
        self.assertEqual(client.created, ['steam', 'playstation', 'playstation'])
        self.assertEqual(parts.call_count, 1)

    def test_lookup_errors_do_not_erase_success_or_trigger_new_upload(self):
        self.fixture()
        client = FakeClient()
        first = upload_run(self.directory, self.state, TARGET, client)
        for error in (ApiError('Timeout'), ApiError('Denied', 403, 15006),
                      ApiError('Unavailable', 500), ApiError('Mod missing', 404, 15022)):
            with self.subTest(error=str(error)), patch.object(client, 'modfile', side_effect=error):
                report = upload_run(self.directory, self.state, TARGET, client)
            self.assertEqual(report['status'], 'NEEDS_REVIEW')
            self.assertEqual(report['files'][0]['modfile_id'], first['files'][0]['modfile_id'])
        self.assertEqual(client.created, ['steam'])

    def test_deleted_file_timeout_still_requires_reconciliation_before_repeat(self):
        self.fixture()
        client = FakeClient()
        upload_run(self.directory, self.state, TARGET, client)
        client.server.clear()
        client.ambiguous = True
        report = upload_run(self.directory, self.state, TARGET, client)
        self.assertEqual(report['files'][0]['status'], 'UNCERTAIN')
        self.assertNotIn('modfile_id', report['files'][0])
        with patch.object(client, 'reconcile', return_value=None):
            upload_run(self.directory, self.state, TARGET, client)
        self.assertEqual(client.created, ['steam', 'steam'])

    def test_reconcile_rejects_wrong_or_ambiguous_files(self):
        client = Client(5892, 'test-oauth-secret')
        entry = {'md5': 'ab' * 16, 'target_platform': 'xboxone',
                 'create_started': 1000, 'filesize': 123}
        row = {'id': 42, 'mod_id': TARGET['mod_id'], 'filehash': {'md5': 'ab' * 16},
               'date_added': 1001, 'filesize': 123, 'platforms': [{'platform': 'xboxone'}]}
        for changes in ({'mod_id': 99}, {'filehash': {'md5': 'cd' * 16}},
                        {'platforms': [{'platform': 'ps4'}]}, {'date_added': 699},
                        {'filesize': 124}):
            with self.subTest(changes=changes), patch.object(client, 'rows', return_value=[{**row, **changes}]):
                self.assertIsNone(client.reconcile(TARGET['mod_id'], entry))
        with patch.object(client, 'rows', return_value=[row, {**row, 'id': 43}]):
            self.assertIsNone(client.reconcile(TARGET['mod_id'], entry))

    def test_reconcile_requires_every_requested_platform(self):
        client = Client(5892, 'test-oauth-secret')
        entry = {'md5': 'ab' * 16, 'target_platforms': ['ps4', 'ps5'],
                 'create_started': 1000, 'filesize': 123}
        row = {'id': 42, 'mod_id': TARGET['mod_id'], 'filehash': {'md5': entry['md5']},
               'date_added': 1001, 'filesize': 123}
        for platforms, matches in ((['ps4'], False), (['ps5'], False),
                                   (['ps5', 'ps4'], True), (['ps4', 'ps5', 'windows'], True)):
            result = {**row, 'platforms': [{'platform': p} for p in platforms]}
            with self.subTest(platforms=platforms), patch.object(client, 'rows', return_value=[result]):
                self.assertEqual(client.reconcile(TARGET['mod_id'], entry), result if matches else None)

    def test_modfile_lookup_checks_ids_and_uses_only_get(self):
        client = Client(5892, 'test-oauth-secret')
        row = {'id': 42, 'mod_id': TARGET['mod_id'], 'platforms': []}
        with patch.object(client, 'get', return_value=row) as get:
            self.assertEqual(client.modfile(TARGET['mod_id'], 42), row)
        get.assert_called_once_with('/games/5892/mods/6214018/files/42')
        for wrong in ({'id': 41}, {'mod_id': 99}):
            with patch.object(client, 'get', return_value={**row, **wrong}), self.assertRaises(ApiError):
                client.modfile(TARGET['mod_id'], 42)

    def test_partial_platform_response_keeps_id_and_never_duplicates(self):
        self.fixture(('playstation',))
        client = FakeClient()
        original = client.add_file
        def only_ps4(*args, **kwargs):
            result = original(*args, **kwargs)
            result['platforms'] = [{'platform': 'ps4'}]
            return result
        with patch.object(client, 'add_file', side_effect=only_ps4):
            first = upload_run(self.directory, self.state, TARGET, client)
        self.assertEqual(first['status'], 'NEEDS_REVIEW')
        self.assertEqual(first['files'][0]['modfile_id'], 101)
        self.assertEqual(first['files'][0]['uploaded_platforms'], ['ps4'])
        self.assertIn('PS5', first['files'][0]['message'])
        retry = upload_run(self.directory, self.state, TARGET, client)
        self.assertEqual(retry['status'], 'NEEDS_REVIEW')
        self.assertEqual(client.created, ['playstation'])
        # The user adds PS5 to this existing file; a read confirms it on retry.
        client.server[0]['platforms'].append({'platform': 'ps5'})
        retry = upload_run(self.directory, self.state, TARGET, client)
        self.assertEqual(retry['status'], 'UPLOADED')
        self.assertEqual(client.created, ['playstation'])
        self.assertIn('PS4 + PS5', Path(retry['report_path']).read_text(encoding='utf-8'))

    def legacy_entry(self, status='UPLOADED'):
        jobs = self.fixture(('xbox',))
        path = Path(jobs[0]['archive'])
        entry = {'platform': 'xbox', 'target_platform': 'xboxone', 'status': status,
                 'md5': hashlib.md5(path.read_bytes()).hexdigest(), 'create_started': 1000,
                 'filename': path.name, 'sha256': jobs[0]['archive_sha256']}
        if status == 'UPLOADED':
            entry['modfile_id'] = 77
        key = f'5892:6214018:xbox:{entry["sha256"]}'
        journal = {'schema_version': 1, 'entries': {key: entry}}
        write_json(self.state / 'modio-uploads.json', journal)
        return entry

    def test_legacy_upload_already_assigned_to_both_is_not_sent_again(self):
        self.legacy_entry()
        client = FakeClient()
        client.server = [{'id': 77, 'mod_id': TARGET['mod_id'],
                          'platforms': [{'platform': 'xboxone'}, {'platform': 'xboxseriesx'}]}]
        result = upload_run(self.directory, self.state, TARGET, client)
        self.assertEqual(result['status'], 'UPLOADED')
        self.assertEqual(result['files'][0]['uploaded_platforms'], ['xboxone', 'xboxseriesx'])
        self.assertFalse(client.created)

    def test_legacy_lookup_failure_preserves_uploaded_id_and_original_journal_status(self):
        self.legacy_entry()
        client = FakeClient()
        with patch.object(client, 'modfile', side_effect=ApiError('Timeout')):
            for _ in range(2):
                result = upload_run(self.directory, self.state, TARGET, client)
                self.assertEqual(result['status'], 'NEEDS_REVIEW')
        journal = json.loads((self.state / 'modio-uploads.json').read_text(encoding='utf-8'))
        entry = next(iter(journal['entries'].values()))
        self.assertEqual((entry['status'], entry['modfile_id']), ('UPLOADED', 77))
        self.assertFalse(client.created)

    def test_legacy_uncertain_post_keeps_original_targets_until_reconciled(self):
        self.legacy_entry('UNCERTAIN')
        client = FakeClient()
        def reconcile(mod_id, entry):
            self.assertEqual(target_platforms(entry), ('xboxone',))
            return {'id': 77, 'mod_id': mod_id, 'platforms': [{'platform': 'xboxone'}]}
        with patch.object(client, 'reconcile', side_effect=reconcile):
            result = upload_run(self.directory, self.state, TARGET, client)
        self.assertEqual(result['status'], 'NEEDS_REVIEW')
        self.assertEqual(result['files'][0]['modfile_id'], 77)
        self.assertFalse(client.created)

    def test_legacy_failed_upload_adopts_both_targets(self):
        self.legacy_entry('FAILED')
        client = FakeClient()
        result = upload_run(self.directory, self.state, TARGET, client)
        self.assertEqual(result['status'], 'UPLOADED')
        self.assertEqual(result['files'][0]['uploaded_platforms'], ['xboxone', 'xboxseriesx'])
        self.assertEqual(client.created, ['xbox'])

    def test_modified_archive_and_failed_build_never_upload(self):
        jobs = self.fixture(('steam', 'xbox'))
        with Path(jobs[0]['archive']).open('ab') as stream:
            stream.write(b'changed')
        data = json.loads(self.manifest.read_text())
        data['jobs'][1]['status'] = 'FAILED'
        write_json(self.manifest, data)
        client = FakeClient()
        report = upload_run(self.directory, self.state, TARGET, client)
        self.assertEqual(report['status'], 'FAILED')
        self.assertFalse(client.created)
        self.assertEqual(len(report['files']), 1)

    def test_cancelled_upload_preserves_build_and_zip(self):
        jobs = self.fixture()
        client = FakeClient()
        client.cancelled = lambda: True
        report = upload_run(self.directory, self.state, TARGET, client)
        self.assertEqual(report['status'], 'CANCELLED')
        self.assertEqual(self.before, self.manifest.read_bytes())
        self.assertTrue(Path(jobs[0]['archive']).is_file())

    def test_target_mismatch_blocks_before_upload(self):
        self.fixture()
        client = FakeClient()
        with self.assertRaises(ValueError):
            upload_run(self.directory, self.state, {**TARGET, 'name': 'Other map'}, client)
        self.assertFalse(client.created)

    def test_manual_zip_replaces_one_platform_and_adds_missing_platform(self):
        jobs = self.fixture(('playstation', 'xbox'))
        steam = self.root / 'Steam from earlier run.zip'
        replacement = self.root / 'Replacement Xbox.zip'
        for path in (steam, replacement):
            with zipfile.ZipFile(path, 'w') as archive:
                archive.writestr('meta', path.name)
                archive.writestr('map.bundle', 'test bundle')
        overrides = {'steam': str(steam), 'xbox': str(replacement)}
        client = FakeClient()
        with patch.object(client, 'add_file', wraps=client.add_file) as send:
            report = upload_run(self.directory, self.state, TARGET, client, overrides=overrides)
        self.assertEqual(report['status'], 'UPLOADED')
        self.assertEqual([call.kwargs['path'] for call in send.call_args_list],
                         [steam, Path(jobs[0]['archive']), replacement])
        self.assertEqual([row['source'] for row in report['files']], ['manual', 'build', 'manual'])
        self.assertEqual(self.before, self.manifest.read_bytes())
        other = FakeClient()
        # Same manually chosen bytes also deduplicate across a standalone upload.
        other.server = list(client.server)
        result = upload_run(None, self.state, TARGET, other, overrides={'steam': str(steam)})
        self.assertEqual(result['status'], 'UPLOADED')
        self.assertFalse(other.created)
        self.assertTrue(Path(result['report_path']).is_file())

    def test_invalid_manual_zip_is_not_replaced_by_automatic_fallback(self):
        self.fixture()
        bad = self.root / 'broken.zip'
        bad.write_bytes(b'not a zip')
        client = FakeClient()
        report = upload_run(self.directory, self.state, TARGET, client, overrides={'steam': str(bad)})
        self.assertEqual(report['files'][0]['status'], 'FAILED')
        self.assertEqual(report['files'][0]['archive'], str(bad))
        self.assertFalse(client.created)
        with self.assertRaises(ValueError):
            upload_run(self.directory, self.state, TARGET, client, overrides={'steam': ''})
        self.assertFalse(client.created)

    def test_wire_payload_always_inactive_and_correct_platforms(self):
        path = self.root / 'map.zip'
        path.write_bytes(b'fixture')
        client = Client(5892, 'test-oauth-secret')
        for platforms in PLATFORMS.values():
            for multipart in (False, True):
                captured = {}
                def request(method, endpoint, *, body, headers):
                    captured.update(method=method, endpoint=endpoint, body=b''.join(body), headers=headers)
                    return {'id': 42, 'mod_id': 6214018}
                with patch.object(client, 'request', side_effect=request):
                    client.add_file(6214018, {'target_platforms': list(platforms), 'md5': 'a'*32},
                                    path=None if multipart else path, upload_id='session' if multipart else None)
                data = captured['body'].decode()
                self.assertIn('name="active"\r\n\r\nfalse\r\n', data)
                self.assertNotIn('true', data)
                self.assertEqual(data.count('name="platforms[]"'), len(platforms))
                for platform in platforms:
                    self.assertIn('name="platforms[]"\r\n\r\n' + platform + '\r\n', data)
                self.assertEqual(data.count('name="filedata"'), 0 if multipart else 1)
                self.assertEqual(data.count('name="upload_id"'), 1 if multipart else 0)
                self.assertEqual(captured['method'], 'POST')
                self.assertNotIn('name="version"', data)
                self.assertNotIn('name="changelog"', data)
                self.assertEqual(int(captured['headers']['Content-Length']), len(captured['body']))
                self.assertEqual(captured['endpoint'], '/games/5892/mods/6214018/files')

    def test_multipart_resumes_and_recovers_lost_part_response(self):
        path = self.root / 'map.zip'
        path.write_bytes(b'abcdefghij')
        client = Client(5892, 'test-oauth-secret')
        parts, calls, session_status = {1: 4}, [], [0]
        entry = {'upload_id': 'existing'}
        def rows(endpoint, query=None):
            if endpoint.endswith('/sessions'):
                return iter([{'upload_id': 'existing', 'status': session_status[0]}])
            return iter([{'part_number': key, 'part_size': value} for key, value in parts.items()])
        def request(method, endpoint, **options):
            if method == 'PUT':
                header = options['headers']['Content-Range']
                calls.append(header)
                number = int(header.split(' ')[1].split('-')[0]) // 4 + 1
                parts[number] = len(options['body'])
                self.assertTrue(options['headers']['Digest'].startswith('sha-256='))
                if number == 2:
                    raise ApiError('Connection lost after the server saved the part')
                return {'part_number': number}
            self.assertTrue(endpoint.endswith('/complete'))
            session_status[0] = 3
            return {'upload_id': 'existing', 'status': 3}
        with patch('mapcombiner.modio_client.PART_SIZE', 4), patch.object(client, 'rows', side_effect=rows), patch.object(client, 'request', side_effect=request):
            result = client.multipart(6214018, path, entry, lambda: None)
        self.assertEqual(result, 'existing')
        self.assertEqual(calls, ['bytes 4-7/10', 'bytes 8-9/10'])
        self.assertEqual(PART_SIZE, 52428800)

    def test_api_errors_redact_token_and_preserve_rule_details(self):
        client = Client(5892, 'test-oauth-secret')
        class Response:
            status = 422
            def read(self, count):
                return json.dumps({'error': {'error_ref': 13002,
                    'message': 'rejected test-oauth-secret', 'errors': {'version': 'required'}}}).encode()
            def getheader(self, key, default): return default
        class Connection:
            def __init__(self, *args, **kwargs): pass
            def request(self, *args, **kwargs): pass
            def getresponse(self): return Response()
            def close(self): pass
        with patch('mapcombiner.modio_client.http.client.HTTPSConnection', Connection), self.assertRaises(ApiError) as error:
            client.request('POST', '/files', form={'active': 'false'})
        self.assertNotIn(client.token, str(error.exception))
        self.assertIn('version', str(error.exception))
        self.assertIn('13002', str(error.exception))

    def test_dpapi_roundtrip_has_no_plaintext(self):
        vault = TokenStore(self.root / 'token.dat')
        vault.save('dummy-oauth-token-for-local-test')
        self.assertEqual(vault.load(), 'dummy-oauth-token-for-local-test')
        self.assertNotIn(b'dummy-oauth-token', vault.path.read_bytes())
        vault.delete()
        self.assertFalse(vault.exists())

    def test_transport_diagnostics_distinguish_timeout_and_access_denied(self):
        client = Client(5892, 'test-oauth-secret')
        for error, expected in ((TimeoutError('private details'), 'Истёк таймаут'),
                                (PermissionError(13, 'private details'), 'Отказ в доступе')):
            for phase in ('request', 'getresponse'):
                with self.subTest(error=type(error).__name__, phase=phase), \
                        patch('mapcombiner.modio_client.http.client.HTTPSConnection') as connect:
                    getattr(connect.return_value, phase).side_effect = error
                    with self.assertRaises(ApiError) as caught:
                        client.request('POST', '/files', body=b'')
                message = str(caught.exception)
                self.assertIn(expected, message)
                self.assertIn('отправка запроса' if phase == 'request' else 'ожидание ответа', message)
                self.assertNotIn(client.token, message)
                self.assertNotIn('private details', message)
                if isinstance(error, PermissionError):
                    self.assertIn('errno=13', message)
                    self.assertNotIn('таймаут', message)

    def test_large_body_is_sent_in_small_slices(self):
        client = Client(5892, 'test-oauth-secret')
        body = bytes(range(256)) * 10240 + b'tail'
        with patch('mapcombiner.modio_client.http.client.HTTPSConnection') as connect:
            response = connect.return_value.getresponse.return_value
            response.status, response.read.return_value = 200, b'{"part_number": 1}'
            sent = []
            connect.return_value.request.side_effect = lambda method, url, body, headers: sent.append((list(body), headers))
            client.request('PUT', '/files/multipart', body=body, headers={'Digest': 'sha-256=x'})
        slices, headers = sent[0]
        self.assertEqual(b''.join(slices), body)
        self.assertLessEqual(max(map(len, slices)), 1024 * 1024)
        self.assertEqual(headers['Content-Length'], str(len(body)))

    def test_local_file_failure_is_not_reported_as_network_error(self):
        client = Client(5892, 'test-oauth-secret')
        error = PermissionError(13, 'private details', 'C:/test-oauth-secret/queue.json')
        with patch('mapcombiner.modio_client.http.client.HTTPSConnection') as connect:
            connect.return_value.request.side_effect = error
            with self.assertRaises(ApiError) as caught:
                client.request('POST', '/files', body=b'')
        self.assertIn('Ошибка локального файла', str(caught.exception))
        self.assertIn('queue.json', str(caught.exception))
        self.assertNotIn(client.token, str(caught.exception))
        self.assertNotIn('private details', str(caught.exception))


if __name__ == '__main__':
    unittest.main()
