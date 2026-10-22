import json
from pathlib import Path
import tempfile
import unittest

from mapcombiner.report_findings import collect_findings, job_findings
from mapcombiner.reports import render_run
from mapcombiner.workflow import summary


class ReportTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def write(self, name, value):
        (self.root / name).write_text(json.dumps(value), encoding='utf-8')

    def result(self):
        return {'status': 'WARNING', 'cleanup_verified': True, 'log_directory': str(self.root),
                'map_fixes': {'warnings': [dict(asset='Assets/Toolbox.mat', context='Tent/toolbox / slot 0',
                    issue='HDRP/Lit conversion skipped; original material and shader preserved. Assigned texture inputs cannot be transferred to HDRP/Lit: _Splat.')], 'changes': []}}

    def render(self, jobs, **extra):
        return render_run(dict(run_id='test', status='WARNING', jobs=jobs, **extra))

    def test_workflow_carries_reason_after_logs_removed_and_groups_platforms(self):
        result = self.result()
        self.write('validation.json', {'status': 'PASS', 'violationPoints': 0})
        camera = summary(result, 'validation', self.root)
        (self.root / 'validation.json').unlink()
        rows = [camera] + [summary(result, p, self.root) for p in ('steam', 'playstation', 'xbox')]
        html = self.render(rows)
        self.assertEqual(html.count('Преобразование в HDRP/Lit пропущено:'), 1)
        self.assertIn('CameraTest, Steam, PlayStation, Xbox', html)
        self.assertIn('CameraTest пройден', html)
        self.assertIn('Assets/Toolbox.mat', html)
        self.assertLess(html.index('Результаты этапов'), html.index('Предупреждения и пояснения'))
        self.assertLess(html.index('Предупреждения и пояснения'), html.index('Решения</h2>'))
        self.assertEqual(result['status'], 'WARNING')

    def test_old_report_reads_detailed_manifest(self):
        self.write('job-manifest.json', self.result())
        html = self.render([dict(step='steam', status='WARNING', log_directory=str(self.root))])
        self.assertIn('Исходный материал и шейдер сохранены', html)
        self.assertNotIn('Причина WARNING не сохранена', html)

    def test_missing_or_corrupt_old_logs_preserve_report_and_explain_gap(self):
        row = dict(step='steam', status='WARNING', log_directory=str(self.root))
        for content in ('{invalid', '[]'):
            (self.root / 'job-manifest.json').write_text(content, encoding='utf-8')
            self.assertIn('Причина WARNING не сохранена', self.render([row]))
        (self.root / 'job-manifest.json').unlink()
        self.assertIn('Причина WARNING не сохранена', self.render([row]))

    def test_pre_fix_shader_warning_does_not_claim_build_is_broken(self):
        result = self.result()
        result['map_fixes']['warnings'][0]['issue'] = 'Missing/error shader'
        result['map_fixes']['changes'] = [dict(asset='Assets/Toolbox.mat', property='shader', newValue='HDRP/Lit')]
        findings = collect_findings(result)
        self.assertIn('до исправления', findings[0]['detail'])
        self.assertIn('HDRP/Lit', findings[0]['detail'])

    def test_camera_warning_even_with_passing_materials(self):
        result = {'status': 'WARNING', 'map_fixes': {'status': 'PASS'}}
        validation = dict(status='WARNING', maxTris=3000000, trisViolationPoints=7,
                          configuration={'max_tris': 2000000}, warnings=['Distant object detected: 3 renderers'])
        findings = collect_findings(result, validation=validation)
        self.assertEqual(len(findings), 2)
        self.assertIn('3 renderers', findings[0]['raw'])
        self.assertIn('3000000', findings[1]['detail'])
        self.assertIn('2000000', findings[1]['detail'])
        self.assertIn('7', findings[1]['detail'])

    def test_sunlight_fix_keeps_values_and_object_in_report_for_all_platforms(self):
        result = dict(status='WARNING', cleanup_verified=True, map_fixes={'warnings': [dict(
            asset='Assets/MapResources/watergrasshill/watergrasshill.unity',
            context='root/Directional Light',
            issue='High directional light intensity corrected: 16309.391 Lux -> 100 Lux.')]})
        rows = [summary(result, step, self.root) for step in ('validation', 'steam', 'playstation', 'xbox')]
        html = self.render(rows)
        self.assertEqual(html.count('Высокая интенсивность солнца исправлена:'), 1)
        for text in ('Освещение: высокая интенсивность солнца', '16309.391 Lux', '100 Lux',
                     'root/Directional Light', 'CameraTest, Steam, PlayStation, Xbox'):
            self.assertIn(text, html)
        self.assertNotIn('Причина WARNING не сохранена', html)
        self.assertTrue(all(row['status'] == 'WARNING' for row in rows))

    def test_trace_shows_mismatch_and_incomplete_without_changing_status(self):
        self.write('material-trace.json', {'counts': {'MATCH': 10, 'MISMATCH': 1, 'INCOMPLETE': 1},
            'uses': [dict(status='MISMATCH', hierarchy=['root', 'toolbox'], slot=0, renderer='MeshRenderer',
                prepared=dict(path='Assets/Toolbox.mat', hasMaterialId=False, hasProfile=False),
                issues=[dict(stage='mirrored -> bundled', differences=[dict(field='materialId', expected=0, actual=1)])]),
                dict(status='INCOMPLETE', issues=[dict(stage=s, reason='Expected one binding; found 6')
                                                for s in ('imported', 'prepared', 'bundled')])]})
        result = dict(status='PASS', material_trace={'status': 'MISMATCH'})
        row = summary(result, 'steam', self.root)
        html = self.render([row])
        self.assertEqual(row['status'], 'PASS')
        self.assertIn('Слотов с расхождениями: 1', html)
        self.assertIn('с неполной проверкой: 1', html)
        self.assertIn('одинаковый путь: 1 слотов', html)
        self.assertIn('не доказывают потерю материала', html)
        self.assertIn('0 → 1', html)
        self.assertIn('root/toolbox', html)
        self.assertNotIn('Причина WARNING не сохранена', html)

    def test_missing_trace_file_reports_counts_and_keeps_build_reason_separate(self):
        result = self.result()
        result['material_trace'] = dict(status='INCOMPLETE', counts={'INCOMPLETE': 85})
        findings = collect_findings(result, self.root)
        self.assertEqual([f['kind'] for f in findings], ['warning', 'trace'])
        self.assertIn('85', findings[1]['detail'])
        self.assertIn('недоступен', findings[1]['detail'])

    def test_escaping_and_all_object_contexts_retained(self):
        result = self.result()
        result['map_fixes']['warnings'] = [dict(issue='Unknown <script>alert(1)</script>',
            asset='Assets/<b>.mat', context=f'Object <{i}>') for i in range(5)]
        row = summary(result, 'steam', self.root)
        html = self.render([row])
        self.assertNotIn('<script>', html)
        self.assertNotIn('Assets/<b>', html)
        self.assertEqual(html.count('Unknown &lt;script&gt;'), 1)
        for i in range(5):
            self.assertIn(f'Object &lt;{i}&gt;', html)
        self.assertIn('Ещё объектов / слотов: 2', html)

    def test_failure_and_cleanup_and_diagnostics_are_visible(self):
        result = dict(status='FAILED', message='Build failed', cleanup_error='File locked',
                      unity_result={'diagnostics': ['Some <error>']})
        row = summary(result, 'steam', self.root)
        html = self.render([row])
        for text in ('Build failed', 'File locked', 'Some &lt;error&gt;', 'Незавершённые этапы'):
            self.assertIn(text, html)

    def test_empty_saved_snapshot_does_not_reread_unrelated_logs(self):
        self.write('job-manifest.json', self.result())
        self.assertEqual(job_findings(dict(report_findings=[], log_directory=str(self.root))), [])


if __name__ == '__main__':
    unittest.main()
