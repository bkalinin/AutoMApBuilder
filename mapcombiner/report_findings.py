"""Explain existing structured results; never change build/validation decisions."""
from collections import Counter
import json
from pathlib import Path


def read_object(directory, filename):
    if not directory:
        return {}
    try:
        value = json.loads((Path(directory) / filename).read_text(encoding='utf-8-sig'))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def explain_warning(issue):
    translations = {
        'Missing material': 'У Renderer отсутствует материал. Проверьте назначение материала в указанном слоте.',
        'Missing/error shader': 'Обнаружен отсутствующий или ошибочный шейдер.',
        'Tree material shader is not HDRP/Lit; shader auto-fix disabled':
            'Материал дерева использует другой шейдер; автоматическая замена на HDRP/Lit выключена.',
        'Foliage Diffusion Profile missing/different; profile auto-fix disabled':
            'У листвы отсутствует нужный Diffusion Profile или выбран другой; автоисправление выключено.',
        'Profile assignment skipped for an unsupported shader':
            'Diffusion Profile не назначен: текущий шейдер не поддерживает это исправление.',
        'Foliage is not registered in an active scene Volume Profile':
            'Профиль Foliage не зарегистрирован в активном Volume Profile сцены.',
    }
    if issue in translations:
        return translations[issue]
    if issue.startswith('Missing texture reference: '):
        return 'Отсутствует ссылка на текстуру в поле ' + issue.split(': ', 1)[1] + '. Проверьте исходный материал.'
    if issue.startswith('HDRP/Lit conversion skipped;'):
        return ('Преобразование в HDRP/Lit пропущено: сложные текстурные входы или смешивание слоёв '
                'нельзя перенести без потерь. Исходный материал и шейдер сохранены. Проверьте его вид в игре.')
    prefixes = {
        'High directional light intensity corrected: ': 'Высокая интенсивность солнца исправлена: ',
        'Minimap bounds could not be repaired: ': 'Не удалось исправить границы миникарты: ',
        'Invalid renderer bounds excluded: ': 'Некорректные границы объекта исключены из расчёта области: ',
        'Oversized bounds excluded from automatic area only: ': 'Слишком большой объект исключён только из расчёта области: ',
        'Excluded bounds: ': 'Объект исключён из расчёта области: ',
    }
    if issue.startswith('Minimap / CameraTest bounds: '):
        return 'Границы миникарты / CameraTest: ' + explain_warning(issue.split(': ', 1)[1])
    if issue.startswith('Distant object detected: '):
        return 'Далёкие объекты исключены из автоматической области проверки. Сами объекты остаются в карте.'
    for prefix, translation in prefixes.items():
        if issue.startswith(prefix):
            return translation + issue[len(prefix):]
    return issue  # Keep unknown diagnostics verbatim instead of guessing their meaning.


