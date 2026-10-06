from html import escape
from pathlib import Path

from .report_findings import job_findings

LABELS = {'steam': 'Steam', 'playstation': 'PlayStation', 'xbox': 'Xbox', 'validation': 'CameraTest'}


def render_findings(run, e, link):
    groups = {}
    for job in run.get('jobs', []):
        stage = LABELS.get(job['step'], job['step'])
        for finding in job_findings(job):
            key = tuple(finding.get(name, '') for name in ('kind', 'title', 'detail', 'asset', 'raw'))
            group = groups.setdefault(key, {'finding': finding, 'stages': [], 'contexts': [], 'sources': []})
            for name, value in (('stages', stage), ('contexts', finding.get('context'))):
                if value and value not in group[name]:
                    group[name].append(value)
            directory = job.get('log_directory') or job.get('job_directory')
            if directory and finding.get('source'):
                source = (str(Path(directory) / finding['source']), stage)
                if source not in group['sources']:
                    group['sources'].append(source)

    body = '<h2>Предупреждения и пояснения</h2>'
    if any(j.get('step') == 'validation' and (j.get('validation') or {}).get('status') == 'PASS'
           for j in run.get('jobs', [])):
        body += '<p>CameraTest пройден: превышений лимитов производительности нет. Предупреждения подготовки и материалов перечислены ниже.</p>'
    if not groups:
        if run.get('status') == 'WARNING':
            return body + '<p>Статус WARNING сохранён, но подробные причины недоступны. Проверьте исходные отчёты этапов.</p>'
        return body + '<p>Структурированные предупреждения не зарегистрированы.</p>'
    for kind, heading in (('failure', 'Незавершённые этапы'), ('warning', 'Предупреждения сборки'),
                          ('trace', 'Дополнительная диагностика материалов'), ('diagnostic', 'Сообщения Unity')):
        selected = [group for group in groups.values() if group['finding']['kind'] == kind]
        if not selected:
            continue
        body += f'<h3>{heading}</h3>'
        if kind == 'trace':
            body += '<p class="note">MISMATCH означает расхождение сравниваемых полей; INCOMPLETE — недостаточно данных для сравнения. Эта диагностика не меняет статус сборки.</p>'
        if kind == 'diagnostic':
            body += '<p class="note">Исходные сообщения Unity; их наличие само по себе не меняет результат этапа.</p>'
        for group in selected:
            finding = group['finding']
            body += f'<article class="finding"><strong>{e(finding["title"])}</strong>'
            body += f'<div class="note">Этапы: {e(", ".join(group["stages"]))}</div>'
            body += f'<p class="finding-detail">{e(finding["detail"])}</p>'
            if finding.get('asset'):
                body += f'<p>Файл: <code>{e(finding["asset"])}</code></p>'
            contexts = group['contexts']
            if contexts:
                body += '<div>Объекты / слоты:</div><ul>' + ''.join(f'<li><code>{e(c)}</code></li>' for c in contexts[:3]) + '</ul>'
                if len(contexts) > 3:
                    body += f'<details><summary>Ещё объектов / слотов: {len(contexts) - 3}</summary><ul>'
                    body += ''.join(f'<li><code>{e(c)}</code></li>' for c in contexts[3:]) + '</ul></details>'
            if finding.get('raw') and finding['raw'] != finding['detail']:
                body += f'<details><summary>Исходное сообщение</summary><p class="finding-detail">{e(finding["raw"])}</p></details>'
            if group['sources']:
                body += '<p class="note">Подробности: ' + ' · '.join(link(path, stage) for path, stage in group['sources']) + '</p>'
            body += '</article>'
    return body


