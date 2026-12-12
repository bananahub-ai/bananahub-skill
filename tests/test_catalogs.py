"""Offline catalog, refresh, reusable prompts and historical provenance."""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import gallery
import model_registry as registry
import template_contract
from providers import openai_images


@pytest.fixture
def catalog(tmp_path, monkeypatch):
    monkeypatch.setattr(registry, 'CACHE_PATH', tmp_path / 'cache' / 'model-registry.json')
    monkeypatch.setattr('socket.socket.connect', lambda *a: pytest.fail('Unexpected network I/O'))
    registry.active_registry.cache_clear()
    yield json.loads(registry.REGISTRY_PATH.read_bytes())
    registry.active_registry.cache_clear()


def test_gallery_and_markdown_stay_in_sync():
    samples = gallery.lookup()
    assert len(samples) >= 9 and all('prompt' not in item for item in samples)
    assert len(gallery.lookup(template='product-white-bg')) == 2
    for path, expected in gallery.markdown_views():
        assert path.read_text(encoding='utf8') == expected, 'Run python scripts/gallery.py'
    index = (gallery.ROOT / 'README.md').read_text(encoding='utf8')
    positions = [index.index(f"#{row['id']})") for row in samples]
    assert positions == sorted(positions)
    for row in samples:
        full, = gallery.lookup(row['id'])
        assert Path(full['file']).is_file() and full['prompt']
        assert '\\"' not in full['prompt']
    assert gallery.lookup('background-board')[0]['kind'] == 'illustration'
    historical, = gallery.lookup('hub-architecture')
    assert historical['model'] == 'gemini-3-pro-image-preview'
    assert historical['provider'] is None and historical['revision'] == '7ad6d93'
    assert 'Nanobanana Skill' in historical['prompt']
    with pytest.raises(ValueError):
        gallery.lookup('missing')


def test_compact_recipe_render_and_late_binding():
    recipe = ROOT / 'references/templates/product-white-bg/template.md'
    spec = template_contract.compile_template_file(recipe, task='generate', variables={'product': '哑光蓝牙耳机'})
    assert '哑光蓝牙耳机' in spec['prompt'] and '黑色头戴式耳机' not in spec['prompt']
    assert '##' not in spec['prompt'] and '{{' not in spec['prompt']
    assert not spec['route']['provider'] and not spec['route']['model']
    with pytest.raises(template_contract.TemplateContractError, match='product'):
        template_contract.compile_template_file(recipe, task='generate', variables={'typo': 'x'})
    assert template_contract.render_prompt('## Prompt\n{{a}}\n## Example\n{{x}}', {'a': '{{b}}'}) == '{{b}}'


def test_catalog_resolves_aliases_without_rewriting_history(catalog):
    before = gallery.lookup('headphones')
    entry, = registry.catalog(model=before[0]['model'])
    assert entry['id'] == 'gemini-3.1-flash-image'
    assert before == gallery.lookup('headphones') and before[0]['model'].endswith('-preview')
    assert registry.catalog('openai-compatible', requires=['mask']) == []
    assert all(m['native_transparency'] is True for m in registry.catalog(requires=['native_transparency']))
    assert 'gpt-image-1.5' not in {m['id'] for m in registry.catalog()}
    assert registry.catalog(model='gpt-image-1.5')[0]['status'] == 'retired'


def test_registry_only_model_on_existing_adapters(catalog, tmp_path):
    import bananahub as bh
    catalog['models']['test-renderer'] = {'capability_profile': 'gpt-image-2.6-flare', 'aliases': ['test-fast']}
    catalog['models']['test-edit'] = {'capability_profile': 'gemini-nano-banana-3', 'aliases': ['test-new']}
    catalog['models']['test-later'] = {'capability_profile': 'test-edit'}
    catalog['providers']['google-ai-studio']['default_model'] = 'test-edit'
    catalog['version'] = '3.1.1'
    source = tmp_path / 'registry.json'
    source.write_text(json.dumps(catalog), encoding='utf8')
    registry.refresh_registry(str(source))
    assert registry.active_registry()[1] == 'cache'
    assert registry.provider_default_model('google') == 'test-edit'
    config = {'BANANAHUB_PROVIDER': 'google-ai-studio'}
    assert bh._resolve_default_model(config) == 'test-edit'
    assert bh._canonicalize_model('test-new') == 'test-edit'
    assert bh._resolve_default_model({**config, 'BANANAHUB_MODEL': 'pinned'}) == 'pinned'
    assert bh._resolve_default_model(config, 'override') == 'override'
    assert registry.catalog('google', 'test-new')[0]['default']
    assert registry.catalog(model='test-new')[0]['transport'] == 'gemini-interactions'
    assert registry.catalog(model='test-later')[0]['capabilities']['mask'] is True
    assert registry.validate_request('openai', 'test-fast', 'generate', {'quality': 'max'})['errors'] == []
    payload, _ = openai_images.build_generation_payload('test-renderer', 'cat', '1:1', response_format='url')
    assert payload['size'] == '1024x1024' and 'response_format' not in payload
    assert registry.transport('gemini-compatible', 'test-new') == 'genai'


