import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch, PropertyMock, Mock

from PySide6.QtWidgets import QApplication, QMessageBox
from mapcombiner.gui import MainWindow
from mapcombiner.settings import SettingsStore
from mapcombiner.queue_ui import QueuePanel, ItemDialog
from mapcombiner import batch_queue as batch


class QueueUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.store = SettingsStore(self.root / 'settings.json')
        settings = self.store.load()
        settings['config']['state_root'] = str(self.root / 'state')
        settings['config']['output_root'] = str(self.root / 'out')
        self.store.save(settings)
        self.window = MainWindow(self.store, tray=False)
        self.window.timer.stop()
        self.window.queue.timer.stop()
        self.addCleanup(self.window.deleteLater)
        self.paths = []
        for name in ('Alpha', 'Beta', 'Gamma'):
            path = self.root / (name + '.unitypackage')
            path.write_bytes(name.encode())
            self.paths.append(str(path))

    def test_multiple_maps_snapshot_configuration_and_restore_queue(self):
        panel = self.window.queue
        panel.add_packages(self.paths)
        self.assertEqual(panel.table.rowCount(), 3)
        self.window.paths['steam_repo'].setText('D:/Other')
        self.assertNotEqual(panel.data['items'][0]['config']['steam_repo'], 'D:/Other')
        panel.data['items'][0]['mod_id'] = '123'
        panel.persist()
        other = MainWindow(self.store, tray=False)
        self.addCleanup(other.deleteLater)
        other.timer.stop()
        other.queue.timer.stop()
        self.assertEqual(other.queue.table.rowCount(), 3)
        self.assertEqual(other.queue.data['items'][0]['mod_id'], '123')
        self.assertEqual(other.queue.data['items'][1]['mod_id'], '')

    def test_active_queue_disables_single_build_but_queue_remains_usable(self):
        with patch.object(QueuePanel, 'busy', new_callable=PropertyMock, return_value=True):
            self.window.set_busy(False)
            self.assertFalse(self.window.build_only_button.isEnabled())
            self.assertFalse(self.window.tabs.isTabEnabled(0))
            self.assertTrue(self.window.tabs.isTabEnabled(self.window.queue_tab))
            self.assertTrue(self.window.tabs.isEnabled())
        self.window.set_busy(False)
        self.assertTrue(self.window.build_only_button.isEnabled())
        self.assertTrue(self.window.tabs.isTabEnabled(0))

    def test_unverified_target_blocks_worker_start(self):
        panel = self.window.queue
        panel.upload_default.setChecked(True)
        panel.add_packages(self.paths)
        panel.start()
        self.assertIsNone(panel.process)
        self.assertIn('Mod ID', panel.status.text())

    def test_upload_progress_updates_ui_from_worker_output(self):
        panel = self.window.queue
        panel.process = Mock()
        panel.process.readAllStandardOutput.return_value = '[queue] Отправка ZIP: 42%\n'.encode('utf-8')
        panel.read_output()
        self.assertEqual(panel.status.text(), 'Отправка ZIP: 42%')
        panel.process = None

    def test_edit_target_keeps_built_zip_but_clears_checked_recipient(self):
        panel = self.window.queue
        panel.add_packages(self.paths[:1])
        item = panel.data['items'][0]
        item.update(mod_id='123', upload=True, target={'game_id': 5892, 'mod_id': 123, 'name': 'Alpha'}, fingerprint={'test': 1})
        item['results']['steam'] = {'status': 'PASS', 'archive': 'archive.zip', 'cleanup_verified': True}
        dialog = ItemDialog(item)
        self.addCleanup(dialog.deleteLater)
        dialog.mod_id.setText('456')
        dialog.submit()
        self.assertEqual(dialog.value['results'], item['results'])
        self.assertIsNone(dialog.value['target'])
        dialog2 = ItemDialog(item)
        self.addCleanup(dialog2.deleteLater)
        dialog2.reset_results.setChecked(True)
        dialog2.submit()
        self.assertEqual(dialog2.value['results'], {})
        self.assertIsNone(dialog2.value['fingerprint'])

    def test_queue_accepts_meta_only_from_main_form_and_item_dialog(self):
        meta = self.root / 'MapMetaConfig.asset'
        meta.touch()
        self.window.package.setText(self.paths[0])
        self.window.overrides.setChecked(True)
        self.window.override_fields['meta'].setText(str(meta))
        panel = self.window.queue
        panel.add_current()
        item = panel.data['items'][0]
        self.assertEqual(item['inputs']['meta'], str(meta))
        dialog = ItemDialog(item)
        self.addCleanup(dialog.deleteLater)
        dialog.submit()
        self.assertEqual(dialog.error.text(), '')
        self.assertEqual(dialog.value['inputs']['meta'], str(meta))
        self.assertFalse(dialog.value['inputs'].get('preview'))
        self.assertFalse(dialog.value['inputs'].get('icon'))

    def test_new_queue_preserves_old_manifest(self):
        panel = self.window.queue
        panel.add_packages(self.paths)
        previous = panel.directory
        panel.new_queue()
        self.assertNotEqual(panel.directory, previous)
        self.assertEqual(batch.load(previous)['items'][0]['inputs']['package'], self.paths[0])
        self.assertEqual(panel.table.rowCount(), 0)

    def test_preview_pair_without_meta_survives_dialog_save_reload_and_build_request(self):
        panel = self.window.queue
        panel.add_packages(self.paths[:1])
        dialog = ItemDialog(panel.data['items'][0])
        self.addCleanup(dialog.deleteLater)
        images = {}
        for key in ('preview', 'icon'):
            path = self.root / (key + '.png')
            path.touch()
            images[key] = str(path)
            with patch('mapcombiner.queue_ui.QFileDialog.getOpenFileName', return_value=(str(path), '')):
                dialog.browse(dialog.inputs[key], key)
        dialog.submit()
        self.assertEqual(dialog.error.text(), '')
        self.assertTrue(dialog.value['inputs']['overrides_enabled'])
        panel.data['items'][0] = dialog.value
        panel.persist()
        saved = batch.load(panel.directory)['items'][0]
        reopened = ItemDialog(saved)
        self.addCleanup(reopened.deleteLater)
        self.assertFalse(reopened.inputs['meta'].text())
        for key, path in images.items():
            self.assertEqual(reopened.inputs[key].text(), path)

        calls = []
        def run_stage(request):
            def build(config, package, scene, meta, preview, icon, **kwargs):
                calls.append((meta, preview, icon))
                return {'status': 'PASS', 'cleanup_verified': True}
            return batch.workflow.execute(request, runner=build)
        result = batch.execute(panel.directory, self.root / 'unused-token',
                               runner=run_stage, check_repos=lambda _: None)
        self.assertEqual(result['status'], 'DONE')
        self.assertEqual(calls, [(None, images['preview'], images['icon'])] * len(saved['platforms']))

    def test_preview_pair_without_meta_from_main_form(self):
        self.window.package.setText(self.paths[0])
        self.window.overrides.setChecked(True)
        for key in ('preview', 'icon'):
            path = self.root / (key + '.png')
            path.touch()
            self.window.override_fields[key].setText(str(path))
        panel = self.window.queue
        panel.add_current()
        saved = batch.load(panel.directory)['items'][0]
        self.assertFalse(saved['inputs'].get('meta'))
        for key in ('preview', 'icon'):
            self.assertEqual(saved['inputs'][key], str(self.root / (key + '.png')))
        batch.workflow.check_overrides(saved['inputs'])

    def test_disabled_overrides_do_not_silently_discard_entered_paths(self):
        panel = self.window.queue
        panel.add_packages(self.paths[:1])
        original = panel.data['items'][0]
        dialog = ItemDialog(original)
        self.addCleanup(dialog.deleteLater)
        for key in ('preview', 'icon'):
            path = self.root / (key + '.png')
            path.touch()
            dialog.inputs[key].setText(str(path))
        self.assertTrue(dialog.overrides.isChecked())
        dialog.overrides.setChecked(False)
        dialog.submit()
        self.assertIn('Включите', dialog.error.text())
        self.assertFalse(hasattr(dialog, 'value'))
        self.assertFalse(original['inputs']['overrides_enabled'])
        self.assertTrue(dialog.inputs['preview'].text())
        dialog.overrides.setChecked(True)
        dialog.submit()
        self.assertEqual(dialog.value['inputs']['preview'], str(self.root / 'preview.png'))

    def test_one_preview_requires_second_image_before_saving(self):
        panel = self.window.queue
        panel.add_packages(self.paths[:1])
        dialog = ItemDialog(panel.data['items'][0])
        self.addCleanup(dialog.deleteLater)
        path = self.root / 'preview.png'
        path.touch()
        dialog.inputs['preview'].setText(str(path))
        dialog.submit()
        self.assertIn('Preview Mini', dialog.error.text())
        self.assertFalse(hasattr(dialog, 'value'))

    def test_force_upload_requires_confirmation_and_keeps_built_results(self):
        panel = self.window.queue
        panel.add_packages(self.paths[:1])
        item = panel.data['items'][0]
        item.update(status='PASS', upload=True, upload_status='FAILED', mod_id='123',
                    target={'game_id': 5892, 'mod_id': 123, 'name': 'Alpha'})
        item['results']['steam'] = {'step': 'steam', 'status': 'PASS', 'archive': 'Alpha.zip',
                                   'archive_sha256': 'abc', 'cleanup_verified': True}
        item['upload_report'] = {'files': [{'platform': 'steam', 'filename': 'Alpha.zip',
                                          'status': 'UNCERTAIN', 'sha256': 'abc'}]}
        panel.persist()
        panel.table.selectRow(0)
        self.assertTrue(panel.force_upload_button.isEnabled())
        before = batch.load(panel.directory)
        with patch('mapcombiner.queue_ui.QMessageBox.question', return_value=QMessageBox.StandardButton.No), \
                patch.object(panel, 'start') as start:
            panel.retry_selected(True, force=True)
        start.assert_not_called()
        self.assertEqual(batch.load(panel.directory), before)
        def confirm_after_refresh(*args):
            # QMessageBox runs a nested event loop: the live queue timer reloads
            # self.data while the user reads the question, replacing item objects.
            panel.poll()
            self.assertIsNot(panel.data['items'][0], item)
            return QMessageBox.StandardButton.Yes
        with patch('mapcombiner.queue_ui.QMessageBox.question', side_effect=confirm_after_refresh), \
                patch.object(panel, 'start') as start:
            panel.retry_selected(True, force=True)
        start.assert_called_once()
        saved = batch.load(panel.directory)['items'][0]
        self.assertTrue(saved['force_upload_retry_id'])
        self.assertEqual(saved['results'], item['results'])
        self.assertEqual(saved['status'], 'PASS')
        with patch.object(QueuePanel, 'busy', new_callable=PropertyMock, return_value=True):
            panel.update_controls()
            self.assertFalse(panel.force_upload_button.isEnabled())
        panel.data['items'][0]['upload_report']['files'][0]['status'] = 'UPLOADED'
        panel.update_controls()
        self.assertFalse(panel.force_upload_button.isEnabled())


if __name__ == '__main__':
    unittest.main()