def render_run(run):
    def e(value):
        return escape(str(value if value is not None else '—'), quote=True)

    def link(path, label):
        return f'<a href="{e(Path(path).resolve().as_uri())}">{e(label)}</a>' if path else '—'

    stats = run.get('validation') or {}
    limits = stats.get('configuration') or {}
    metrics = ''.join(f'<tr><td>{label}</td><td>{e(stats.get(value))}</td><td>{e(limits.get(limit))}</td><td>{e(stats.get(points))}</td></tr>'
        for label, value, limit, points in (
            ('Tris', 'maxTris', 'max_tris', 'trisViolationPoints'),
            ('Draw Calls', 'maxDrawCalls', 'max_draw_calls', 'drawCallsViolationPoints'),
            ('Textures', 'maxTextures', 'max_textures', 'texturesViolationPoints')))
    jobs = ''.join('<tr>' + ''.join(f'<td>{value}</td>' for value in (
        e(LABELS.get(job['step'], job['step'])), e(job['status']),
        'Да' if job.get('cleanup_verified') else 'Нет', link(job.get('archive'), 'ZIP'),
        (link(str(Path(job['log_directory']) / 'job-manifest.json'), 'Manifest') + ('<br>' + link(str(Path(job['log_directory']) / 'material-trace.txt'), 'Материалы: ' + job['material_trace']['status']) if job.get('material_trace') else '')) if job.get('log_directory') else '—')) + '</tr>'
        for job in run.get('jobs', []))
    decisions = ''.join(f'<li>{e(row["at"])} — {e(row["reason"])}</li>' for row in run.get('decisions', []))
    findings = render_findings(run, e, link)
    return f'''<!doctype html><html lang="ru"><meta charset="utf-8"><title>MapCombiner — {e(run['run_id'])}</title>
<style>body{{font:16px/1.5 Segoe UI,sans-serif;background:#f3f6f8;color:#18303c;margin:40px auto;max-width:1080px;padding:0 24px}}h1{{font-size:30px}}h2{{margin-top:30px}}table{{border-collapse:collapse;width:100%;background:white}}th,td{{padding:12px 16px;border-bottom:1px solid #dae3e8;text-align:left}}th{{color:#536976}}a{{color:#087f83}}.status{{display:inline-block;padding:6px 16px;border-radius:16px;background:#deeeee;font-weight:700}}.note{{color:#536976}}code{{overflow-wrap:anywhere}}.finding{{background:white;border-left:4px solid #bd8d28;padding:16px 20px;margin:14px 0;overflow-wrap:anywhere}}.finding p{{margin:8px 0}}.finding-detail{{white-space:pre-wrap}}summary{{cursor:pointer;color:#087f83}}</style>
<h1>MapCombiner</h1><span class="status">{e(run['status'])}</span>
<p>{e(run.get('message', ''))}</p><p class="note">Задание: {e(run['run_id'])}<br>Начало: {e(run.get('started'))}<br>Завершено: {e(run.get('finished'))}</p>
<p>Карта: <code>{e(run.get('inputs', {}).get('package'))}</code></p>
<h2>Проверка карты</h2><p>{'CameraTest в этом задании не запускался.' if run.get('build_only') else ''} {'Показан предыдущий замер: ' + e(run['validation_source']) if run.get('validation_source') else ''}</p><table><tr><th>Метрика</th><th>Максимум</th><th>Лимит</th><th>Точек с превышением</th></tr>{metrics}</table>
<p>Проверено направлений: {e(stats.get('testedPoints'))}; точек на земле: {e(stats.get('groundPositions'))}; превышений: {e(stats.get('violationPoints'))}.</p>
<h2>Результаты этапов</h2><table><tr><th>Этап</th><th>Результат</th><th>Cleanup проверен</th><th>Архив</th><th>Отчёт</th></tr>{jobs}</table>
{findings}
<h2>Решения</h2><ul>{decisions or '<li>Без дополнительных решений</li>'}</ul>
<p class="note">Подробные исправления материалов и исходные логи находятся в отчётах этапов. Runtime: 0 LLM calls / 0 API tokens.</p></html>'''