@pytest.mark.parametrize('override', [
    {'aliases': [' ']},
    {'capabilities': {'image_sizes': ['16K']}},
    {'capabilities': {'custom_size': {'supported': True, 'multiple_of': 0}}},
    {'capabilities': {'compression': {'supported': True, 'formats': 'jpeg'}}},
    {'capabilities': {'max_input_images': -1}},
])
def test_invalid_model_override_does_not_install(catalog, tmp_path, override):
    catalog['models']['test-model'] = {'capability_profile': 'gpt-image-2', **override}
    source = tmp_path / 'broken.json'
    source.write_text(json.dumps(catalog), encoding='utf8')
    with pytest.raises(ValueError, match='test-model'):
        registry.refresh_registry(str(source))
    assert not registry.CACHE_PATH.exists()


def test_bad_refresh_keeps_good_snapshot(catalog, tmp_path):
    source = tmp_path / 'incoming.json'
    registry.refresh_registry(str(registry.REGISTRY_PATH))
    original = registry.CACHE_PATH.read_bytes()
    for patch in [{'schema_version': 99}, {'updated': '2020-01-01'}, {'models': {}},
                  {'models': {**catalog['models'], 'loop': {'capability_profile': 'loop'}}},
                  {'models': {**catalog['models'], 'conflict': {'capability_profile': 'gpt-image-2', 'aliases': ['nano-banana-3']}}}]:
        source.write_text(json.dumps({**catalog, **patch}), encoding='utf8')
        with pytest.raises(ValueError):
            registry.refresh_registry(str(source))
        assert registry.CACHE_PATH.read_bytes() == original
    catalog['providers']['openai-compatible']['capability_verification'] = 'verified'
    source.write_text(json.dumps(catalog), encoding='utf8')
    with pytest.raises(ValueError, match='provider changes'):
        registry.refresh_registry(str(source))
    with pytest.raises(ValueError, match='HTTPS'):
        registry.refresh_registry('http://example.invalid/registry.json')
    registry.CACHE_PATH.write_text('{', encoding='utf8')
    registry.active_registry.cache_clear()
    with pytest.warns(RuntimeWarning, match='Ignoring cached'):
        assert registry.active_registry()[1] == 'bundled'


def test_https_refresh_sends_no_provider_credentials(catalog, monkeypatch):
    from io import BytesIO
    url = 'https://example.invalid/registry.json'
    def fake_get(target, timeout):
        assert target == url and timeout > 0
        response = BytesIO(json.dumps(catalog).encode())
        response.geturl = lambda: url
        return response
    monkeypatch.setattr(registry.request, 'urlopen', fake_get)
    registry.refresh_registry(url)
    assert registry.active_registry()[1] == 'cache'


def test_cli_refresh_across_processes(catalog, tmp_path):
    env = {key: value for key, value in os.environ.items() if not key.startswith(('GOOGLE', 'GEMINI', 'OPENAI', 'BANANAHUB'))}
    env.update({'HOME': str(tmp_path), 'USERPROFILE': str(tmp_path)})
    def run(*args):
        p = subprocess.run([sys.executable, '-X', 'utf8', str(ROOT / 'scripts/bananahub.py'), *args],
                           cwd=tmp_path, env=env, capture_output=True, encoding='utf8')
        assert p.returncode == 0, (p.stdout, p.stderr)
        return json.loads(p.stdout)
    local = run('models', '--local', '--provider', 'google')
    assert local['source'] == 'bundled' and local['models']
    assert all(row['provider'] == 'google-ai-studio' for row in local['models'])
    assert run('gallery', 'headphones')['samples'][0]['model'].endswith('-preview')
    catalog['models']['test-illustrator'] = {'capability_profile': 'gemini-nano-banana-3', 'aliases': ['my-art']}
    catalog['providers']['google-ai-studio']['default_model'] = 'test-illustrator'
    (tmp_path / 'new.json').write_text(json.dumps(catalog), encoding='utf8')
    assert run('models', '--refresh', 'new.json')['source'] == 'cache'
    model, = run('models', '--model', 'my-art')['models']
    assert model['default'] and model['transport'] == 'gemini-interactions'
    env.update({'BANANAHUB_PROVIDER': 'google-ai-studio', 'GEMINI_API_KEY': 'dummy'})
    dry = run('generate', 'cat', '--dry-run', '--background', 'transparent')
    assert dry['resolved_model'] == 'test-illustrator' and dry['transport'] == 'gemini-interactions'
    assert dry['provider_options']['background'] == 'transparent' and dry['max_provider_calls'] == 1