def collect_findings(result, directory=None, validation=None):
    findings = []

    def add(kind, title, detail, *, asset='', context='', raw='', source='job-manifest.json'):
        finding = dict(kind=kind, title=title, detail=detail, asset=asset,
                       context=context, raw=raw, source=source)
        if finding not in findings:
            findings.append(finding)

    unity = result.get('unity_result') or {}
    fixes = result.get('map_fixes') or unity.get('mapFixes') or {}
    for warning in fixes.get('warnings') or []:
        issue = warning.get('issue', '')
        detail = explain_warning(issue)
        # A pre-fix finding is not proof that the same fault survived the build.
        if issue == 'Missing/error shader':
            changed = [change for change in fixes.get('changes', [])
                       if change.get('asset') == warning.get('asset') and change.get('property') == 'shader']
            if changed:
                detail += ' Затем записана замена шейдера на ' + str(changed[-1].get('newValue')) + '. Это сообщение относится к состоянию до исправления.'
        title = ('Освещение: высокая интенсивность солнца'
                 if issue.startswith('High directional light intensity corrected: ')
                 else 'Материалы и подготовка карты')
        add('warning', title, detail, asset=warning.get('asset', ''),
            context=warning.get('context', ''), raw=issue, source='material-validation.txt')

    validation = validation or result.get('validation') or {}
    for warning in validation.get('warnings') or []:
        add('warning', 'Область CameraTest', explain_warning(warning), raw=warning, source='validation.json')
    for label, maximum, limit, count in (
            ('Tris', 'maxTris', 'max_tris', 'trisViolationPoints'),
            ('Draw Calls', 'maxDrawCalls', 'max_draw_calls', 'drawCallsViolationPoints'),
            ('Textures', 'maxTextures', 'max_textures', 'texturesViolationPoints')):
        points = validation.get(count, 0) or 0
        if points:
            add('warning', 'Превышение лимита CameraTest',
                f'{label}: максимум {validation.get(maximum, "—")}, лимит '
                f'{(validation.get("configuration") or {}).get(limit, "—")}; направлений с превышением: {points}.',
                source='validation.json')

    for message in unity.get('diagnostics') or result.get('diagnostics') or []:
        add('diagnostic', 'Сообщение Unity', str(message))
    if result.get('cleanup_error'):
        add('failure', 'Восстановление проекта требует внимания', result['cleanup_error'], source='recovery.json')
    if result.get('status') in ('FAILED', 'BLOCKER', 'NeedsUserInput', 'CANCELLED') and result.get('message'):
        add('failure', 'Этап не завершён', result['message'])

    trace = result.get('material_trace') or {}
    if trace.get('status') in ('MISMATCH', 'INCOMPLETE'):
        full = read_object(directory, 'material-trace.json')
        counts = full.get('counts') or trace.get('counts') or {}
        detail = (f'Слотов с расхождениями: {counts.get("MISMATCH", 0)}; '
                  f'с неполной проверкой: {counts.get("INCOMPLETE", 0)}. '
                  'Это сопоставление данных материалов, а не проверка внешнего вида в игре.')
        reasons = Counter()
        for row in full.get('uses', []):
            if row.get('status') == 'INCOMPLETE':
                # Count each reason once per slot, even if present at several capture stages.
                reasons.update({issue['reason'] for issue in row.get('issues', []) if issue.get('reason')})
        for reason, count in sorted(reasons.items()):
            if reason.startswith('Expected one binding; found '):
                text = 'неоднозначная привязка: несколько объектов имеют одинаковый путь'
            elif reason == 'Embedded/non-.mat material; no standalone saved file':
                text = 'встроенный материал без отдельного .mat для сравнения'
            elif reason == 'No mirrored source binding':
                text = 'нет соответствующей привязки в подготовленной копии сцены'
            else:
                text = reason
            detail += f' {text}: {count} слотов.'
        if not full:
            detail += ' Подробный material-trace.json недоступен; показан сохранённый итог.'
        if full.get('error') or trace.get('error'):
            detail += ' Причина: ' + str(full.get('error') or trace['error'])
        if full.get('stage_errors'):
            detail += ' Ошибки получения данных: ' + json.dumps(full['stage_errors'], ensure_ascii=False)
        add('trace', 'Сопоставление материалов: ' + trace['status'], detail, source='material-trace.txt')
        for row in full.get('uses', []):
            if row.get('status') != 'MISMATCH':
                continue
            lines = []
            for issue in row.get('issues', []):
                stage = {'prepared -> mirrored': 'Подготовленный материал → копия для сборки',
                         'mirrored -> bundled': 'Копия для сборки → бандл',
                         'prepared -> saved': 'Подготовленный материал → сохранённый .mat'}.get(issue.get('stage'), issue.get('stage', ''))
                for diff in issue.get('differences', []):
                    field = {'materialId': 'Material Type', 'profileGuid': 'GUID Diffusion Profile',
                             'profileHash': 'hash Diffusion Profile', 'shader': 'шейдер',
                             'present': 'наличие материала', 'name': 'имя материала',
                             'path': 'путь материала'}.get(diff['field'], diff['field'])
                    lines.append(f'{stage}: {field} — '
                                 f'{diff.get("expected")!r} → {diff.get("actual")!r}')
                if issue.get('reason'):
                    lines.append(issue['reason'])
            material = row.get('prepared') or row.get('mirrored') or {}
            if material.get('hasMaterialId') is False or material.get('hasProfile') is False:
                lines.append('Исходный шейдер не предоставляет Material Type или Diffusion Profile. '
                             'Различия этих служебных полей сами по себе не доказывают потерю материала.')
            add('trace', 'Расхождение данных материала', '\n'.join(lines),
                asset=material.get('path') or material.get('name', ''),
                context='/'.join(row.get('hierarchy', [])) + f' / {row.get("renderer", "")} / slot {row.get("slot", "")}',
                source='material-trace.txt')

    if result.get('status') == 'WARNING' and not any(f['kind'] == 'warning' for f in findings):
        add('warning', 'Причина WARNING не сохранена в доступных данных',
            result.get('message') or 'Откройте исходный отчёт этапа. Подробности могли быть удалены или созданы старой версией комбайна.')
    return findings


def job_findings(job):
    """New runs are self-contained; old runs can use their existing detailed logs."""
    if 'report_findings' in job:
        return job['report_findings']
    directory = job.get('log_directory') or job.get('job_directory')
    result = read_object(directory, 'job-manifest.json')
    if not result and job.get('job_directory') != directory:
        directory = job.get('job_directory')
        result = read_object(directory, 'job-manifest.json')
    return collect_findings({**job, **result}, directory, job.get('validation'))
