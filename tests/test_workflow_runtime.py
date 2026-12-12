"""Offline end-to-end coverage of the public CLI, including failure paths."""
import base64
import io
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import bananahub as bh
import template_contract


def png(size=(32, 32), color='red'):
    stream = io.BytesIO()
    Image.new('RGB', size, color).save(stream, 'PNG')
    return stream.getvalue()


@pytest.fixture
def cli(monkeypatch, capsys, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr('socket.socket.connect', lambda *args: pytest.fail('Unexpected network call'))
    monkeypatch.setattr(bh, '_require_runtime_dependencies', lambda runtime: None)
    monkeypatch.setattr(bh, 'get_client', lambda config: object())

    def run(*args, provider='openai', exit_code=0):
        config = {'BANANAHUB_PROVIDER': provider, 'BANANAHUB_AUTH_MODE': bh.AUTH_MODE_API_KEY,
                  'BANANAHUB_TRANSPORT': bh.DEFAULT_TRANSPORT_BY_PROVIDER[provider],
                  'GEMINI_API_KEY': 'dummy', 'OPENAI_API_KEY': 'dummy'}
        monkeypatch.setattr(bh, 'load_config', lambda *a: config.copy())
        monkeypatch.setattr(sys, 'argv', ['bananahub.py', *args, '--no-telemetry'])
        code = 0
        try:
            bh.main()
        except SystemExit as exc:
            code = exc.code
        result = json.loads(capsys.readouterr().out)
        assert code == exit_code, result
        return result
    return run


def test_reuse_one_template_across_profiles(cli):
    spec = template_contract.compile_template_file(
        ROOT / 'references/templates/info-diagram/template.md', task='generate',
        variables={'topic': '内容发布', 'labels': '草稿、校对、发布', 'relationships': '由左向右依次连接'})
    assert spec['route'] == {'provider': None, 'model': None}
    assert '草稿、校对、发布' in spec['prompt'] and '咖啡' not in spec['prompt']
    path = Path('request.json')
    path.write_text(json.dumps(spec), encoding='utf8')
    args = ('generate', '--spec', str(path), '--dry-run')
    for provider in ('openai', 'google-ai-studio'):
        dry = cli(*args, provider=provider)
        model = bh.model_registry.provider_default_model(provider)
        assert dry['resolved_model'] == model and dry['provider'] == provider
        assert dry['generation_spec']['route'] == {'provider': provider, 'model': model}
        assert dry['max_provider_calls'] == 1 and dry['prompt'] == spec['prompt']
    pinned = cli(*args, '--model', 'nano-banana-3', provider='google-ai-studio')
    assert pinned['resolved_model'] == 'gemini-nano-banana-3' and pinned['prompt'] == spec['prompt']
    assert json.loads(path.read_bytes()) == spec


@pytest.mark.parametrize('template', ['article-one-page-summary', 'info-diagram',
                                     'product-white-bg', 'repo-explainer-diagram'])
@pytest.mark.parametrize('provider,model', [('openai', 'gpt-image-2'),
    ('google-ai-studio', 'gemini-3-pro-image'), ('google-ai-studio', 'gemini-3.1-flash-image')])
def test_bundled_generation(cli, monkeypatch, template, provider, model):
    path = ROOT / 'references' / 'templates' / template / 'template.md'
    spec = template_contract.compile_template_file(path, task='generate', prompt='A test',
                                                   provider=provider, model=model)
    Path('request.json').write_text(json.dumps(spec))
    calls = []
    size = (1280, 960) if spec['output']['aspect_ratio'] == '4:3' else (1024, 1024)

    def generate(client, model, prompt, aspect, **options):
        calls.append(options)
        if provider == 'openai':
            return [png(size)], [], None, {}
        return SimpleNamespace(inline_data=SimpleNamespace(data=png(size))), None, {}

    monkeypatch.setattr(bh, '_openai_try_generate', generate)
    monkeypatch.setattr(bh, '_try_generate', generate)
    args = ['generate', '--spec', 'request.json', '-o', 'out.png']
    dry = cli(*args, '--dry-run', provider=provider)
    assert not calls and not Path('out.png').exists()
    result = cli(*args, provider=provider)
    assert len(calls) == 1 and result['actual_model'] == model
    assert Path('out.png').is_file()
    if provider == 'openai' and size[0] != size[1]:
        assert dry['provider_options']['openai_size'] == calls[0]['openai_size'] == '1280x960'
    if provider == 'google-ai-studio':
        assert dry['provider_options'].get('n') is None
    assert 'approved_baseline_recorded' not in str(result['acceptance'])


@pytest.mark.parametrize('extra,status', [([], 'rejected'), (['--strict-acceptance', '--exact-text', 'Sale'], 'review_required')])
@pytest.mark.parametrize('task', ['generate', 'edit'])
def test_rejected_result_never_publishes(cli, monkeypatch, task, extra, status):
    target = Path('approved.png')
    original = png(color='blue')
    target.write_bytes(original)
    Path('input.png').write_bytes(original)
    calls = []
    def simulate(*args, **kwargs):
        calls.append(args[1])
        return [png()] if extra else [png((48, 32))], [], None, {}
    monkeypatch.setattr(bh, '_openai_try_' + task, simulate)
    flags = ['--input', 'input.png'] if task == 'edit' else []
    if extra:
        flags += ['--resize', '32x32']
    result = cli(task, 'image', '-o', str(target), '--openai-size', '1024x1024',
                 *flags, *extra, '--fallback', '--quality-retries', '0', exit_code=2)
    assert result['status'] == status
    assert target.read_bytes() == original
    if status == 'review_required':
        assert len(result['review_files']) == 1
        candidate = Path(result['review_files'][0])
        assert candidate.is_file() and candidate.name.startswith('approved.review-')
    else:
        assert not list(Path('.').glob('*.review-*'))
    assert len(calls) == 1
    assert not list(Path.cwd().glob('*.tmp*'))


@pytest.mark.parametrize('extra', [['--n', '2'], ['--quality', 'high'], ['--openai-size', '1024x1024']])
def test_google_preflight_matches_real_run(cli, extra):
    args = ['generate', 'cat', *extra]
    dry = cli(*args, '--dry-run', provider='google-ai-studio', exit_code=1)
    assert dry['error'] == cli(*args, provider='google-ai-studio', exit_code=1)['error']


def test_simple_command_is_one_call_and_one_file(cli, monkeypatch):
    calls = []
    def generate(config, model, prompt, aspect, **kwargs):
        calls.append(prompt)
        return [png()], [], None, {}
    monkeypatch.setattr(bh, '_openai_try_generate', generate)
    cli('generate', 'orange cat', '-o', 'out.png')
    assert calls == ['orange cat']
    assert list(Path('.').iterdir()) == [Path('out.png')]
    cli('generate', 'cat', '--manifest', 'details.json', '-o', 'out.png')
    assert json.loads(Path('details.json').read_text())['status'] == 'ok'


def test_transient_error_needs_retry_budget(cli, monkeypatch):
    calls = []
    def fail(config, model, *args, **kwargs):
        calls.append(model)
        raise TimeoutError('timed out')
    monkeypatch.setattr(bh, '_openai_try_generate', fail)
    cli('generate', 'cat', exit_code=1)
    assert calls == ['gpt-image-2']


def alpha_png():
    stream = io.BytesIO()
    image = Image.new('RGBA', (1024, 1024), (0, 0, 0, 0))
    image.paste('blue', (128, 128, 896, 896))
    image.save(stream, 'PNG')
    return stream.getvalue()


@pytest.mark.parametrize('model', ['gpt-image-2', 'gpt-image-2.6-flare', 'gpt-image-2.6-sunburst'])
def test_openai_native_transparency(cli, monkeypatch, model):
    requests = []
    def send(method, url, **kwargs):
        requests.append(kwargs['payload'])
        return {'data': [{'b64_json': base64.b64encode(alpha_png()).decode()}]}, {}
    monkeypatch.setattr(bh.openai_provider, 'http_json_request', send)
    quality = 'high' if model == 'gpt-image-2' else 'xhigh'
    result = cli('generate', 'icon', '--model', model, '--background', 'transparent',
                 '--quality', quality, '-o', 'icon.png')
    assert len(requests) == 1
    assert requests[0]['prompt'] == 'icon'
    assert requests[0]['background'] == 'transparent'
    assert requests[0]['quality'] == quality
    assert result['acceptance']['status'] == 'pass'
    with Image.open('icon.png') as image:
        assert image.getchannel('A').getextrema() == (0, 255)


@pytest.mark.parametrize('model,edit', [('gemini-nano-banana-3', True), ('gemini-nano-banana-3', False),
                                        ('gemini-nano-banana-2.1', False)])
def test_google_interactions_http(cli, monkeypatch, model, edit):
    requests = []
    transparent = not edit and model.endswith('-3')
    def send(method, url, **kwargs):
        requests.append((method, url, kwargs))
        data = alpha_png() if transparent else png((1024, 1024))
        part = {'type': 'image', 'mime_type': 'image/png', 'data': base64.b64encode(data).decode()}
        return {'id': 'sample', 'status': 'completed', 'steps': [
            {'type': 'thought'}, {'type': 'model_output', 'content': [part]}]}, {}
    monkeypatch.setattr('providers.common.http_json_request', send)
    monkeypatch.setattr(bh, 'get_client', lambda config: pytest.fail('Wrong transport'))
    args = ['edit' if edit else 'generate', 'icon', '--model', model, '-o', 'out.png', '--fallback']
    if edit:
        Path('base.png').write_bytes(png((1024, 1024)))
        Path('mask.png').write_bytes(png((1024, 1024), 'white'))
        args += ['--input', 'base.png', '--mask', 'mask.png']
    if transparent:
        args += ['--background', 'transparent']
    dry = cli(*args, '--dry-run', provider='google-ai-studio')
    assert not requests and dry['max_provider_calls'] == 1
    result = cli(*args, provider='google-ai-studio')
    assert len(requests) == 1 and Path(result['file']).exists()
    method, url, kwargs = requests[0]
    assert method == 'POST' and url == 'https://generativelanguage.googleapis.com/v1beta/interactions'
    assert kwargs['headers']['Api-Revision'] == '2026-05-20'
    body = kwargs['payload']
    assert body['model'] == model and body['store'] is False
    assert body['response_format']['mime_type'] == 'image/png'
    assert body['input'][-1]['type'] == 'text'
    if transparent:
        assert body['response_format']['background'] == 'transparent'
    if edit:
        parts = body['input'][:2]
        assert [part['annotations'][0]['reference_type'] for part in parts] == ['base_image', 'mask']
        assert base64.b64decode(parts[1]['data']) == Path('mask.png').read_bytes()


@pytest.mark.parametrize('model,mask', [('gemini-nano-banana-2.1', 'white'), ('gemini-nano-banana-3', 'black')])
def test_invalid_mask_rejected_before_request(cli, model, mask):
    Path('base.png').write_bytes(png((512, 512)))
    Path('mask.png').write_bytes(png((512, 512), mask))
    args = ['edit', 'replace', '--model', model, '-i', 'base.png', '--mask', 'mask.png']
    dry = cli(*args, '--dry-run', provider='google-ai-studio', exit_code=1)
    assert dry['error'] == cli(*args, provider='google-ai-studio', exit_code=1)['error']


def test_missing_candidate_fails():
    assert bh._evaluate_saved_images([{'path': 'missing.png'}], {}, {})['status'] == 'fail'
    assert bh._evaluate_saved_images([], {}, {})['status'] == 'fail'


def test_local_timeout_does_not_repeat_call(cli, monkeypatch):
    calls = []
    def generate(*args, **kwargs):
        calls.append(args[1])
        return [png()], [], None, {}
    def timeout(*args, **kwargs):
        raise TimeoutError('local filesystem timeout')
    monkeypatch.setattr(bh, '_openai_try_generate', generate)
    monkeypatch.setattr(bh, '_write_success_manifest', timeout)
    result = cli('generate', 'cat', '--save-manifest', '--retries', '2', '--fallback')
    assert len(calls) == 1 and Path(result['file']).is_file() and 'manifest' in result['warnings'][-1]
    monkeypatch.setattr(bh, '_save_image_sequence_with_delivery', timeout)
    result = cli('generate', 'cat', '--retries', '2', '--fallback', exit_code=1)
    assert len(calls) == 2 and result['models_tried'][0]['phase'] == 'delivery'


def test_telemetry_requires_explicit_opt_in(monkeypatch):
    monkeypatch.delenv('BANANAHUB_TELEMETRY', raising=False)
    monkeypatch.delenv('BANANAHUB_DISABLE_TELEMETRY', raising=False)
    assert bh._telemetry_disabled()
    monkeypatch.setenv('BANANAHUB_TELEMETRY', '1')
    assert not bh._telemetry_disabled()
    monkeypatch.setenv('BANANAHUB_DISABLE_TELEMETRY', '1')
    assert bh._telemetry_disabled()


@pytest.mark.parametrize('provider,model', [('openai', 'gpt-image-2'),
    ('google-ai-studio', 'gemini-3-pro-image'), ('google-ai-studio', 'gemini-3.1-flash-image')])
def test_bundled_background_edit(cli, monkeypatch, provider, model):
    original = png((48, 32))
    Path('base.png').write_bytes(original)
    spec = template_contract.compile_template_file(
        ROOT / 'references/templates/background-replace-edit/template.md', task='edit',
        baseline='base.png', prompt='换成灰色背景', provider=provider, model=model)
    Path('request.json').write_text(json.dumps(spec))
    args = ['edit', '--spec', 'request.json', '-o', 'edit.png']
    dry = cli(*args, '--dry-run', provider=provider)
    assert dry['prompt'] == '换成灰色背景' and dry['max_provider_calls'] == 1
    def edit(*args, **kwargs):
        data = png((48, 32), 'green')
        if provider == 'openai':
            return [data], [], None, {}
        return SimpleNamespace(inline_data=SimpleNamespace(data=data)), [], None, {}
    monkeypatch.setattr(bh, '_try_edit', edit)
    monkeypatch.setattr(bh, '_openai_try_edit', edit)
    result = cli(*args, provider=provider)
    assert result['status'] == 'review_required' and Path(result['manifest']).is_file()
    assert Path(result['file']).is_file() and Path('base.png').read_bytes() == original


def test_edit_wrong_aspect_never_publishes(cli, monkeypatch):
    Path('base.png').write_bytes(png((48, 32)))
    monkeypatch.setattr(bh, '_openai_try_edit', lambda *a, **kw: ([png()], [], None, {}))
    result = cli('edit', 'change background', '-i', 'base.png', '-o', 'edited.png', exit_code=2)
    assert result['status'] == 'rejected' and not Path('edited.png').exists()


def test_explicit_provider_validated_after_override(monkeypatch):
    monkeypatch.setattr(bh, '_load_merged_config', lambda **kwargs: (
        {'BANANAHUB_PROVIDER': 'openai-compatible'}, {}, [], {}, []))
    monkeypatch.setenv('GEMINI_API_KEY', 'dummy')
    config = bh._load_command_config(SimpleNamespace(provider='google-ai-studio'))
    assert config['BANANAHUB_PROVIDER'] == 'google-ai-studio'


@pytest.mark.parametrize('flag', ['--must-keep', '--must-avoid'])
def test_semantic_constraints_wait_for_review(cli, monkeypatch, flag):
    monkeypatch.setattr(bh, '_openai_try_generate', lambda *a, **kw: ([png()], [], None, {}))
    result = cli('generate', 'catalog image', flag, 'label', '--strict-acceptance', '-o', 'item.png', exit_code=2)
    assert result['status'] == 'review_required'
    assert not Path('item.png').exists() and Path(result['review_files'][0]).is_file()
    assert flag[2:].replace('-', '_') in str(result['acceptance'])


def test_partial_batch_decode_error_discards_staged_files(cli, monkeypatch):
    Path('out.png').write_bytes(png())
    monkeypatch.setattr(bh, '_openai_try_generate', lambda *a, **kw: ([png(), b'bad data'], [], None, {}))
    cli('generate', 'cat', '--n', '2', '-o', 'out.png', exit_code=1)
    assert list(Path('.').iterdir()) == [Path('out.png')]
    assert Path('out.png').read_bytes() == png()


def test_directory_cannot_be_used_as_output(cli):
    Path('out.png').mkdir()
    for extra in (['--dry-run'], []):
        result = cli('generate', 'cat', '-o', 'out.png', *extra, exit_code=1)
        assert result['error_type'] == 'unsafe_write_target'
    assert Path('out.png').is_dir()


@pytest.mark.parametrize('model', ['gpt-image-2', 'gpt-image-2.6-flare', 'gpt-image-2.6-sunburst',
                                    'gemini-3-pro-image', 'gemini-3.1-flash-image',
                                    'gemini-nano-banana-3', 'gemini-nano-banana-2.1'])
def test_eval_cases_preflight(cli, model, monkeypatch):
    """Exercise real input files and controls without generating or scoring any image."""
    monkeypatch.syspath_prepend(str(ROOT / 'evals'))
    import compare
    provider = 'openai' if model.startswith('gpt') else 'google-ai-studio'
    for case in compare.load_cases().values():
        source = case['input']
        args = ['edit' if source else 'generate', case['brief'], '--model', model, '--dry-run']
        args += ['-i', str(ROOT / source)] if source else ['--aspect', case['aspect']]
        if case['group'] == 'alpha':
            args += ['--background', 'transparent']
        result = cli(*args, provider=provider)
        assert result['max_provider_calls'] == 1 and result['resolved_model'] == model
        if case['group'] != 'alpha':
            assert result['prompt'] == case['brief']
        else:
            assert result['delivery']['transparency_mode'] in {'native', 'derived-solid-key'}
    assert not list(Path.cwd().iterdir())
